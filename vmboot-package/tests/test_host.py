import hashlib
import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from vmboot.errors import VmbootError
from vmboot.host.boxes import Boxes
from vmboot.host.hook import session_start
from vmboot.host.ops import Lab, ordered
from vmboot.host.remote import remote_args
from vmboot.host.tasks import tasks_text
from vmboot.inventory import load_inventory
from vmboot.run import Result

ROOT = Path(__file__).resolve().parents[2]


class FakeRunner:
    def __init__(self, handler):
        self.calls = []
        self.handler = handler

    def run(self, args, *, input=None, cwd=None, env=None, check=False):
        self.calls.append({"args": list(args), "input": input, "cwd": cwd, "env": env})
        result = self.handler(list(args), input, cwd)
        if check and result.code != 0:
            raise VmbootError(result.err or result.out or "failed")
        return result


def copy_tree(tmp_path):
    vm = tmp_path / "vm"
    vm.mkdir()
    shutil.copy(ROOT / "vm" / "inventory.toml", vm / "inventory.toml")
    shutil.copytree(ROOT / "vm" / "secrets-template", vm / "secrets-template")
    inventory = load_inventory(vm / "inventory.toml")
    for item in inventory.vms:
        (vm / "machines" / item.name).mkdir(parents=True)
    return inventory


def status(state):
    return Result(0, f"1,default,state,{state}\n", "")


def test_order_starts_with_admin_and_stops_with_admin():
    inventory = load_inventory(ROOT / "vm" / "inventory.toml")
    create = [vm.name for vm in ordered(inventory.group("macbook"), "create")]
    stop = [vm.name for vm in ordered(inventory.group("macbook"), "stop")]
    assert create == ["admin-macbook", "registry-macbook", "dev-macbook", "uat-macbook"]
    assert stop == ["uat-macbook", "dev-macbook", "registry-macbook", "admin-macbook"]


def test_create_group_brings_admin_up_before_the_others(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    Lab(tmp_path, runner=runner, platform="darwin").create_group("macbook")
    ups = [Path(call["cwd"]).name for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]
    assert ups == ["admin-macbook", "registry-macbook", "dev-macbook", "uat-macbook"]
    rsynced = [
        Path(call["cwd"]).name for call in runner.calls if call["args"][:2] == ["vagrant", "rsync"]
    ]
    assert rsynced == ["admin-macbook", "registry-macbook", "uat-macbook"]
    syncs = [call for call in runner.calls if "sync-stacks" in call["args"][-1]]
    assert len(syncs) == 1


def test_stop_group_halts_admin_last(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda args, _input, _cwd: status("running"))
    Lab(tmp_path, runner=runner, platform="darwin").stop_group("macbook")
    halts = [
        Path(call["cwd"]).name for call in runner.calls if call["args"][:2] == ["vagrant", "halt"]
    ]
    assert halts == ["uat-macbook", "dev-macbook", "registry-macbook", "admin-macbook"]


def test_desktop_group_relays_the_key_and_checks_the_tailnet(tmp_path):
    copy_tree(tmp_path)
    secret = tmp_path / "secrets" / "vms" / "admin-macbook"
    secret.mkdir(parents=True)
    (secret / "komodo.env").write_text("KOMODO_ONBOARDING_KEY=relay-key\n")

    def handler(args, _input, _cwd):
        if args[0] == "tailscale":
            return Result(0, "stratum-admin-macbook active\n", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    Lab(tmp_path, runner=runner, platform="darwin").create_group("desktop")
    ssh = [call for call in runner.calls if call["args"][0] == "ssh"]
    assert len(ssh) == 1
    assert "create --group desktop --key-stdin" in ssh[0]["args"][-1]
    assert ssh[0]["input"] == "relay-key\n"
    assert any(call["args"][0] == "tailscale" for call in runner.calls)


def test_desktop_group_refuses_when_admin_is_off_the_tailnet(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: Result(0, "no peers\n", ""))
    with pytest.raises(VmbootError, match="not on the tailnet"):
        Lab(tmp_path, runner=runner, platform="darwin").start_group("desktop")


def test_update_refuses_a_missing_vm(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: status("not_created"))
    with pytest.raises(VmbootError, match="does not exist"):
        Lab(tmp_path, runner=runner, platform="darwin").update("dev-macbook")


def test_remote_command_quotes_the_repo():
    args = remote_args("desktop", "/home/lab/Projects/stratum-platform", ["create", "uat-desktop"])
    assert args[0] == "ssh"
    assert args[1] == "desktop"
    assert "cd /home/lab/Projects/stratum-platform &&" in args[2]
    assert ".venv/bin/vmboot host create uat-desktop" in args[2]


def test_open_uses_vagrant_locally_and_ssh_for_the_desktop(tmp_path):
    copy_tree(tmp_path)
    lab = Lab(tmp_path, runner=FakeRunner(lambda *_args: Result(0, "", "")), platform="darwin")
    assert lab.open_argv("dev-macbook")[:2] == ["vagrant", "ssh"]
    remote = lab.open_argv("uat-desktop")
    assert remote[:3] == ["ssh", "-t", "desktop"]
    assert "vagrant ssh" in remote[-1]


def test_session_start_starts_a_stopped_admin_and_does_not_create(tmp_path):
    copy_tree(tmp_path)
    seen = {"state": "poweroff"}

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status(seen["state"])
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")

    def finder(name):
        return f"/usr/bin/{name}"

    assert session_start(lab, finder) == 0
    ups = [call["args"] for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]
    assert ups == [["vagrant", "up", "--no-provision"]]
    seen["state"] = "not_created"
    runner.calls.clear()
    assert session_start(lab, finder) == 0
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]


def test_session_start_on_the_desktop_does_not_start_admin(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: status("poweroff"))
    lab = Lab(tmp_path, runner=runner, platform="linux")
    assert session_start(lab, lambda name: f"/usr/bin/{name}") == 0
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]


