import hashlib
import json
import shutil
import urllib.error
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from vmboot.cli import _build_parser
from vmboot.errors import VmbootError
from vmboot.host.boxes import Boxes
from vmboot.host.hook import session_start
from vmboot.host.ops import Lab, ordered
from vmboot.host.publish import Publisher
from vmboot.host.remote import remote_args
from vmboot.host.tailnet import Tailnet, client_id_from
from vmboot.host.tasks import tasks_text
from vmboot.inventory import load_inventory
from vmboot.run import Result

ROOT = Path(__file__).resolve().parents[2]


class FakeRunner:
    def __init__(self, handler):
        self.calls = []
        self.handler = handler

    def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
        self.calls.append(
            {"args": list(args), "input": input, "cwd": cwd, "env": env, "stream": stream}
        )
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
    assert "--server" not in syncs[0]["args"][-1]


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
    tailnet = RecordingTailnet()
    with pytest.raises(VmbootError, match="does not exist"):
        Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet).update("dev-macbook")
    assert tailnet.calls == []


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


def test_create_and_delete_stream_vagrant_output(tmp_path):
    copy_tree(tmp_path)
    phase = {"delete": False}

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            name = Path(cwd).name if cwd else ""
            if name == "admin-macbook":
                return status("running")
            if phase["delete"]:
                return status("poweroff")
            return status("not_created")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("uat-macbook") == 0
    create = [call for call in runner.calls if call["args"][0] == "vagrant"]
    assert [(call["args"][1], call["stream"]) for call in create] == [
        ("status", False),
        ("up", True),
        ("rsync", True),
        ("provision", True),
        ("status", False),
        ("ssh", False),
    ]
    assert "--server stratum-uat-macbook" in create[-1]["args"][-1]
    runner.calls.clear()
    phase["delete"] = True
    assert lab.delete("uat-macbook") == 0
    delete = [call for call in runner.calls if call["args"][0] == "vagrant"]
    assert [(call["args"][1], call["stream"]) for call in delete] == [
        ("status", False),
        ("destroy", True),
    ]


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
    assert "Package & Push vmboot Python" in text
    assert "Package & Push vmboot Image" in text
    assert "host publish python" in text
    assert "host publish image" in text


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
    assert "/boxes/bento/ubuntu-24.04/catalog.json" in up["env"]["STRATUM_BUILD_PARENT_URL"]
    written = json.loads(catalogs["written"])
    assert [item["version"] for item in written["versions"]] == ["2026.1126.1", "2026.1126.2"]
    provider = written["versions"][-1]["providers"][0]
    assert provider["name"] == "virtualbox"
    assert provider["architecture"] == "amd64"
    assert provider["checksum_type"] == "sha256"
    assert provider["checksum"] == hashlib.sha256(b"boxed").hexdigest()
    assert provider["url"] == (
        "https://stratum-registry-macbook.labnet-01.ts.net"
        "/boxes/stratum/base/2026.1126.2/virtualbox.box"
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


class RecordingTailnet:
    def __init__(self):
        self.calls = []

    def cleanup(self, root, vm, tailnet, *, drop_connected=False):
        self.calls.append({"vm": vm.name, "tailnet": tailnet, "drop_connected": drop_connected})


def _states(cwd, mapping):
    name = Path(cwd).name if cwd else ""
    return status(mapping.get(name, "not_created"))


def test_delete_removes_a_tailscale_node_when_the_guest_is_gone(tmp_path):
    copy_tree(tmp_path)
    tailnet = RecordingTailnet()
    runner = FakeRunner(lambda args, _input, _cwd: status("not_created"))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.delete("uat-macbook") == 0
    assert tailnet.calls == [{"vm": "uat-macbook", "tailnet": "labnet-01", "drop_connected": True}]
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "destroy"]]


def test_delete_destroys_the_guest_before_its_tailscale_node(tmp_path):
    copy_tree(tmp_path)
    order = []
    tailnet = RecordingTailnet()

    def handler(args, _input, cwd):
        if args[:2] == ["vagrant", "destroy"]:
            order.append("destroy")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"uat-macbook": "poweroff"})
        return Result(0, "", "")

    def cleanup(*args, **kwargs):
        order.append(("tailnet", kwargs["drop_connected"]))
        return RecordingTailnet.cleanup(tailnet, *args, **kwargs)

    tailnet.cleanup = cleanup
    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.delete("uat-macbook") == 0
    assert order == ["destroy", ("tailnet", True)]