def test_tasks_file_matches_the_inventory():
    inventory = load_inventory(ROOT / "vm" / "inventory.toml")
    text = (ROOT / ".vscode" / "tasks.json").read_text()
    assert text == tasks_text(inventory)
    assert "folderOpen" not in text
    assert "Create All macbook" in text
    assert "Create All desktop" in text
    assert "Install Lab Tools" in text
    assert "Mirror Base Box" in text
    assert "Package & Push Base" in text
    assert "Package & Push VM uat-macbook" in text
    assert "Package & Push VM registry-macbook" not in text


def _box_handler(catalogs):
    def handler(args, input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "box", "repackage"]:
            (Path(cwd) / "package.box").write_bytes(b"mirrored")
            return Result(0, "", "")
        if args[:2] == ["vagrant", "package"]:
            output = Path(args[args.index("--output") + 1])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"boxed")
            return Result(0, "", "")
        if args[:3] == ["vagrant", "ssh", "-c"] and args[3].startswith("cat "):
            raw = args[3].removeprefix("cat ").strip()
            if len(raw) >= 2 and raw[0] == raw[-1] == "'":
                raw = raw[1:-1]
            body = catalogs.get(raw, "")
            if not body:
                return Result(1, "", "missing")
            return Result(0, body, "")
        if args[:3] == ["vagrant", "ssh", "-c"] and "tee" in args[3]:
            catalogs["written"] = input
            return Result(0, "", "")
        return Result(0, "", "")

    return handler


def test_mirror_base_repackages_and_uploads(tmp_path):
    copy_tree(tmp_path)
    catalogs = {}
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Boxes(lab).mirror_base() == 0
    repackage = next(
        call for call in runner.calls if call["args"][:3] == ["vagrant", "box", "repackage"]
    )
    assert repackage["args"][3:] == ["bento/ubuntu-24.04", "virtualbox", "202510.26.0"]
    upload = next(call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"])
    assert upload["args"][3] == ("/srv/stratum-boxes/bento/ubuntu-24.04/202510.26.0/virtualbox.box")
    written = json.loads(catalogs["written"])
    assert written["versions"][-1]["version"] == "202510.26.0"
    checksum = written["versions"][-1]["providers"][0]["checksum"]
    assert checksum == hashlib.sha256(b"mirrored").hexdigest()
    assert "description" not in written


def _builder_calls(runner, root):
    builder = str(root / "vm" / "builder")
    return [call for call in runner.calls if call["cwd"] == builder]


def test_package_base_bumps_the_catalog_and_uploads(tmp_path):
    copy_tree(tmp_path)
    current = json.dumps(
        {
            "name": "stratum/base",
            "description": "Parent: bento/ubuntu-24.04",
            "versions": [{"version": "2026.1126.1", "providers": []}],
        }
    )
    parent = json.dumps(
        {
            "name": "bento/ubuntu-24.04",
            "versions": [{"version": "202510.26.0", "providers": []}],
        }
    )
    catalogs = {
        "/srv/stratum-boxes/stratum/base/catalog.json": current,
        "/srv/stratum-boxes/bento/ubuntu-24.04/catalog.json": parent,
    }
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Boxes(lab, today=date(2026, 11, 26)).package("base") == 0
    packaged = [
        call["args"][call["args"].index("--output") + 1]
        for call in runner.calls
        if call["args"][:2] == ["vagrant", "package"]
    ]
    expected = tmp_path / "build" / "boxes" / "stratum-base-2026.1126.2.box"
    assert packaged == [str(expected)]
    upload = next(call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"])
    assert upload["args"][3].endswith("/stratum/base/2026.1126.2/virtualbox.box")
    builder = _builder_calls(runner, tmp_path)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    for call in builder:
        assert call["env"]["STRATUM_BUILD_PARENT"] == "bento/ubuntu-24.04"
        assert call["env"]["STRATUM_BUILD_PARENT_VERSION"] == "202510.26.0"
    up = next(call for call in builder if call["args"][:2] == ["vagrant", "up"])
    assert up["env"]["STRATUM_BUILD_LAYER"] == "base"
    assert up["env"]["STRATUM_BUILD_HUB"] == "0"
    assert up["env"]["STRATUM_BUILD_PARENT_URL"].endswith("/bento/ubuntu-24.04/catalog.json")
    written = json.loads(catalogs["written"])
    assert [item["version"] for item in written["versions"]] == ["2026.1126.1", "2026.1126.2"]
    provider = written["versions"][-1]["providers"][0]
    assert provider["name"] == "virtualbox"
    assert provider["architecture"] == "amd64"
    assert provider["checksum_type"] == "sha256"
    assert provider["checksum"] == hashlib.sha256(b"boxed").hexdigest()
    assert provider["url"] == (
        "https://stratum-registry-macbook.labnet-01.ts.net/stratum/base/2026.1126.2/virtualbox.box"
    )
    assert written["description"] == "Parent: bento/ubuntu-24.04 202510.26.0"
    destroys = [call for call in runner.calls if call["args"][:2] == ["vagrant", "destroy"]]
    assert len(destroys) == 2


def test_package_admin_pulls_the_hub_profile(tmp_path):
    copy_tree(tmp_path)
    parent = json.dumps(
        {
            "name": "stratum/base",
            "versions": [
                {"version": "2026.1126.2", "providers": []},
                {"version": "2026.1126.10", "providers": []},
                {"version": "2026.1126.1", "providers": []},
            ],
        }
    )
    catalogs = {"/srv/stratum-boxes/stratum/base/catalog.json": parent}
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Boxes(lab, today=date(2026, 11, 26)).package("vm", "admin-macbook") == 0
    builder = _builder_calls(runner, tmp_path)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    for call in builder:
        assert call["env"]["STRATUM_BUILD_PARENT"] == "stratum/base"
        assert call["env"]["STRATUM_BUILD_PARENT_VERSION"] == "2026.1126.10"
    up = next(call for call in builder if call["args"][:2] == ["vagrant", "up"])
    assert up["env"]["STRATUM_BUILD_LAYER"] == "vm"
    assert up["env"]["STRATUM_BUILD_HUB"] == "1"
    written = json.loads(catalogs["written"])
    assert written["description"] == "Parent: stratum/base 2026.1126.10"


def test_package_refuses_when_the_parent_is_missing(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(_box_handler({}))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(VmbootError, match="Run vmboot host box package base first"):
        Boxes(lab, today=date(2026, 11, 26)).package("vm", "uat-macbook")
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]


def test_package_refuses_a_stopped_registry(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda args, _input, _cwd: status("poweroff"))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(VmbootError, match="not running"):
        Boxes(lab).package("base")