def test_create_replaces_an_existing_guest_before_it_joins(tmp_path):
    copy_tree(tmp_path)
    order = []
    tailnet = RecordingTailnet()

    def handler(args, _input, cwd):
        if args[:2] == ["vagrant", "destroy"]:
            order.append("destroy")
        elif args[:2] == ["vagrant", "up"]:
            order.append("up")
        elif args[:2] == ["vagrant", "provision"]:
            order.append("provision")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"uat-macbook": "poweroff", "admin-macbook": "running"})
        return Result(0, "", "")

    real_cleanup = tailnet.cleanup

    def cleanup(*args, **kwargs):
        order.append(("tailnet", kwargs["drop_connected"]))
        return real_cleanup(*args, **kwargs)

    tailnet.cleanup = cleanup
    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.create("uat-macbook") == 0
    assert order == ["destroy", ("tailnet", True), "up", "provision", ("tailnet", False)]
    assert tailnet.calls[0]["tailnet"] == "labnet-01"
    sync = [call for call in runner.calls if "sync-stacks" in call["args"][-1]]
    assert len(sync) == 1
    assert "--server stratum-uat-macbook" in sync[0]["args"][-1]


def test_update_reclaims_the_hostname_and_syncs_that_server(tmp_path):
    copy_tree(tmp_path)
    tailnet = RecordingTailnet()

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"dev-macbook": "poweroff", "admin-macbook": "running"})
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.update("dev-macbook") == 0
    assert tailnet.calls == [
        {"vm": "dev-macbook", "tailnet": "labnet-01", "drop_connected": False}
    ]
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "destroy"]]
    sync = [call for call in runner.calls if "sync-stacks" in call["args"][-1]]
    assert len(sync) == 1
    assert "--server stratum-dev-macbook" in sync[0]["args"][-1]


def test_registry_create_does_not_sync_stacks(tmp_path):
    copy_tree(tmp_path)
    tailnet = RecordingTailnet()
    runner = FakeRunner(lambda args, _input, _cwd: status("not_created"))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.create("registry-macbook") == 0
    assert [call["drop_connected"] for call in tailnet.calls] == [True, False]
    assert not [call for call in runner.calls if "sync-stacks" in call["args"][-1]]


def test_remote_create_syncs_stacks_on_this_machine(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[0] == "tailscale":
            return Result(0, "stratum-admin-macbook active\n", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    tailnet = RecordingTailnet()
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.create("uat-desktop") == 0
    assert tailnet.calls == []
    remote = [call for call in runner.calls if call["args"][0] == "ssh"]
    assert "create uat-desktop" in remote[0]["args"][-1]
    sync = [call for call in runner.calls if "sync-stacks" in call["args"][-1]]
    assert len(sync) == 1
    assert "--server stratum-uat-desktop" in sync[0]["args"][-1]


def test_sync_stacks_falls_back_when_the_guest_has_no_server_flag(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "--server" in args[3]:
            return Result(2, "", "unrecognized arguments: --server stratum-uat-macbook")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert lab.sync_stacks(server="stratum-uat-macbook") == 0
    ssh = [call["args"][3] for call in runner.calls if call["args"][:3] == ["vagrant", "ssh", "-c"]]
    assert ssh == [
        "sudo vmboot guest sync-stacks --server stratum-uat-macbook",
        "sudo vmboot guest sync-stacks",
    ]


def test_sync_stacks_parsers_accept_a_server():
    guest = _build_parser().parse_args(["guest", "sync-stacks", "--server", "stratum-uat-macbook"])
    host = _build_parser().parse_args(["host", "sync-stacks", "--server", "stratum-uat-macbook"])
    assert guest.server == "stratum-uat-macbook"
    assert host.server == "stratum-uat-macbook"


def test_client_id_is_the_middle_segment():
    assert client_id_from("tskey-client-k123-secret") == "k123"
    assert client_id_from("tskey-auth-abc") == ""
    assert client_id_from("tskey-client-k123") == ""


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        if self.payload is None:
            return b""
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeTailscale:
    def __init__(self, devices):
        self.devices = devices
        self.calls = []

    def __call__(self, request):
        body = request.data.decode() if request.data else ""
        self.calls.append((request.method, request.full_url, body))
        if request.full_url.endswith("/oauth/token"):
            return _Response({"access_token": "token"})
        if request.full_url.endswith("/devices"):
            return _Response({"devices": self.devices})
        return _Response({})


def _secret(tmp_path, text):
    path = tmp_path / "secrets" / "vms" / "uat-macbook"
    path.mkdir(parents=True)
    (path / "tailscale.env").write_text(text)


def _uat_devices():
    hostname = "stratum-uat-macbook"
    tailnet = "labnet-01"
    return [
        {
            "id": "offline",
            "hostname": hostname,
            "name": f"{hostname}.{tailnet}.ts.net",
            "connectedToControl": False,
        },
        {
            "id": "numbered",
            "hostname": f"{hostname}-2",
            "name": f"{hostname}-2.{tailnet}.ts.net",
            "connectedToControl": False,
        },
        {
            "id": "suffix",
            "hostname": hostname,
            "name": f"{hostname}-1.{tailnet}.ts.net",
            "connectedToControl": True,
        },
        {
            "id": "other",
            "hostname": "stratum-dev-macbook",
            "name": f"stratum-dev-macbook.{tailnet}.ts.net",
            "connectedToControl": False,
        },
    ]


def _tailnet_calls(api, method=None, suffix=""):
    found = []
    for call_method, url, body in api.calls:
        if method and call_method != method:
            continue
        if suffix and not url.endswith(suffix):
            continue
        found.append((url, body))
    return found


def test_cleanup_deletes_offline_matches_and_renames_a_suffix(tmp_path):
    copy_tree(tmp_path)
    _secret(tmp_path, "TS_CLIENTID=override-id\nTS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(_uat_devices())
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat-macbook")
    Tailnet(opener=api).cleanup(tmp_path, vm, "labnet-01")
    token = _tailnet_calls(api, suffix="/oauth/token")[0][1]
    fields = parse_qs(token)
    assert fields["client_id"] == ["override-id"]
    assert fields["scope"] == ["devices:core"]
    assert fields["tags"] == ["tag:stratum-uat"]
    deleted = [url.rsplit("/", 1)[-1] for url, _body in _tailnet_calls(api, method="DELETE")]
    assert deleted == ["offline", "numbered"]
    renames = _tailnet_calls(api, suffix="/name")
    assert len(renames) == 1
    assert renames[0][0].endswith("/device/suffix/name")
    assert json.loads(renames[0][1]) == {"name": "stratum-uat-macbook"}
    assert not any(url.endswith("/device/other") for _method, url, _body in api.calls)


def test_cleanup_drops_a_connected_node_before_create(tmp_path):
    copy_tree(tmp_path)
    _secret(tmp_path, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(_uat_devices())
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat-macbook")
    Tailnet(opener=api).cleanup(tmp_path, vm, "labnet-01", drop_connected=True)
    deleted = [url.rsplit("/", 1)[-1] for url, _body in _tailnet_calls(api, method="DELETE")]
    assert deleted == ["offline", "numbered", "suffix"]
    assert _tailnet_calls(api, suffix="/name") == []
    token = parse_qs(_tailnet_calls(api, suffix="/oauth/token")[0][1])
    assert token["client_id"] == ["k123"]


def test_cleanup_api_error_does_not_raise(tmp_path):
    copy_tree(tmp_path)
    _secret(tmp_path, "TS_AUTHKEY=tskey-client-k123-secret\n")
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat-macbook")

    def explode(_request):
        raise urllib.error.URLError("down")

    Tailnet(opener=explode).cleanup(tmp_path, vm, "labnet-01", drop_connected=True)


def _package_project(root, version="0.1.3"):
    package = root / "vmboot-package"
    package.mkdir()
    (package / "pyproject.toml").write_text(
        f'[project]\nname = "vmboot-package"\nversion = "{version}"\n'
    )


def test_publish_python_refuses_an_existing_version(tmp_path):
    copy_tree(tmp_path)
    _package_project(tmp_path)

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "find " in args[3]:
            return Result(0, "vmboot_package-0.1.3-py3-none-any.whl\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    with pytest.raises(VmbootError, match="already on the registry"):
        Publisher(Lab(tmp_path, runner=runner, platform="darwin")).python()
    assert not [call for call in runner.calls if call["args"][:2] == ["uv", "build"]]


def test_publish_python_builds_and_uploads(tmp_path, capsys):
    copy_tree(tmp_path)
    _package_project(tmp_path)

    def handler(args, _input, _cwd):
        if args[:2] == ["uv", "build"]:
            out = Path(args[args.index("--out-dir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / "vmboot_package-0.1.3-py3-none-any.whl").write_bytes(b"wheel")
            (out / "vmboot_package-0.1.3.tar.gz").write_bytes(b"sdist")
            return Result(0, "", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    assert Publisher(Lab(tmp_path, runner=runner, platform="darwin")).python() == 0
    build = next(call for call in runner.calls if call["args"][:2] == ["uv", "build"])
    assert build["cwd"] == tmp_path
    uploads = [
        call["args"][3] for call in runner.calls if call["args"][:2] == ["vagrant", "upload"]
    ]
    assert uploads == [
        "/srv/stratum-packages/vmboot-package/vmboot_package-0.1.3-py3-none-any.whl",
        "/srv/stratum-packages/vmboot-package/vmboot_package-0.1.3.tar.gz",
    ]
    assert any("chmod -R a+rX" in call["args"][-1] for call in runner.calls)
    assert "Published vmboot-package 0.1.3." in capsys.readouterr().out


def test_publish_image_asks_for_orbstack(tmp_path):
    copy_tree(tmp_path)
    _package_project(tmp_path)
    runner = FakeRunner(lambda *_args: Result(1, "", "cannot connect"))
    with pytest.raises(VmbootError, match="Start OrbStack"):
        Publisher(Lab(tmp_path, runner=runner, platform="darwin")).image()


def test_publish_image_refuses_an_existing_tag(tmp_path):
    copy_tree(tmp_path)
    _package_project(tmp_path)

    def handler(args, _input, _cwd):
        if args[:2] == ["curl", "-fsI"]:
            return Result(0, "", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    with pytest.raises(VmbootError, match="already on the registry"):
        Publisher(Lab(tmp_path, runner=runner, platform="darwin")).image()
    head = next(call for call in runner.calls if call["args"][0] == "curl")
    assert head["args"][-1].endswith("/v2/stratum-platform/vmboot/manifests/0.1.3")
    assert not [call for call in runner.calls if call["args"][:2] == ["docker", "build"]]


def test_publish_image_builds_and_pushes(tmp_path, capsys):
    copy_tree(tmp_path)
    _package_project(tmp_path)

    def handler(args, _input, _cwd):
        if args[:2] == ["curl", "-fsI"]:
            return Result(1, "", "404")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    assert Publisher(Lab(tmp_path, runner=runner, platform="darwin")).image() == 0
    build = next(call for call in runner.calls if call["args"][:2] == ["docker", "build"])
    assert build["args"][build["args"].index("--platform") + 1] == "linux/amd64"
    tag = "stratum-registry-macbook.labnet-01.ts.net/stratum-platform/vmboot:0.1.3"
    assert build["args"][build["args"].index("-t") + 1] == tag
    assert build["args"][-1] == str(tmp_path / "vmboot-package")
    push = next(call for call in runner.calls if call["args"][:2] == ["docker", "push"])
    assert push["args"][2] == tag
    assert f'vmboot_registry_image = "{tag}"' in capsys.readouterr().out


def test_cleanup_without_a_client_secret_does_not_call_the_api(tmp_path):
    copy_tree(tmp_path)
    called = []
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat-macbook")
    Tailnet(opener=lambda request: called.append(request)).cleanup(tmp_path, vm, "labnet-01")
    assert called == []
