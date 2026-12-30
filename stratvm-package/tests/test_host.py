import hashlib
import json
import shutil
import struct
import tarfile
import tomllib
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from stratvm.cli import _build_parser
from stratvm.errors import StratvmError
from stratvm.host.actions import actions_text
from stratvm.host.backup import _stale_public_wheels
from stratvm.host.boxes import Boxes, box_role, recompress_box, stale_box_versions
from stratvm.host.bundle import host_bundle, installed, record_install
from stratvm.host.hook import install_tools, session_start, tool_report
from stratvm.host.ops import Lab, accepted_gate, ordered
from stratvm.host.pipeline import Pipeline
from stratvm.host.publish import (
    Publisher,
    lab_version,
    newest_dist_version,
    release_version,
    stale_files,
    stale_tags,
)
from stratvm.host.remote import remote_args
from stratvm.host.tailnet import Tailnet, client_id_from
from stratvm.host.tasks import lab_actions_text, write_tasks
from stratvm.inventory import load_inventory
from stratvm.render import render_vm_env
from stratvm.run import Result

ROOT = Path(__file__).resolve().parent / "fixtures"
STAMP = "20261128130512"
FIXTURE = load_inventory(ROOT / "inventory.toml")
REGISTRY_HOST = FIXTURE.lab.registry_host
REGISTRY_URL = FIXTURE.lab.registry_url
TAILNET = FIXTURE.lab.tailnet


def _argv(call):
    return " ".join(call["args"])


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
            raise StratvmError(result.err or result.out or "failed")
        return result


def copy_tree(tmp_path):
    vm = tmp_path / "vm"
    vm.mkdir()
    shutil.copy(ROOT / "inventory.toml", vm / "inventory.toml")
    shutil.copytree(ROOT / "secrets-template", vm / "secrets-template")
    inventory = load_inventory(vm / "inventory.toml")
    for item in inventory.vms:
        (vm / "machines" / item.name).mkdir(parents=True)
    return inventory


def status(state):
    return Result(0, f"1,default,state,{state}\n", "")


def test_order_starts_with_admin_and_stops_with_admin():
    inventory = load_inventory(ROOT / "inventory.toml")
    create = [vm.name for vm in ordered(inventory, inventory.group("macbook"), "create")]
    stop = [vm.name for vm in ordered(inventory, inventory.group("macbook"), "stop")]
    assert create == ["admin", "registry", "dev", "uat"]
    assert stop == ["uat", "dev", "registry", "admin"]


def test_create_group_brings_admin_up_before_the_others(tmp_path):
    copy_tree(tmp_path)
    booted = set()

    def handler(args, _input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:2] == ["vagrant", "up"]:
            booted.add(name)
            return Result(0, "", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running" if name in booted else "not_created")
        if args[:2] == ["vagrant", "ssh-config"]:
            return Result(0, "Host default\n  HostName 127.0.0.1\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    Lab(tmp_path, runner=runner, platform="darwin").create_group("macbook")
    ups = [Path(call["cwd"]).name for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]
    assert ups == ["admin", "registry", "dev", "uat"]
    rsynced = [
        Path(call["cwd"]).name for call in runner.calls if call["args"][:2] == ["vagrant", "rsync"]
    ]
    assert rsynced == ["admin", "registry", "uat"]
    syncs = [call for call in runner.calls if "sync-stacks" in _argv(call)]
    assert len(syncs) == 1
    assert "--server" not in _argv(syncs[0])


def _record_power(events, states):
    def handler(args, _input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status(states.get(name, "not_created"))
        if args[:2] == ["vagrant", "halt"]:
            states[name] = "poweroff"
            events.append(("halt", name))
            return Result(0, "", "")
        if args[:2] == ["vagrant", "up"]:
            states[name] = "running"
            events.append(("up", name))
            return Result(0, "", "")
        if args[:3] == ["vagrant", "ssh", "-c"]:
            if "docker restart" in args[3]:
                events.append(("periphery", name))
            elif "docker ps" in args[3]:
                if ".Names" in args[3]:
                    lines = [
                        f"lab-{service}-1\tUp"
                        for service in ("tailscale", "routes", "boxes", "pypi", "images", "catalog")
                    ]
                    return Result(0, "\n".join(lines) + "\n", "")
                events.append(("wait", name))
                return Result(0, "Up 2 seconds\n", "")
        return Result(0, "", "")

    return handler


def test_restart_stops_then_starts_and_waits_for_periphery(tmp_path):
    copy_tree(tmp_path)
    events = []
    slept = []
    runner = FakeRunner(_record_power(events, {"uat": "running"}))
    lab = Lab(tmp_path, runner=runner, platform="darwin", sleep=slept.append)
    assert lab.restart("uat") == 0
    assert events == [
        ("halt", "uat"),
        ("up", "uat"),
        ("periphery", "uat"),
        ("wait", "uat"),
    ]
    assert slept == [5]


def test_restart_skips_periphery_on_admin(tmp_path):
    copy_tree(tmp_path)
    events = []
    runner = FakeRunner(_record_power(events, {"admin": "running"}))
    assert Lab(tmp_path, runner=runner, platform="darwin").restart("admin") == 0
    assert [kind for kind, _name in events] == ["halt", "up"]


def test_restart_group_stops_in_reverse_and_starts_forward(tmp_path):
    copy_tree(tmp_path)
    events = []
    slept = []
    states = {name: "running" for name in ("admin", "registry", "dev", "uat")}
    runner = FakeRunner(_record_power(events, states))
    lab = Lab(
        tmp_path,
        runner=runner,
        platform="darwin",
        sleep=slept.append,
        http=lambda _url: 200,
    )
    assert lab.restart_group("macbook") == 0
    assert [name for kind, name in events if kind == "halt"] == [
        "uat",
        "dev",
        "registry",
        "admin",
    ]
    assert [name for kind, name in events if kind == "up"] == [
        "admin",
        "registry",
        "dev",
        "uat",
    ]
    assert [name for kind, name in events if kind == "periphery"] == [
        "registry",
        "dev",
        "uat",
    ]
    assert [name for kind, name in events if kind == "wait"] == [
        "registry",
        "dev",
        "uat",
    ]
    assert slept == [5]


def test_pull_images_runs_the_guest_command(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda args, _input, _cwd: status("running"))
    assert Lab(tmp_path, runner=runner, platform="darwin").pull_images("dev") == 0
    ssh = [call["args"][3] for call in runner.calls if call["args"][:3] == ["vagrant", "ssh", "-c"]]
    assert ssh == ["sudo stratvm guest pull-images"]


def test_update_containers_group_runs_admin_first(tmp_path):
    copy_tree(tmp_path)
    names = []

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "guest update-containers" in args[3]:
            names.append(Path(cwd).name)
        return Result(0, "", "")

    Lab(tmp_path, runner=FakeRunner(handler), platform="darwin").update_containers_group("macbook")
    assert names == ["admin", "registry", "dev", "uat"]


def test_pull_images_group_relays_without_a_key(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[0] == "tailscale":
            return Result(0, "lab-admin active\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    Lab(tmp_path, runner=runner, platform="darwin").pull_images_group("desktop")
    ssh = [call for call in runner.calls if call["args"][0] == "ssh"]
    assert len(ssh) == 1
    assert "pull-images --group desktop" in ssh[0]["args"][-1]
    assert "--key-stdin" not in ssh[0]["args"][-1]


def test_gate_allows_inventory_targets_and_rejects_the_rest():
    inventory = load_inventory(ROOT / "inventory.toml")
    assert accepted_gate("update uat", inventory, "macbook") == ["update", "uat"]
    assert accepted_gate("delete dev", inventory, "macbook") == ["delete", "dev"]
    assert accepted_gate("restart uat", inventory, "macbook") == ["restart", "uat"]
    assert accepted_gate("release uat", inventory, "macbook") == ["release", "uat"]
    assert accepted_gate("refresh uat", inventory, "macbook") == ["refresh", "uat"]
    assert accepted_gate("create uat --key-stdin", inventory, "macbook") == [
        "create",
        "uat",
        "--key-stdin",
    ]
    assert accepted_gate("create uat-linux --key-stdin", inventory, "desktop") == [
        "create",
        "uat-linux",
        "--key-stdin",
    ]
    assert accepted_gate("box-status", inventory, "macbook") == ["box-status"]
    assert accepted_gate("box-status", inventory, "desktop") == ["box-status"]
    assert accepted_gate("registry backup", inventory, "macbook") == ["registry", "backup"]
    for command in (
        "update admin",
        "delete admin",
        "start admin",
        "restart admin",
        "pull-images dev",
        "update-containers dev",
        "update-images dev",
        "release admin",
        "refresh admin",
        "release uat-linux",
        "refresh dev",
        "start --group macbook",
        "restart",
        "restart --group",
        "restart --group nope",
        "start unknown-vm",
        "gate restart uat",
        "open uat",
        "start dev --key-stdin",
        "create uat-linux",
        "start dev",
        "box-status uat",
        "box-status --key-stdin",
    ):
        host = "desktop" if "dev" in command and command.startswith("start ") else "macbook"
        if command == "create uat-linux":
            host = "macbook"
        with pytest.raises(StratvmError):
            accepted_gate(command, inventory, host)
    with pytest.raises(StratvmError):
        accepted_gate("registry backup", inventory, "desktop")


def test_gate_invokes_the_host_command(tmp_path):
    copy_tree(tmp_path)
    seen = []
    lab = Lab(tmp_path, runner=FakeRunner(lambda *_args: Result(0, "", "")), platform="darwin")
    assert lab.gate("start dev", invoke=lambda argv: seen.append(argv) or 0) == 0
    assert seen == [["host", "start", "dev"]]


def test_relay_key_installs_a_forced_command(tmp_path):
    copy_tree(tmp_path)
    auth = tmp_path / "authorized_keys"

    def handler(args, _input, _cwd):
        if args[0] == "ssh-keygen":
            dest = Path(args[args.index("-f") + 1])
            dest.write_text("private\n")
            dest.with_name(dest.name + ".pub").write_text("ssh-ed25519 AAAArelay komodo-relay\n")
            return Result(0, "", "")
        if args[0] == "ssh-keyscan":
            host = args[-1]
            assert host in {"lab-mac", "desktop"}
            return Result(0, f"{host} ssh-ed25519 AAAAhost\n", "")
        if args[0] == "ssh":
            assert args[1:][:1] == ["-o"]
            assert "desktop" in args
            assert args[-2:] == ["bash", "-s"]
            assert "cd /home/lab/Projects/lab &&" in (_input or "")
            return Result(0, "Installed the relay key in $dest.\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert lab.relay_key(authorized_keys=auth) == 0
    text = auth.read_text()
    gate = 'PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin .venv/bin/stratvm host gate"'
    assert gate in text
    assert text.strip().endswith("ssh-ed25519 AAAArelay komodo-relay")
    known = tmp_path / "secrets" / "vms" / "admin" / "komodo-relay" / "known_hosts"
    known_text = known.read_text()
    assert "lab-mac" in known_text
    assert "desktop" in known_text
    remote = [call for call in runner.calls if call["args"][0] == "ssh"]
    assert len(remote) == 1
    assert "desktop" in remote[0]["args"]
    runner.calls.clear()
    assert lab.relay_key(authorized_keys=auth) == 0
    assert not [call for call in runner.calls if call["args"][0] == "ssh-keygen"]


def test_stop_group_halts_admin_last(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda args, _input, _cwd: status("running"))
    Lab(tmp_path, runner=runner, platform="darwin").stop_group("macbook")
    halts = [
        Path(call["cwd"]).name for call in runner.calls if call["args"][:2] == ["vagrant", "halt"]
    ]
    assert halts == ["uat", "dev", "registry", "admin"]


def test_desktop_group_relays_the_key_and_checks_the_tailnet(tmp_path):
    copy_tree(tmp_path)
    secret = tmp_path / "secrets" / "vms" / "admin"
    secret.mkdir(parents=True)
    (secret / "komodo.env").write_text("KOMODO_ONBOARDING_KEY=relay-key\n")

    def handler(args, _input, _cwd):
        if args[0] == "tailscale":
            return Result(0, "lab-admin active\n", "")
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
    with pytest.raises(StratvmError, match="not on the tailnet"):
        Lab(tmp_path, runner=runner, platform="darwin").start_group("desktop")


def test_update_refuses_a_missing_vm(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: status("not_created"))
    tailnet = RecordingTailnet()
    with pytest.raises(StratvmError, match="does not exist"):
        Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet).update("dev")
    assert tailnet.calls == []


def test_remote_command_quotes_the_repo():
    args = remote_args("desktop", "/home/lab/Projects/lab", ["create", "uat-linux"])
    assert args[0] == "ssh"
    assert args[1] == "desktop"
    assert "cd /home/lab/Projects/lab &&" in args[2]
    assert ".venv/bin/stratvm host create uat-linux" in args[2]


def test_open_uses_vagrant_locally_and_ssh_for_the_desktop(tmp_path):
    copy_tree(tmp_path)
    lab = Lab(tmp_path, runner=FakeRunner(lambda *_args: Result(0, "", "")), platform="darwin")
    assert lab.open_argv("dev")[:2] == ["vagrant", "ssh"]
    remote = lab.open_argv("uat-linux")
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

    assert session_start(lab, finder, plugins={"vagrant-qemu"}) == 0
    ups = [call["args"] for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]
    assert ups == [["vagrant", "up", "--no-provision"]]
    seen["state"] = "not_created"
    runner.calls.clear()
    assert session_start(lab, finder, plugins={"vagrant-qemu"}) == 0
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]


def test_create_and_delete_stream_vagrant_output(tmp_path):
    copy_tree(tmp_path)
    phase = {"delete": False}

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            name = Path(cwd).name if cwd else ""
            if name == "admin":
                return status("running")
            if phase["delete"]:
                return status("poweroff")
            return status("not_created")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("uat") == 0
    create = [call for call in runner.calls if call["args"][0] == "vagrant"]
    assert [(call["args"][1], call["stream"]) for call in create] == [
        ("status", False),
        ("box", False),
        ("up", True),
        ("rsync", True),
        ("provision", True),
        ("upload", True),
        ("ssh", False),
        ("provision", True),
        ("status", False),
        ("ssh", False),
    ]
    assert create[1]["args"] == ["vagrant", "box", "list"]
    assert create[2]["args"] == ["vagrant", "up", "--no-provision"]
    assert [call["args"][3] for call in create if call["args"][1] == "provision"] == [
        "bootstrap",
        "stratvm",
    ]
    assert "--server lab-uat" in _argv(create[-1])
    machine = tmp_path / "vm" / "machines" / "uat"
    assert installed(machine) == host_bundle().identity()
    runner.calls.clear()
    phase["delete"] = True
    assert lab.delete("uat") == 0
    assert installed(machine)["digest"] == ""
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


def test_tasks_check_covers_both_files(tmp_path):
    copy_tree(tmp_path)
    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    write_tasks(tmp_path, inventory)
    write_tasks(tmp_path, inventory, check=True)
    actions = tmp_path / "vm" / "guest" / "komodo" / "actions.json"
    actions.write_text("{}\n")
    with pytest.raises(StratvmError, match="actions.json"):
        write_tasks(tmp_path, inventory, check=True)


def test_lab_actions_merge_and_keep_generated_bytes(tmp_path):
    copy_tree(tmp_path)
    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    write_tasks(tmp_path, inventory)
    generated = tmp_path / "vm" / "guest" / "komodo" / "actions.json"
    assert generated.read_text() == actions_text(inventory)
    lab = tmp_path / "vm" / "komodo"
    lab.mkdir()
    (lab / "actions.json").write_text(
        json.dumps(
            {
                "actions": [
                    {
                        "name": "home-status",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    }
                ],
                "procedures": [
                    {
                        "name": "home-status",
                        "stages": [
                            {
                                "name": "run",
                                "enabled": True,
                                "executions": [
                                    {
                                        "enabled": True,
                                        "execution": {
                                            "type": "RunAction",
                                            "params": {"action": "home-status"},
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
        + "\n"
    )
    write_tasks(tmp_path, inventory)
    payload = json.loads(generated.read_text())
    names = {row["name"] for row in payload["actions"]}
    assert "home-status" in names
    assert "stratvm-pull-images-admin" in names
    assert payload["scripts"]["run"]
    assert generated.read_text() == lab_actions_text(tmp_path, inventory)


def test_lab_actions_reject_reserved_and_duplicate_names(tmp_path):
    copy_tree(tmp_path)
    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    lab = tmp_path / "vm" / "komodo"
    lab.mkdir()
    (lab / "actions.json").write_text(
        json.dumps(
            {
                "actions": [
                    {
                        "name": "stratvm-custom",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    }
                ]
            }
        )
    )
    with pytest.raises(StratvmError, match="reserved"):
        write_tasks(tmp_path, inventory)
    (lab / "actions.json").write_text(
        json.dumps(
            {
                "actions": [
                    {
                        "name": "stratvm-pull-images-admin",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    }
                ]
            }
        )
    )
    with pytest.raises(StratvmError, match="reserved"):
        write_tasks(tmp_path, inventory)
    (lab / "actions.json").write_text(
        json.dumps(
            {
                "actions": [
                    {
                        "name": "home-status",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    },
                    {
                        "name": "home-status",
                        "script": "run",
                        "arguments": {"server": "lab-admin", "command": "true"},
                    },
                ]
            }
        )
    )
    with pytest.raises(StratvmError, match="repeats"):
        write_tasks(tmp_path, inventory)


def test_admin_has_no_role_box():
    inventory = load_inventory(ROOT / "inventory.toml")
    assert box_role(inventory, inventory.vm("dev")) == "agent"
    assert box_role(inventory, inventory.vm("admin")) is None
    with pytest.raises(StratvmError, match="is not packaged"):
        box_role(inventory, inventory.vm("registry"))


def _box_handler(catalogs):
    def handler(args, input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:1] == ["curl"]:
            if "-o" in args:
                dest = Path(args[args.index("-o") + 1])
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"parent")
                return Result(0, "", "")
            return Result(0, "{}", "")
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
    assert repackage["args"][3:] == ["debian/trixie64", "libvirt", "13.20260519.1"]
    upload = next(call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"])
    assert upload["args"][3] == ("/srv/lab-boxes/debian/trixie64/13.20260519.1/libvirt.box")
    written = json.loads(catalogs["written"])
    assert written["versions"][-1]["version"] == "13.20260519.1"
    checksum = written["versions"][-1]["providers"][0]["checksum"]
    assert checksum == hashlib.sha256(b"mirrored").hexdigest()
    assert "description" not in written
    assert _ssh_commands(runner, "sudo rm") == []


def _builder_calls(runner, root):
    builder = str(root / "vm" / "builder")
    return [call for call in runner.calls if call["cwd"] == builder]


def test_package_base_stamps_the_catalog_and_drops_old_versions(tmp_path):
    copy_tree(tmp_path)
    _write_root(tmp_path)
    current = json.dumps(
        {
            "name": "lab/base",
            "description": "Parent: debian/trixie64",
            "versions": [{"version": "2026.1126.1", "providers": []}],
        }
    )
    parent = json.dumps(
        {
            "name": "debian/trixie64",
            "versions": [{"version": "13.20260519.1", "providers": []}],
        }
    )
    catalogs = {
        "/srv/lab-boxes/lab/base/catalog.json": current,
        "/srv/lab-boxes/debian/trixie64/catalog.json": parent,
    }
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    version = f"0.1.{STAMP}.dev"
    assert Boxes(lab).package("base", STAMP) == 0
    packaged = [
        call["args"][call["args"].index("--output") + 1]
        for call in runner.calls
        if call["args"][:2] == ["vagrant", "package"]
    ]
    expected = tmp_path / "build" / "boxes" / f"lab-base-{version}.box"
    assert packaged == [str(expected)]
    upload = next(call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"])
    assert upload["args"][3].endswith(f"/lab/base/{version}/libvirt.box")
    builder = _builder_calls(runner, tmp_path)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    for call in builder:
        assert call["env"]["STRATVM_BUILD_PARENT"] == "debian/trixie64"
        assert call["env"]["STRATVM_BUILD_PARENT_VERSION"] == "13.20260519.1"
    up = next(call for call in builder if call["args"][:2] == ["vagrant", "up"])
    assert up["env"]["STRATVM_BUILD_LAYER"] == "base"
    assert "STRATVM_BUILD_HUB" not in up["env"]
    assert up["env"]["STRATVM_BUILD_PARENT_URL"].startswith("file:")
    written = json.loads(catalogs["written"])
    assert [item["version"] for item in written["versions"]] == [version]
    provider = written["versions"][-1]["providers"][0]
    assert provider["name"] == "libvirt"
    assert provider["architecture"] == "amd64"
    assert provider["checksum_type"] == "sha256"
    assert provider["checksum"] == hashlib.sha256(b"boxed").hexdigest()
    assert provider["url"] == f"{REGISTRY_URL}/boxes/lab/base/{version}/libvirt.box"
    assert written["description"] == "Parent: debian/trixie64 13.20260519.1"
    destroys = [call for call in runner.calls if call["args"][:2] == ["vagrant", "destroy"]]
    assert len(destroys) == 2


def test_package_agent_uses_the_newest_base(tmp_path):
    copy_tree(tmp_path)
    _write_root(tmp_path)
    newest = "0.1.20261126130000"
    parent = json.dumps(
        {
            "name": "lab/base",
            "versions": [
                {"version": "0.1.20261126120000", "providers": []},
                {"version": "2026.1126.10", "providers": []},
                {"version": newest, "providers": []},
                {"version": "0.1.20261126100000", "providers": []},
            ],
        }
    )
    catalogs = {
        "/srv/lab-boxes/lab/base/catalog.json": parent,
        "/srv/lab-boxes/lab/agent/catalog.json": json.dumps(
            {"name": "lab/agent", "versions": [{"version": "2026.1126.1", "providers": []}]}
        ),
    }
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    version = f"0.1.{STAMP}.dev"
    assert Boxes(lab).package("agent", STAMP) == 0
    builder = _builder_calls(runner, tmp_path)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    for call in builder:
        assert call["env"]["STRATVM_BUILD_PARENT"] == "lab/base"
        assert call["env"]["STRATVM_BUILD_PARENT_VERSION"] == newest
    up = next(call for call in builder if call["args"][:2] == ["vagrant", "up"])
    assert up["env"]["STRATVM_BUILD_LAYER"] == "vm"
    assert "STRATVM_BUILD_HUB" not in up["env"]
    written = json.loads(catalogs["written"])
    assert written["description"] == f"Parent: lab/base {newest}"
    assert [item["version"] for item in written["versions"]] == [version]


def test_package_refuses_when_the_parent_is_missing(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(_box_handler({}))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="Run stratvm host box package base first"):
        Boxes(lab).package("agent", STAMP)
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]


def _build_lab(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(_box_handler({}))
    return Lab(tmp_path, runner=runner, platform="linux"), runner


def test_box_build_needs_no_registry(tmp_path):
    lab, runner = _build_lab(tmp_path)
    parent = tmp_path / "debian.box"
    parent.write_bytes(b"debian")
    seen = {}
    handler = runner.handler

    def capture(args, input, cwd):
        if args[:2] == ["vagrant", "up"]:
            url = runner.calls[-1]["env"]["STRATVM_BUILD_PARENT_URL"]
            seen["catalog"] = json.loads(Path(url.removeprefix("file://")).read_text())
            seen["profile"] = json.loads((Path(cwd) / "profile.json").read_text())
        return handler(args, input, cwd)

    runner.handler = capture
    output = tmp_path / "out" / "base.box"
    assert Boxes(lab).build("base", "0.2.0", output, parent_file=parent) == 0
    assert output.read_bytes() == b"boxed"
    builder = _builder_calls(runner, tmp_path)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    assert builder == runner.calls
    assert builder[1]["env"]["STRATVM_BUILD_LAYER"] == "base"
    version = seen["catalog"]["versions"][0]
    assert seen["catalog"]["name"] == "debian/trixie64"
    assert version["version"] == "13.20260519.1"
    assert version["providers"][0]["url"] == parent.resolve().as_uri()
    assert version["providers"][0]["checksum"] == hashlib.sha256(b"debian").hexdigest()
    assert "STRATVM_IMAGE" not in seen["profile"]["bootstrap"]


def test_box_build_agent_needs_the_base_file(tmp_path):
    lab, runner = _build_lab(tmp_path)
    with pytest.raises(StratvmError, match="--parent"):
        Boxes(lab).build("agent", "0.2.0", tmp_path / "agent.box")
    base = tmp_path / "base.box"
    base.write_bytes(b"base")
    assert Boxes(lab).build("agent", "0.2.0", tmp_path / "agent.box", parent_file=base) == 0
    env = _builder_calls(runner, tmp_path)[1]["env"]
    assert env["STRATVM_BUILD_PARENT"] == "lab/base"
    assert env["STRATVM_BUILD_PARENT_VERSION"] == "0.2.0"
    assert env["STRATVM_BUILD_LAYER"] == "vm"


def test_box_build_refuses_a_box_github_would_reject(tmp_path, monkeypatch):
    lab, _runner = _build_lab(tmp_path)
    monkeypatch.setattr("stratvm.host.boxes.MAX_BOX_BYTES", 5)
    with pytest.raises(StratvmError, match="must be under"):
        Boxes(lab).build("base", "0.2.0", tmp_path / "base.box")


def _box_tar(path, payload):
    image = path.parent / "box.img"
    meta = path.parent / "metadata.json"
    image.write_bytes(payload)
    meta.write_text('{"provider":"libvirt"}\n')
    with tarfile.open(path, "w") as archive:
        archive.add(image, arcname="box.img")
        archive.add(meta, arcname="metadata.json")


def test_recompress_repacks_an_uncompressed_image(tmp_path):
    box = tmp_path / "role.box"
    _box_tar(box, b"q" * 40)

    def handler(args, _input, _cwd):
        if args[:3] == ["qemu-img", "check", "--output=json"]:
            return Result(0, json.dumps({"compressed-clusters": 0}), "")
        if args[:2] == ["qemu-img", "convert"]:
            Path(args[-1]).write_bytes(b"small")
            return Result(0, "", "")
        return Result(1, "", "unexpected")

    runner = FakeRunner(handler)
    recompress_box(box, runner)
    with tarfile.open(box) as archive:
        assert archive.extractfile("box.img").read() == b"small"
        assert archive.extractfile("metadata.json").read().startswith(b"{")
    assert ["qemu-img", "convert", "-c"] == runner.calls[1]["args"][:3]


def test_recompress_leaves_a_compressed_image(tmp_path):
    box = tmp_path / "role.box"
    _box_tar(box, b"already")
    before = box.read_bytes()

    def handler(args, _input, _cwd):
        if args[:3] == ["qemu-img", "check", "--output=json"]:
            return Result(0, json.dumps({"compressed-clusters": 3}), "")
        return Result(1, "", "unexpected")

    runner = FakeRunner(handler)
    recompress_box(box, runner)
    assert box.read_bytes() == before
    assert all(call["args"][:2] != ["qemu-img", "convert"] for call in runner.calls)


def test_tool_report_on_linux_names_libvirt():
    text = tool_report(lambda _name: "", platform="linux", plugins=set(), groups=set())
    assert "qemu-system-x86" in text
    assert "vagrant-libvirt --plugin-version 0.12.2" in text
    assert "libvirt group" in text


def test_tool_report_on_macos_is_empty_when_the_tools_are_present():
    text = tool_report(
        lambda _name: "/usr/bin/tool",
        platform="darwin",
        plugins={"vagrant-qemu"},
    )
    assert text == ""


def test_install_tools_on_macos_installs_qemu_and_the_plugin():
    runner = FakeRunner(lambda *_args: Result(0, "", ""))

    def finder(name):
        if name in {"brew", "vagrant"}:
            return f"/usr/bin/{name}"
        return ""

    assert install_tools(runner, finder, platform="darwin", plugins=set()) == 0
    assert runner.calls[0]["args"][:3] == ["/usr/bin/brew", "install", "qemu"]
    assert runner.calls[1]["args"] == [
        "vagrant",
        "plugin",
        "install",
        "vagrant-qemu",
        "--plugin-version",
        "0.8.0",
    ]


def test_package_ignores_an_old_scheme_parent(tmp_path):
    copy_tree(tmp_path)
    parent = json.dumps(
        {
            "name": "lab/base",
            "versions": [{"version": "2026.1126.10", "providers": []}],
        }
    )
    catalogs = {"/srv/lab-boxes/lab/base/catalog.json": parent}
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="Run stratvm host box package base first"):
        Boxes(lab).package("agent", STAMP)
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "up"]]


def test_published_ignores_old_stratvm_versions(tmp_path):
    copy_tree(tmp_path)
    catalogs = {
        "/srv/lab-boxes/lab/base/catalog.json": json.dumps(
            {"name": "lab/base", "versions": [{"version": "2026.1128.1"}]}
        ),
        "/srv/lab-boxes/debian/trixie64/catalog.json": json.dumps(
            {"name": "debian/trixie64", "versions": [{"version": "13.20260519.1"}]}
        ),
    }
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    boxes = Boxes(lab)
    assert boxes.published("lab/base") is False
    assert boxes.published("debian/trixie64") is True


def test_read_catalog_accepts_json_wrapped_in_ssh_noise(tmp_path):
    copy_tree(tmp_path)
    body = json.dumps(
        {
            "name": "debian/trixie64",
            "versions": [{"version": "13.20260519.1", "providers": []}],
        }
    )
    catalogs = {
        "/srv/lab-boxes/debian/trixie64/catalog.json": (
            f"vagrant: checkpoint notice\n{body}\nConnection to 127.0.0.1 closed.\n"
        )
    }
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    catalog = Boxes(lab)._read_catalog(lab.registry(), "debian/trixie64")
    assert catalog["versions"][0]["version"] == "13.20260519.1"
    cat = next(
        call
        for call in runner.calls
        if call["args"][:3] == ["vagrant", "ssh", "-c"] and call["args"][3].startswith("cat ")
    )
    assert cat["args"][-1] == "--no-tty"


def test_read_catalog_rejects_text_that_is_not_json(tmp_path):
    copy_tree(tmp_path)
    catalogs = {"/srv/lab-boxes/debian/trixie64/catalog.json": "not json\n"}
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="is not valid JSON"):
        Boxes(lab)._read_catalog(lab.registry(), "debian/trixie64")


def test_push_trims_the_catalog_and_removes_old_versions(tmp_path, capsys):
    copy_tree(tmp_path)
    old = [f"0.1.2026110{index}000000" for index in range(1, 5)]
    new = "0.1.20261105000000"
    catalogs = {
        "/srv/lab-boxes/lab/base/catalog.json": json.dumps(
            {"name": "lab/base", "versions": [{"version": version} for version in old]}
        )
    }
    listing = "\n".join([*old, new, "2026.1129.1", "catalog.json"]) + "\n"

    def handler(args, input, cwd):
        if args[:3] == ["vagrant", "ssh", "-c"] and args[3].startswith("ls -1 "):
            return Result(0, listing, "")
        return _box_handler(catalogs)(args, input, cwd)

    box_dir = tmp_path / "build" / "boxes"
    box_dir.mkdir(parents=True)
    current = box_dir / f"lab-base-{new}.box"
    current.write_bytes(b"new")
    (box_dir / f"lab-base-{old[0]}.box").write_bytes(b"old")
    (box_dir / f"lab-base-{old[3]}.box").write_bytes(b"kept")
    (box_dir / "lab-agent-0.1.20261101000000.box").write_bytes(b"agent")
    (box_dir / "debian-trixie64-13.20260519.1.box").write_bytes(b"debian")
    (box_dir / "lab-uat-1.box").write_bytes(b"legacy")
    (box_dir / "bento-debian.box").write_bytes(b"bento")
    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Boxes(lab).push("lab/base", new, current, "debian/trixie64 13.20260519.1") == 0
    written = json.loads(catalogs["written"])
    assert [item["version"] for item in written["versions"]] == [old[2], old[3], new]
    removed = _ssh_commands(runner, "sudo rm")
    assert len(removed) == 1
    for version in (old[0], old[1], "2026.1129.1"):
        assert f"/lab/base/{version}" in removed[0]
    for version in (old[2], old[3], new, "catalog.json"):
        assert f"/lab/base/{version}" not in removed[0]
    assert not (box_dir / f"lab-base-{old[0]}.box").exists()
    assert (box_dir / f"lab-base-{old[3]}.box").is_file()
    assert current.is_file()
    assert (box_dir / "lab-agent-0.1.20261101000000.box").is_file()
    assert (box_dir / "debian-trixie64-13.20260519.1.box").is_file()
    assert not (box_dir / "lab-uat-1.box").exists()
    assert not (box_dir / "bento-debian.box").exists()
    printed = capsys.readouterr().out
    assert "Pruned lab/base: removed 3 old versions." in printed
    assert ("Removed old box files from build/boxes: bento-debian.box, lab-uat-1.box") in printed


def test_push_keeps_a_pinned_box_version(tmp_path):
    copy_tree(tmp_path)
    inventory = tmp_path / "vm" / "inventory.toml"
    inventory.write_text(
        inventory.read_text().replace(
            'sync = "mount"\nbox = "lab/agent"\n',
            'sync = "mount"\nbox = "lab/agent"\nbox_version = "0.1.20261101000000"\n',
        )
    )
    pinned = "0.1.20261101000000"
    older = [f"0.1.2026110{index}000000" for index in range(1, 5)]
    new = "0.1.20261105000000"
    catalogs = {
        "/srv/lab-boxes/lab/agent/catalog.json": json.dumps(
            {"name": "lab/agent", "versions": [{"version": version} for version in older]}
        )
    }
    box = tmp_path / "build" / "boxes" / f"lab-agent-{new}.box"
    box.parent.mkdir(parents=True)
    box.write_bytes(b"agent")
    runner = FakeRunner(_box_handler(catalogs))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Boxes(lab).push("lab/agent", new, box, "") == 0
    written = [item["version"] for item in json.loads(catalogs["written"])["versions"]]
    assert pinned in written
    assert "0.1.20261102000000" not in written
    assert new in written


def test_package_refuses_a_stopped_registry(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda args, _input, _cwd: status("poweroff"))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="not running"):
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
    assert lab.delete("uat") == 0
    assert tailnet.calls == [{"vm": "uat", "tailnet": TAILNET, "drop_connected": True}]
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "destroy"]]


def test_delete_destroys_the_guest_before_its_tailscale_node(tmp_path):
    copy_tree(tmp_path)
    order = []
    tailnet = RecordingTailnet()

    def handler(args, _input, cwd):
        if args[:2] == ["vagrant", "destroy"]:
            order.append("destroy")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"uat": "poweroff"})
        return Result(0, "", "")

    def cleanup(*args, **kwargs):
        order.append(("tailnet", kwargs["drop_connected"]))
        return RecordingTailnet.cleanup(tailnet, *args, **kwargs)

    tailnet.cleanup = cleanup
    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.delete("uat") == 0
    assert order == ["destroy", ("tailnet", True)]


def test_create_refuses_an_existing_guest(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(
        lambda args, _input, cwd: (
            _states(cwd, {"uat": "poweroff", "admin": "running"})
            if args[:3] == ["vagrant", "status", "--machine-readable"]
            else Result(0, "", "")
        )
    )
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    with pytest.raises(StratvmError, match="already exists") as caught:
        lab.create("uat")
    assert "stratvm update uat" in str(caught.value)
    assert "stratvm apply" in str(caught.value)
    assert not any(call["args"][:2] == ["vagrant", "destroy"] for call in runner.calls)
    assert not any(call["args"][:2] == ["vagrant", "up"] for call in runner.calls)


def test_create_joins_a_missing_guest(tmp_path):
    copy_tree(tmp_path)
    order = []
    tailnet = RecordingTailnet()

    def handler(args, _input, cwd):
        if args[:2] == ["vagrant", "up"]:
            order.append("up")
        elif args[:2] == ["vagrant", "provision"]:
            order.append(args[3])
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"uat": "not_created", "admin": "running"})
        return Result(0, "", "")

    real_cleanup = tailnet.cleanup

    def cleanup(*args, **kwargs):
        order.append(("tailnet", kwargs["drop_connected"]))
        return real_cleanup(*args, **kwargs)

    tailnet.cleanup = cleanup
    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.create("uat") == 0
    assert order == [("tailnet", True), "up", "bootstrap", "stratvm", ("tailnet", False)]
    assert tailnet.calls[0]["tailnet"] == TAILNET
    sync = [call for call in runner.calls if "sync-stacks" in _argv(call)]
    assert len(sync) == 1
    assert "--server lab-uat" in _argv(sync[0])


def _installed_boxes(*names):
    return "".join(f"{name} (libvirt, 0.1.20261129214510)\n" for name in names)


def _box_home(tmp_path, monkeypatch, box):
    vagrant_home = tmp_path / "vagrant-home"
    box_dir = vagrant_home / "boxes" / box.replace("/", "-VAGRANTSLASH-")
    box_dir.mkdir(parents=True)
    (box_dir / "metadata_url").write_text("https://example.invalid/old.json")
    monkeypatch.setenv("VAGRANT_HOME", str(vagrant_home))
    return box_dir


def _create_handler(boxes):
    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "box", "list"]:
            return Result(0, boxes, "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("not_created")
        return Result(0, "", "")

    return handler


def test_create_updates_an_installed_unpinned_stratvm_box_before_up(tmp_path, monkeypatch):
    copy_tree(tmp_path)
    box_dir = _box_home(tmp_path, monkeypatch, "lab/agent")
    runner = FakeRunner(_create_handler(_installed_boxes("lab/agent", "debian/trixie64")))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("uat") == 0
    update = _call_at(runner.calls, lambda call: call["args"][:3] == ["vagrant", "box", "update"])
    up = _call_at(runner.calls, lambda call: _is_up(call, "uat"))
    assert update < up
    assert runner.calls[update]["args"] == [
        "vagrant",
        "box",
        "update",
        "--box",
        "lab/agent",
        "--provider",
        "libvirt",
    ]
    assert Path(runner.calls[update]["cwd"]) == tmp_path / "vm" / "machines" / "uat"
    catalog = f"{REGISTRY_URL}/boxes/lab/agent/catalog.json"
    assert (box_dir / "metadata_url").read_text() == catalog


def test_create_leaves_a_pinned_box_installed(tmp_path, monkeypatch):
    copy_tree(tmp_path)
    _box_home(tmp_path, monkeypatch, "debian/trixie64")
    agent = tmp_path / "vagrant-home" / "boxes" / "lab-VAGRANTSLASH-agent"
    agent.mkdir(parents=True)
    (agent / "metadata_url").write_text("https://example.invalid/old.json")
    runner = FakeRunner(_create_handler(_installed_boxes("lab/agent", "debian/trixie64")))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("admin") == 0
    assert not any(call["args"][:3] == ["vagrant", "box", "update"] for call in runner.calls)


def test_create_skips_box_update_when_the_box_is_not_installed(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(_create_handler(""))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("uat") == 0
    assert any(_is_up(call, "uat") for call in runner.calls)
    assert not any(call["args"][:3] == ["vagrant", "box", "update"] for call in runner.calls)


def _write_linked_box(path, backing):
    name = str(backing).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack(">4sIQI", b"QFI\xfb", 3, 20, len(name)) + name)


def _linked_box(tmp_path, name="uat"):
    return (
        tmp_path
        / "vm"
        / "machines"
        / name
        / ".vagrant"
        / "machines"
        / "default"
        / "qemu"
        / "vq_test"
        / "linked-box.img"
    )


def test_start_refuses_a_missing_backing_file_before_up(tmp_path):
    copy_tree(tmp_path)
    missing = tmp_path / "gone" / "box.img"
    image = _linked_box(tmp_path)
    _write_linked_box(image, missing)

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("poweroff")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match=r"box\.img") as caught:
        lab.start("uat")
    assert "Run stratvm create uat." in str(caught.value)
    with pytest.raises(StratvmError, match="Run stratvm create uat."):
        lab.update("uat")
    with pytest.raises(StratvmError, match="Run stratvm create uat."):
        lab.restart("uat")
    assert image.is_file()
    assert not any(call["args"][:2] == ["vagrant", "up"] for call in runner.calls)
    assert not any(call["args"][:2] == ["vagrant", "destroy"] for call in runner.calls)


def test_start_boots_when_the_backing_file_is_present(tmp_path):
    copy_tree(tmp_path)
    backing = tmp_path / "box.img"
    backing.write_bytes(b"base")
    _write_linked_box(_linked_box(tmp_path), backing)
    runner = FakeRunner(
        lambda args, _input, _cwd: (
            status("poweroff")
            if args[:3] == ["vagrant", "status", "--machine-readable"]
            else Result(0, "", "")
        )
    )
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert lab.start("uat") == 0
    assert any(call["args"][:2] == ["vagrant", "up"] for call in runner.calls)


def test_update_reclaims_the_hostname_and_syncs_that_server(tmp_path):
    copy_tree(tmp_path)
    tailnet = RecordingTailnet()

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"dev": "poweroff", "admin": "running"})
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.update("dev") == 0
    assert tailnet.calls == [{"vm": "dev", "tailnet": TAILNET, "drop_connected": False}]
    assert not [call for call in runner.calls if call["args"][:2] == ["vagrant", "destroy"]]
    sync = [call for call in runner.calls if "sync-stacks" in _argv(call)]
    assert len(sync) == 1
    assert "--server lab-dev" in _argv(sync[0])


def _write_pat(tmp_path):
    path = tmp_path / "secrets" / "ghcr-token"
    path.parent.mkdir(parents=True)
    path.write_text("token\n")
    return path


def _running(args, _input, _cwd):
    if args[:3] == ["vagrant", "status", "--machine-readable"]:
        return status("running")
    return Result(0, "", "")


def test_update_copies_the_inventory_onto_admin(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(_running)
    assert Lab(tmp_path, runner=runner, platform="darwin").update("admin") == 0
    installed = [
        call
        for call in runner.calls
        if call["args"][:3] == ["vagrant", "ssh", "-c"] and "inventory.toml" in call["args"][3]
    ]
    assert len(installed) == 1
    assert installed[0]["input"] == (tmp_path / "vm" / "inventory.toml").read_text()
    rsync = _call_at(runner.calls, lambda call: call["args"][:2] == ["vagrant", "rsync"])
    assert rsync < runner.calls.index(installed[0])


def test_update_uploads_the_ghcr_token(tmp_path):
    copy_tree(tmp_path)
    pat = _write_pat(tmp_path)
    runner = FakeRunner(_running)
    assert Lab(tmp_path, runner=runner, platform="darwin").update("registry") == 0
    uploads = [call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert len(uploads) == 2
    assert uploads[0]["args"][2:] == [str(pat), "/tmp/lab-ghcr-token"]
    ssh = [call["args"][3] for call in runner.calls if call["args"][:3] == ["vagrant", "ssh", "-c"]]
    assert ssh[0].startswith("sudo install -m 600")
    assert "/opt/lab-ghcr-token" in ssh[0]


def test_update_skips_a_placeholder_ghcr_token(tmp_path):
    copy_tree(tmp_path)
    _write_pat(tmp_path).write_text("replace-with-github-token\n")
    runner = FakeRunner(_running)
    assert Lab(tmp_path, runner=runner, platform="darwin").update("registry") == 0
    uploads = [call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert [call["args"][3] for call in uploads] == [f"/tmp/stratvm-{host_bundle().digest}.tar"]


def test_update_installs_the_cli_before_provisioning(tmp_path):
    copy_tree(tmp_path)
    seen = {}

    def handler(args, input, cwd):
        if args[:2] == ["vagrant", "upload"]:
            seen["data"] = Path(args[2]).read_bytes()
        if args[:4] == ["vagrant", "ssh", "-c", "sudo sh -s"]:
            seen["script"] = input
        return _running(args, input, cwd)

    runner = FakeRunner(handler)
    assert Lab(tmp_path, runner=runner, platform="darwin").update("registry") == 0
    assert seen["data"] == host_bundle().data
    assert "/opt/lab-generated/bootstrap.env" in seen["script"]
    assert "systemctl enable --now stratvm-guest.socket" in seen["script"]
    install = _call_at(runner.calls, lambda call: call["args"][3:4] == ["sudo sh -s"])
    provision = _call_at(runner.calls, lambda call: call["args"][1] == "provision")
    assert install < provision
    assert installed(tmp_path / "vm" / "machines" / "registry") == host_bundle().identity()


def test_failed_cli_install_is_not_recorded(tmp_path):
    copy_tree(tmp_path)

    def handler(args, input, cwd):
        if args[:4] == ["vagrant", "ssh", "-c", "sudo sh -s"]:
            return Result(1, "", "disk full")
        return _running(args, input, cwd)

    lab = Lab(tmp_path, runner=FakeRunner(handler), platform="darwin")
    with pytest.raises(StratvmError, match="disk full"):
        lab.update("registry")
    assert installed(tmp_path / "vm" / "machines" / "registry")["digest"] == ""


def _switch_to_public(root):
    path = Path(root) / "vm" / "inventory.toml"
    text = path.read_text()
    path.write_text(text.replace('source = "registry"', 'source = "public"'))


def test_inventory_parses_image_source_and_image_ref(tmp_path):
    inventory = load_inventory(ROOT / "inventory.toml")
    hello = next(item for item in inventory.images if item.name == "app")
    assert inventory.lab.image_source == "registry"
    assert hello.ghcr == "ghcr.io/example/app"
    assert inventory.lab.image_ref(hello) == (f"{REGISTRY_HOST}/lab/app:latest")
    copy_tree(tmp_path)
    _switch_to_public(tmp_path)
    ghcr = load_inventory(tmp_path / "vm" / "inventory.toml")
    hello = next(item for item in ghcr.images if item.name == "app")
    assert ghcr.lab.image_source == "public"
    assert ghcr.lab.image_ref(hello) == "ghcr.io/example/app:latest"
    text = render_vm_env(ghcr, ghcr.vm("dev"))
    assert "STRATVM_IMAGE_APP=ghcr.io/example/app:latest" in text


def test_update_uploads_the_ghcr_token_to_admin_and_dev(tmp_path):
    copy_tree(tmp_path)
    pat = _write_pat(tmp_path)

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(
                cwd,
                {
                    "admin": "running",
                    "dev": "running",
                    "registry": "running",
                },
            )
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert lab.update("admin") == 0
    admin_uploads = [call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert admin_uploads and admin_uploads[0]["args"][2:] == [str(pat), "/tmp/lab-ghcr-token"]
    runner.calls.clear()
    assert lab.update("dev") == 0
    dev_uploads = [call for call in runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert dev_uploads and dev_uploads[0]["args"][2:] == [str(pat), "/tmp/lab-ghcr-token"]


def test_update_containers_does_not_prepare_the_image_on_the_host(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(_running)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert lab.update_containers("registry") == 0
    ssh = [call["args"][3] for call in runner.calls if call["args"][:3] == ["vagrant", "ssh", "-c"]]
    assert ssh == ["sudo stratvm guest update-containers"]


def test_create_uploads_the_token_before_bootstrap(tmp_path):
    copy_tree(tmp_path)
    _write_pat(tmp_path)
    order = []

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("not_created")
        if args[:2] == ["vagrant", "upload"]:
            order.append("upload")
        elif args[:3] == ["vagrant", "provision", "--provision-with"]:
            order.append(args[3])
        elif args[:2] == ["vagrant", "up"]:
            order.append(tuple(args))
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("registry") == 0
    assert order.index("upload") < order.index("bootstrap")
    assert ("vagrant", "up", "--no-provision") in order


def test_registry_create_does_not_sync_stacks(tmp_path):
    copy_tree(tmp_path)
    tailnet = RecordingTailnet()
    runner = FakeRunner(lambda args, _input, _cwd: status("not_created"))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.create("registry") == 0
    assert [call["drop_connected"] for call in tailnet.calls] == [True, False]
    assert not [call for call in runner.calls if "sync-stacks" in _argv(call)]


SSH_CONFIG = "Host default\n  HostName 127.0.0.1\n  User vagrant\n"


def _registry_calls(runner):
    kinds = []
    for call in runner.calls:
        args = call["args"]
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker stop" in args[3]:
            kinds.append("stop")
        elif args[:3] == ["vagrant", "ssh", "-c"] and "docker start" in args[3]:
            kinds.append("start")
        elif args[:2] == ["vagrant", "ssh-config"]:
            kinds.append("ssh-config")
        elif args[:1] == ["rsync"]:
            kinds.append("rsync")
        elif args[:2] == ["vagrant", "destroy"]:
            kinds.append("destroy")
        elif args[:2] == ["vagrant", "up"]:
            kinds.append(tuple(args))
        elif args[:2] == ["vagrant", "provision"]:
            kinds.append(args[3])
        elif args[:3] == ["vagrant", "ssh", "-c"] and "mkdir" in args[3]:
            kinds.append("mkdir")
    return kinds


def test_delete_snapshots_a_running_registry_before_destroy(tmp_path, capsys):
    copy_tree(tmp_path)

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"registry": "running"})
        if args[:2] == ["vagrant", "ssh-config"]:
            return Result(0, SSH_CONFIG, "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.delete("registry") == 0
    assert _registry_calls(runner) == [
        "stop",
        "ssh-config",
        "rsync",
        "rsync",
        "rsync",
        "destroy",
    ]
    copies = [call for call in runner.calls if call["args"][:1] == ["rsync"]]
    assert [call["args"][-2] for call in copies] == [
        "default:/srv/lab-boxes/",
        "default:/srv/lab-packages/",
        "default:/srv/lab-images/",
    ]
    assert [Path(call["args"][-1]).name for call in copies] == ["boxes", "packages", "images"]
    assert all(call["stream"] is True for call in copies)
    assert "--rsync-path=sudo rsync" in copies[0]["args"]
    assert (tmp_path / "build" / "registry" / "images").is_dir()
    assert not (tmp_path / "build" / "registry.tmp").exists()
    assert "Saved the registry stores to build/registry." in capsys.readouterr().out


def test_delete_starts_a_stopped_registry_before_the_snapshot(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"registry": "poweroff"})
        if args[:2] == ["vagrant", "ssh-config"]:
            return Result(0, SSH_CONFIG, "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.delete("registry") == 0
    kinds = _registry_calls(runner)
    assert kinds[0] == ("vagrant", "up", "--no-provision")
    assert kinds[1:] == ["stop", "ssh-config", "rsync", "rsync", "rsync", "destroy"]


def test_delete_keeps_a_snapshot_when_the_registry_was_never_created(tmp_path):
    copy_tree(tmp_path)
    marker = tmp_path / "build" / "registry" / "boxes" / "marker"
    marker.parent.mkdir(parents=True)
    marker.write_text("keep")
    runner = FakeRunner(lambda args, _input, _cwd: status("not_created"))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.delete("registry") == 0
    assert marker.read_text() == "keep"
    assert _registry_calls(runner) == []


def test_snapshot_keeps_the_previous_copy_when_rsync_fails(tmp_path):
    copy_tree(tmp_path)
    marker = tmp_path / "build" / "registry" / "boxes" / "marker"
    marker.parent.mkdir(parents=True)
    marker.write_text("keep")

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"registry": "running"})
        if args[:2] == ["vagrant", "ssh-config"]:
            return Result(0, SSH_CONFIG, "")
        if args[:1] == ["rsync"]:
            return Result(1, "", "rsync failed")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    with pytest.raises(StratvmError, match="rsync failed"):
        lab.delete("registry")
    assert marker.read_text() == "keep"
    assert not (tmp_path / "build" / "registry.tmp").exists()
    assert "destroy" not in _registry_calls(runner)
    assert "start" in _registry_calls(runner)


def test_delete_does_not_snapshot_a_guest(tmp_path, capsys):
    copy_tree(tmp_path)

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"uat": "poweroff"})
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.delete("uat") == 0
    assert _registry_calls(runner) == ["destroy"]
    assert "Saved the registry stores" not in capsys.readouterr().out


def test_registry_create_restores_a_snapshot_before_stratvm(tmp_path, capsys):
    copy_tree(tmp_path)
    for name in ("boxes", "packages", "images"):
        folder = tmp_path / "build" / "registry" / name
        folder.mkdir(parents=True)
        (folder / "marker").write_text("keep\n")

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("not_created")
        if args[:2] == ["vagrant", "ssh-config"]:
            return Result(0, SSH_CONFIG, "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("registry") == 0
    kinds = _registry_calls(runner)
    assert "bootstrap" in kinds
    assert "stratvm" in kinds
    assert kinds.index("bootstrap") < kinds.index("mkdir")
    assert kinds.index("mkdir") < kinds.index("ssh-config")
    assert kinds.index("ssh-config") < kinds.index("rsync")
    assert kinds.index("rsync") < kinds.index("stratvm")
    copies = [call["args"][-1] for call in runner.calls if call["args"][:1] == ["rsync"]]
    assert copies == [
        "default:/srv/lab-boxes/",
        "default:/srv/lab-packages/",
        "default:/srv/lab-images/",
    ]
    printed = capsys.readouterr().out
    assert "Restored the registry stores for registry from build/registry." in printed
    assert "No registry snapshot" not in printed


def test_registry_create_starts_empty_without_a_snapshot(tmp_path, capsys):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda args, _input, _cwd: status("not_created"))
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("registry") == 0
    assert _registry_calls(runner) == [
        ("vagrant", "up", "--no-provision"),
        "bootstrap",
        "stratvm",
    ]
    assert not [call for call in runner.calls if call["args"][:1] == ["rsync"]]
    assert "No registry snapshot; stores start empty." in capsys.readouterr().out


def test_create_does_not_restore_a_guest(tmp_path, capsys):
    copy_tree(tmp_path)
    folder = tmp_path / "build" / "registry" / "boxes"
    folder.mkdir(parents=True)
    (folder / "marker").write_text("keep\n")

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return _states(cwd, {"uat": "not_created", "admin": "running"})
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.create("uat") == 0
    assert not [call for call in runner.calls if call["args"][:1] == ["rsync"]]
    assert "ssh-config" not in _registry_calls(runner)
    assert "Saved the registry stores" not in capsys.readouterr().out
    assert "Restored the registry stores" not in capsys.readouterr().out


def test_remote_create_syncs_stacks_on_this_machine(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[0] == "tailscale":
            return Result(0, "lab-admin active\n", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    tailnet = RecordingTailnet()
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=tailnet)
    assert lab.create("uat-linux") == 0
    assert tailnet.calls == []
    remote = [call for call in runner.calls if call["args"][0] == "ssh"]
    assert "create uat-linux" in remote[0]["args"][-1]
    sync = [call for call in runner.calls if "sync-stacks" in _argv(call)]
    assert len(sync) == 1
    assert "--server lab-uat-linux" in _argv(sync[0])


def test_sync_stacks_parsers_accept_a_server():
    guest = _build_parser().parse_args(
        ["guest", "sync-stacks", "--server", "lab-uat", "--redeploy"]
    )
    host = _build_parser().parse_args(["host", "sync-stacks", "--server", "lab-uat", "--redeploy"])
    assert guest.server == "lab-uat"
    assert host.server == "lab-uat"
    assert guest.redeploy is True
    assert host.redeploy is True
    plain = _build_parser().parse_args(["host", "sync-stacks"])
    assert plain.redeploy is False


def test_release_version_keeps_major_minor_and_the_stamp():
    assert release_version("0.1.0", STAMP) == f"0.1.{STAMP}"
    assert release_version("0.1.6", STAMP) == f"0.1.{STAMP}"


def test_lab_version_adds_the_dev_suffix():
    assert lab_version("0.1.0", STAMP) == f"0.1.{STAMP}.dev"


def test_backup_prune_keeps_dev_wheels_and_the_newest_public_releases():
    names = [
        "stratvm-0.0.20260101000000-py3-none-any.whl",
        "stratvm-0.0.20260102000000-py3-none-any.whl",
        "stratvm-0.0.20260103000000-py3-none-any.whl",
        "stratvm-0.0.20260104000000-py3-none-any.whl",
        "stratvm-0.1.20260105000000.dev-py3-none-any.whl",
    ]
    assert _stale_public_wheels(names, 3) == ["stratvm-0.0.20260101000000-py3-none-any.whl"]


def test_release_version_rejects_a_bad_stamp():
    with pytest.raises(StratvmError, match="stamp"):
        release_version("0.1.0", "20261128")
    with pytest.raises(StratvmError, match="stamp"):
        release_version("0.1.0", "20261128130512dev")


def test_release_version_rejects_a_base_without_major_minor():
    with pytest.raises(StratvmError, match="base"):
        release_version("1", STAMP)
    with pytest.raises(StratvmError, match="base"):
        release_version("0.beta.1", STAMP)


def test_stage_parser_accepts_a_package_and_a_stamp():
    staged = _build_parser().parse_args(["stage", "app-package", "--stamp", STAMP])
    assert staged.package == "app-package"
    assert staged.stamp == STAMP
    bare = _build_parser().parse_args(["stage", "stratvm"])
    assert bare.stamp == ""


def test_newest_dist_version_picks_the_highest_stamp():
    names = [
        "app_package-0.1.20260101000000-py3-none-any.whl",
        "app_package-0.1.20260101000000.tar.gz",
        "app_package-0.2.20251201000000-py3-none-any.whl",
        "README.txt",
    ]
    assert newest_dist_version(names) == "0.2.20251201000000"
    assert newest_dist_version(["README.txt"]) == ""


def test_release_parsers_name_a_vm_and_publish_names_are_optional():
    release = _build_parser().parse_args(["host", "release", "uat"])
    refresh = _build_parser().parse_args(["host", "refresh", "uat"])
    assert release.name == "uat"
    assert refresh.name == "uat"
    named = _build_parser().parse_args(["host", "publish", "image", "app"])
    bare = _build_parser().parse_args(["host", "publish", "python"])
    assert named.name == "app"
    assert bare.name is None
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["host", "republish"])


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
    path = tmp_path / "secrets" / "vms" / "uat"
    path.mkdir(parents=True)
    (path / "tailscale.env").write_text(text)


def _uat_devices():
    hostname = "lab-uat"
    tailnet = TAILNET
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
            "hostname": "lab-dev",
            "name": f"lab-dev.{tailnet}.ts.net",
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
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat")
    Tailnet(opener=api).cleanup(tmp_path, vm, TAILNET)
    token = _tailnet_calls(api, suffix="/oauth/token")[0][1]
    fields = parse_qs(token)
    assert fields["client_id"] == ["override-id"]
    assert fields["scope"] == ["devices:core"]
    assert fields["tags"] == ["tag:lab-uat"]
    deleted = [url.rsplit("/", 1)[-1] for url, _body in _tailnet_calls(api, method="DELETE")]
    assert deleted == ["offline", "numbered"]
    renames = _tailnet_calls(api, suffix="/name")
    assert len(renames) == 1
    assert renames[0][0].endswith("/device/suffix/name")
    assert json.loads(renames[0][1]) == {"name": "lab-uat"}
    assert not any(url.endswith("/device/other") for _method, url, _body in api.calls)


def test_cleanup_drops_a_connected_node_before_create(tmp_path):
    copy_tree(tmp_path)
    _secret(tmp_path, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(_uat_devices())
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat")
    Tailnet(opener=api).cleanup(tmp_path, vm, TAILNET, drop_connected=True)
    deleted = [url.rsplit("/", 1)[-1] for url, _body in _tailnet_calls(api, method="DELETE")]
    assert deleted == ["offline", "numbered", "suffix"]
    assert _tailnet_calls(api, suffix="/name") == []
    token = parse_qs(_tailnet_calls(api, suffix="/oauth/token")[0][1])
    assert token["client_id"] == ["k123"]


def test_cleanup_api_error_does_not_raise(tmp_path):
    copy_tree(tmp_path)
    _secret(tmp_path, "TS_AUTHKEY=tskey-client-k123-secret\n")
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat")

    def explode(_request):
        raise urllib.error.URLError("down")

    Tailnet(opener=explode).cleanup(tmp_path, vm, TAILNET, drop_connected=True)


def _write_root(root, version="0.1.0"):
    (root / "pyproject.toml").write_text(f'[project]\nname = "lab"\nversion = "{version}"\n')


def _write_project(root, name, version):
    package = root / name
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "{version}"\n')


def _lab_root(tmp_path):
    root = tmp_path / "lab"
    root.mkdir()
    copy_tree(root)
    return root


def _apps_package(platform, name, version):
    _write_project(platform.parent / "apps", name, version)


def _apps_hello(platform):
    (platform.parent / "apps" / "web" / "app").mkdir(parents=True, exist_ok=True)


def _projects(platform):
    _write_root(platform)
    _apps_package(platform, "app-package", "0.1.6")
    _apps_hello(platform)
    _write_project(platform, "tool-package", "0.1.3")


def _dist_names(dist, version):
    return (
        f"{dist}-{version}-py3-none-any.whl",
        f"{dist}-{version}.tar.gz",
    )


def _listing(dist, versions):
    lines = [name for version in versions for name in _dist_names(dist, version)]
    return "\n".join(lines) + "\n"


def test_stale_files_keeps_the_newest_ten():
    names = ["README.txt", "not-a-dist.whl"]
    for index in range(1, 13):
        names.extend(_dist_names("pkg", f"0.1.{index}"))
    assert stale_files(names) == [
        *_dist_names("pkg", "0.1.2"),
        *_dist_names("pkg", "0.1.1"),
    ]


def test_stale_files_sorts_a_higher_minor_first():
    names = [
        *_dist_names("pkg", "0.1.99"),
        *_dist_names("pkg", "0.2.1"),
    ]
    assert stale_files(names, keep=1) == list(_dist_names("pkg", "0.1.99"))


def test_stale_box_versions_keeps_three_and_every_pin():
    versions = [
        "0.1.20260105000000",
        "0.1.20260104000000",
        "0.1.20260103000000",
        "0.1.20260102000000",
        "0.1.20260101000000",
    ]
    assert stale_box_versions(
        "lab/base",
        versions,
        pinned=["0.1.20260101000000"],
    ) == ["0.1.20260102000000"]


def test_stale_box_versions_leaves_a_mirror_alone():
    assert stale_box_versions("debian/trixie64", ["13.20260519.1", "12.0.0"]) == []


def test_stale_box_versions_keeps_public_and_dev_separately():
    versions = [
        "0.1.20260105000000",
        "0.1.20260104000000",
        "0.1.20260103000000",
        "0.1.20260102000000",
        "0.1.20260105000000.dev",
        "0.1.20260104000000.dev",
        "0.1.20260103000000.dev",
        "0.1.20260102000000.dev",
    ]
    stale = stale_box_versions("lab/base", versions)
    assert stale == ["0.1.20260102000000.dev", "0.1.20260102000000"]


def test_stale_tags_keeps_latest_and_the_newest_stamped():
    tags = ["latest", "dev", *[f"0.1.{index:014d}" for index in range(1, 13)]]
    assert stale_tags(tags) == ["0.1.00000000000002", "0.1.00000000000001"]
    assert "latest" not in stale_tags(tags)
    assert "dev" not in stale_tags(tags)


def test_stale_tags_sorts_a_higher_minor_first():
    assert stale_tags(["0.1.00000000000099", "0.2.00000000000001"], keep=1) == [
        "0.1.00000000000099"
    ]


def _publish_python(tmp_path, versions):
    copy_tree(tmp_path)
    _write_project(tmp_path, "tool-package", "0.1.3")
    version = f"0.1.{STAMP}.dev"
    listing = _listing("tool", versions)

    def handler(args, _input, cwd):
        if args[:2] == ["uv", "build"]:
            text = (Path(cwd) / "pyproject.toml").read_text()
            assert f'version = "{version}"' in text
            out = Path(args[args.index("--out-dir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / f"tool-{version}-py3-none-any.whl").write_bytes(b"wheel")
            (out / f"tool-{version}.tar.gz").write_bytes(b"sdist")
            return Result(0, "", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and args[3].startswith("ls -1 "):
            return Result(0, listing, "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    code = Publisher(Lab(tmp_path, runner=runner, platform="darwin")).python("tool", STAMP)
    return runner, version, code


def _ssh_commands(runner, prefix):
    return [
        call["args"][3]
        for call in runner.calls
        if call["args"][:3] == ["vagrant", "ssh", "-c"] and call["args"][3].startswith(prefix)
    ]


def test_publish_python_stamps_a_staged_copy(tmp_path, capsys):
    versions = [f"0.1.{int(STAMP) - index}" for index in range(11)]
    runner, version, code = _publish_python(tmp_path, versions)
    assert code == 0
    build = next(call for call in runner.calls if call["args"][:2] == ["uv", "build"])
    assert "--package" not in build["args"]
    assert build["cwd"] == tmp_path / "build" / "stage" / "tool"
    source = (tmp_path / "tool-package" / "pyproject.toml").read_text()
    assert 'version = "0.1.3"' in source
    assert ".dev" not in source
    uploads = [
        call["args"][3] for call in runner.calls if call["args"][:2] == ["vagrant", "upload"]
    ]
    assert uploads == [
        f"/srv/lab-packages/tool/tool-{version}-py3-none-any.whl",
        f"/srv/lab-packages/tool/tool-{version}.tar.gz",
    ]
    oldest = f"0.1.{int(STAMP) - 10}"
    remote = "/srv/lab-packages/tool"
    wheel, sdist = _dist_names("tool", oldest)
    assert _ssh_commands(runner, "rm ") == [f"rm -f -- {remote}/{wheel} {remote}/{sdist}"]
    printed = capsys.readouterr().out
    assert "Pruned tool: removed 1 old versions." in printed
    assert f"Published tool {version}." in printed


def test_publish_python_keeps_ten_or_fewer(tmp_path, capsys):
    versions = [f"0.1.{int(STAMP) - index}" for index in range(10)]
    runner, version, code = _publish_python(tmp_path, versions)
    assert code == 0
    assert _ssh_commands(runner, "rm ") == []
    printed = capsys.readouterr().out
    assert "Pruned" not in printed
    assert f"Published tool {version}." in printed


def test_publish_python_rejects_an_unknown_package(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: Result(0, "", ""))
    with pytest.raises(StratvmError, match="Unknown python"):
        Publisher(Lab(tmp_path, runner=runner, platform="darwin")).python("nope", STAMP)


def test_publish_image_asks_for_orbstack(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: Result(1, "", "cannot connect"))
    with pytest.raises(StratvmError, match="Start OrbStack"):
        Publisher(Lab(tmp_path, runner=runner, platform="darwin")).image()


def test_publish_tool_installs_the_newest_published_wheel(tmp_path, capsys):
    copy_tree(tmp_path)
    _write_project(tmp_path, "tool-package", "0.1.3")
    version = f"0.1.{STAMP}.dev"
    wheel = "0.1.20260101000000"
    listing = "\n".join(
        [
            f"tool-{wheel}-py3-none-any.whl",
            f"tool-{wheel}.tar.gz",
            "tool-0.1.20251201000000-py3-none-any.whl",
        ]
    )

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "/srv/lab-packages/" in args[3]:
            return Result(0, listing + "\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Publisher(lab).image("tool", STAMP) == 0
    build = next(call for call in runner.calls if call["args"][:2] == ["docker", "build"])
    assert build["args"][build["args"].index("--platform") + 1] == "linux/amd64"
    host = REGISTRY_HOST
    tag = f"{host}/lab/tool:{version}"
    latest = f"{host}/lab/tool:latest"
    assert build["args"][build["args"].index("-t") + 1] == tag
    assert latest in build["args"]
    assert build["args"][-1] == str(tmp_path / "tool-package")
    assert build["args"][build["args"].index("-f") + 1].endswith("Dockerfile.custom")
    assert f"PACKAGE_VERSION={wheel}" in build["args"]
    assert f"IMAGE_VERSION={version}" in build["args"]
    assert f"PACKAGE_VERSION={version}" not in build["args"]
    assert f"PACKAGE_INDEX_URL={lab.inventory.lab.pypi_url}" in build["args"]
    assert not (tmp_path / "build" / "stage" / "tool").exists()
    pushes = [call["args"][2] for call in runner.calls if call["args"][:2] == ["docker", "push"]]
    assert pushes == [tag, latest]
    printed = capsys.readouterr().out
    assert f"Using tool {wheel}." in printed
    assert f"Published {tag}." in printed
    assert f"Published {latest}." in printed


def test_publish_hello_installs_the_newest_published_wheel(tmp_path, capsys):
    root = _lab_root(tmp_path)
    _apps_package(root, "app-package", "0.1.6")
    _apps_hello(root)
    version = f"0.1.{STAMP}.dev"
    wheel = "0.1.20260101000000"
    listing = "\n".join(
        [
            f"app_package-{wheel}-py3-none-any.whl",
            f"app_package-{wheel}.tar.gz",
            "app_package-0.1.20251201000000-py3-none-any.whl",
            "README.txt",
        ]
    )

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "/srv/lab-packages/" in args[3]:
            return Result(0, listing + "\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(root, runner=runner, platform="darwin")
    assert Publisher(lab).image("app", STAMP) == 0
    build = next(call for call in runner.calls if call["args"][:2] == ["docker", "build"])
    hello = tmp_path / "apps" / "web" / "app"
    assert build["args"][-1] == str(hello.resolve())
    assert f"PACKAGE_VERSION={wheel}" in build["args"]
    assert f"IMAGE_VERSION={version}" in build["args"]
    assert f"PACKAGE_VERSION={version}" not in build["args"]
    assert f"PACKAGE_INDEX_URL={lab.inventory.lab.pypi_url}" in build["args"]
    assert f"Using app-package {wheel}." in capsys.readouterr().out
    host = REGISTRY_HOST
    pushes = [call["args"][2] for call in runner.calls if call["args"][:2] == ["docker", "push"]]
    assert pushes == [
        f"{host}/lab/app:{version}",
        f"{host}/lab/app:latest",
    ]


def test_publish_hello_refuses_when_the_wheel_is_missing(tmp_path):
    root = _lab_root(tmp_path)
    _apps_package(root, "app-package", "0.1.6")
    _apps_hello(root)

    def handler(args, _input, _cwd):
        if args[:2] == ["docker", "info"]:
            return Result(0, "", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        return Result(1, "", "missing")

    runner = FakeRunner(handler)
    lab = Lab(root, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="publish python app-package"):
        Publisher(lab).image("app", STAMP)
    assert not [call for call in runner.calls if call["args"][:2] == ["docker", "build"]]


def test_publish_hello_asks_for_the_stratvm_apps_clone(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: Result(0, "", ""))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="Clone apps next to"):
        Publisher(lab).image("app", STAMP)


def test_publish_python_asks_for_the_stratvm_apps_clone(tmp_path):
    copy_tree(tmp_path)
    runner = FakeRunner(lambda *_args: Result(0, "", ""))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    with pytest.raises(StratvmError, match="Clone apps next to"):
        Publisher(lab).python("app-package", STAMP)


def _image_handler(listing):
    wheel = "tool-0.1.20260101000000-py3-none-any.whl\n"

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "/srv/lab-packages/" in args[3]:
            return Result(0, wheel, "")
        if args[:3] == ["vagrant", "ssh", "-c"] and args[3].startswith("ls -1 "):
            return Result(0, listing, "")
        return Result(0, "", "")

    return handler


def _ssh_text(call):
    if call["args"][:3] == ["vagrant", "ssh", "-c"]:
        return call["args"][3]
    return ""


def test_publish_image_prunes_old_tags_then_restarts(tmp_path, capsys):
    copy_tree(tmp_path)
    _write_project(tmp_path, "tool-package", "0.1.3")
    tags = ["latest", "dev", *[f"0.1.{index:014d}" for index in range(1, 13)]]
    runner = FakeRunner(_image_handler("\n".join(tags) + "\n"))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Publisher(lab).image("tool", STAMP) == 0
    calls = runner.calls
    push = _call_at(calls, lambda call: call["args"][:2] == ["docker", "push"])
    listed = _call_at(
        calls,
        lambda call: _ssh_text(call).startswith("ls -1 ") and "_manifests/tags" in _ssh_text(call),
    )
    removed = _call_at(calls, lambda call: _ssh_text(call).startswith("sudo rm"))
    collected = _call_at(calls, lambda call: "garbage-collect" in _ssh_text(call))
    restarted = _call_at(calls, lambda call: _ssh_text(call).startswith("sudo docker restart"))
    answered = _call_at(calls, lambda call: "wget" in _ssh_text(call))
    assert push < listed < removed < collected < restarted < answered
    command = _ssh_text(calls[removed])
    assert "/tool/_manifests/tags/0.1.00000000000001" in command
    assert "/tool/_manifests/tags/0.1.00000000000002" in command
    assert "/tags/latest" not in command
    assert "/tags/dev" not in command
    assert "lab-images-1" in _ssh_text(calls[collected])
    assert "--delete-untagged" in _ssh_text(calls[collected])
    assert _ssh_text(calls[restarted]) == "sudo docker restart lab-images-1"
    assert "http://127.0.0.1:5000/v2/" in _ssh_text(calls[answered])
    assert "Pruned tool: removed 2 old tags." in capsys.readouterr().out


def test_publish_image_keeps_ten_tags(tmp_path, capsys):
    copy_tree(tmp_path)
    _write_project(tmp_path, "tool-package", "0.1.3")
    tags = ["latest", *[f"0.1.{index:014d}" for index in range(1, 11)]]
    runner = FakeRunner(_image_handler("\n".join(tags) + "\n"))
    lab = Lab(tmp_path, runner=runner, platform="darwin")
    assert Publisher(lab).image("tool", STAMP) == 0
    assert _ssh_commands(runner, "sudo rm") == []
    assert not any("garbage-collect" in _ssh_text(call) for call in runner.calls)
    assert "Pruned" not in capsys.readouterr().out


def test_dependents_follow_the_image_package(tmp_path):
    copy_tree(tmp_path)
    lab = Lab(tmp_path, runner=FakeRunner(lambda *_args: Result(0, "", "")), platform="darwin")
    publisher = Publisher(lab)
    assert [item.name for item in publisher.dependents("app-package")] == ["app"]
    assert [item.name for item in publisher.dependents("tool")] == ["tool"]


def _pipeline_handler(catalogs, *, states, boxes=""):
    booted = set()
    destroyed = set()
    box_handler = _box_handler(catalogs)

    def handler(args, input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:2] == ["uv", "build"]:
            project = tomllib.loads((Path(cwd) / "pyproject.toml").read_text())
            version = project["project"]["version"]
            dist = project["project"]["name"].replace("-", "_")
            out = Path(args[args.index("--out-dir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / f"{dist}-{version}-py3-none-any.whl").write_bytes(b"wheel")
            (out / f"{dist}-{version}.tar.gz").write_bytes(b"sdist")
            return Result(0, "", "")
        if args[:2] in (["docker", "info"], ["docker", "build"], ["docker", "push"]):
            return Result(0, "", "")
        if args[:3] == ["vagrant", "box", "list"]:
            return Result(0, boxes, "")
        if args[:3] == ["vagrant", "box", "update"]:
            return Result(0, "", "")
        if args[:2] == ["vagrant", "up"]:
            booted.add(name)
            destroyed.discard(name)
        if args[:2] == ["vagrant", "destroy"]:
            destroyed.add(name)
            booted.discard(name)
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker ps -a" in args[3]:
            lines = [
                f"lab-{service}-1\tUp"
                for service in ("tailscale", "routes", "boxes", "pypi", "images", "catalog")
            ]
            return Result(0, "\n".join(lines) + "\n", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            if name in destroyed:
                return status("not_created")
            if name in booted:
                return status("running")
            if name in states:
                state = "running" if states[name] == "poweroff" and name in booted else states[name]
                return status(state)
            return status("not_created")
        if args[:3] == ["vagrant", "ssh", "-c"] and "tee " in args[3]:
            path = args[3].split("tee ", 1)[1].split()[0]
            catalogs[path] = input
            catalogs["written"] = input
            return Result(0, "", "")
        if (
            args[:3] == ["vagrant", "ssh", "-c"]
            and args[3].startswith("ls -1 ")
            and "/srv/lab-packages/" in args[3]
        ):
            dist = f"pkg-0.1.{STAMP}.dev"
            return Result(0, f"{dist}-py3-none-any.whl\n{dist}.tar.gz\n", "")
        return box_handler(args, input, cwd)

    return handler


def _call_at(calls, predicate):
    for index, call in enumerate(calls):
        if predicate(call):
            return index
    raise AssertionError("missing call")


def _dirname(call):
    return Path(call["cwd"]).name if call["cwd"] else ""


def _is_up(call, dirname):
    return call["args"][:2] == ["vagrant", "up"] and _dirname(call) == dirname


def _is_build(call, dirname):
    return call["args"][:2] == ["uv", "build"] and _dirname(call) == dirname


def _image_context(call, suffix):
    return call["args"][:2] == ["docker", "build"] and str(call["args"][-1]).endswith(suffix)


def _layer(call, name):
    env = call["env"] or {}
    return _is_up(call, "builder") and env.get("STRATVM_BUILD_LAYER") == name


def test_release_orders_start_publish_box_and_create(tmp_path, monkeypatch):
    root = _lab_root(tmp_path)
    _projects(root)
    vagrant_home = tmp_path / "vagrant-home"
    box_dir = vagrant_home / "boxes" / "lab-VAGRANTSLASH-agent"
    box_dir.mkdir(parents=True)
    (box_dir / "metadata_url").write_text(f"{REGISTRY_URL}/lab/agent/catalog.json")
    monkeypatch.setenv("VAGRANT_HOME", str(vagrant_home))
    states = {"admin": "poweroff", "registry": "poweroff"}
    installed = "lab/agent (libvirt, 2026.1128.1)\n"
    runner = FakeRunner(_pipeline_handler({}, states=states, boxes=installed))
    lab = Lab(
        root,
        runner=runner,
        platform="darwin",
        tailnet=RecordingTailnet(),
        http=lambda _url: 200,
    )
    assert Pipeline(lab, stamp=STAMP).release("uat") == 0
    calls = runner.calls
    admin = _call_at(calls, lambda call: _is_up(call, "admin"))
    registry = _call_at(calls, lambda call: _is_up(call, "registry"))
    package = _call_at(calls, lambda call: _is_build(call, "app-package"))
    cli = _call_at(calls, lambda call: _is_build(call, "tool"))
    tool_image = _call_at(calls, lambda call: _image_context(call, "tool-package"))
    hello = _call_at(calls, lambda call: _image_context(call, "web/app"))
    mirror = _call_at(calls, lambda call: call["args"][:3] == ["vagrant", "box", "repackage"])
    base = _call_at(calls, lambda call: _layer(call, "base"))
    packaged = _call_at(calls, lambda call: _layer(call, "vm"))
    update = _call_at(calls, lambda call: call["args"][:3] == ["vagrant", "box", "update"])
    create = _call_at(calls, lambda call: _is_up(call, "uat"))
    assert admin < registry < package < cli < tool_image < hello
    assert hello < mirror < base < packaged < update < create
    assert calls[update]["args"] == [
        "vagrant",
        "box",
        "update",
        "--box",
        "lab/agent",
        "--provider",
        "libvirt",
    ]
    assert Path(calls[update]["cwd"]) == root / "vm" / "machines" / "uat"
    catalog = f"{REGISTRY_URL}/boxes/lab/agent/catalog.json"
    assert (box_dir / "metadata_url").read_text() == catalog
    version = f"0.1.{STAMP}.dev"
    outputs = [
        call["args"][call["args"].index("--output") + 1]
        for call in calls
        if call["args"][:2] == ["vagrant", "package"]
    ]
    assert str(root / "build" / "boxes" / f"lab-base-{version}.box") in outputs
    assert str(root / "build" / "boxes" / f"lab-agent-{version}.box") in outputs
    tool_args = calls[tool_image]["args"]
    assert calls[tool_image]["args"][-1] == str(root / "tool-package")
    assert f"PACKAGE_VERSION={version}" in tool_args
    assert tool_args[tool_args.index("-f") + 1].endswith("Dockerfile.custom")
    hello_args = calls[hello]["args"]
    assert f"PACKAGE_VERSION={version}" in hello_args
    assert f"PACKAGE_INDEX_URL={FIXTURE.lab.pypi_url}" in (hello_args)


def test_release_skips_base_boxes_that_are_already_published(tmp_path):
    root = _lab_root(tmp_path)
    _projects(root)
    catalogs = {
        "/srv/lab-boxes/debian/trixie64/catalog.json": json.dumps(
            {"name": "debian/trixie64", "versions": [{"version": "13.20260519.1"}]}
        ),
        "/srv/lab-boxes/lab/base/catalog.json": json.dumps(
            {"name": "lab/base", "versions": [{"version": "0.1.20260101000000"}]}
        ),
    }
    states = {
        "admin": "running",
        "registry": "running",
    }
    runner = FakeRunner(_pipeline_handler(catalogs, states=states))
    lab = Lab(
        root,
        runner=runner,
        platform="darwin",
        tailnet=RecordingTailnet(),
        http=lambda _url: 200,
    )
    assert Pipeline(lab, stamp=STAMP).release("uat") == 0
    calls = runner.calls
    assert not any(call["args"][:3] == ["vagrant", "box", "repackage"] for call in calls)
    assert not any(_layer(call, "base") for call in calls)
    package = _call_at(calls, lambda call: _is_build(call, "app-package"))
    hello = _call_at(calls, lambda call: _image_context(call, "web/app"))
    packaged = _call_at(calls, lambda call: _layer(call, "vm"))
    create = _call_at(calls, lambda call: _is_up(call, "uat"))
    assert package < hello < packaged < create
    assert not any(call["args"][:3] == ["vagrant", "box", "update"] for call in calls)


def test_refresh_orders_start_publish_and_redeploy(tmp_path):
    root = _lab_root(tmp_path)
    _projects(root)
    states = {
        "admin": "poweroff",
        "registry": "poweroff",
        "uat": "running",
    }
    runner = FakeRunner(_pipeline_handler({}, states=states))
    lab = Lab(
        root,
        runner=runner,
        platform="darwin",
        tailnet=RecordingTailnet(),
        http=lambda _url: 200,
    )
    assert Pipeline(lab, stamp=STAMP).refresh("uat") == 0
    calls = runner.calls
    admin = _call_at(calls, lambda call: _is_up(call, "admin"))
    registry = _call_at(calls, lambda call: _is_up(call, "registry"))
    wheel = _call_at(calls, lambda call: _is_build(call, "app-package"))
    hello = _call_at(calls, lambda call: _image_context(call, "web/app"))
    redeploy = _call_at(
        calls,
        lambda call: (
            call["args"][:3] == ["vagrant", "ssh", "-c"] and "--redeploy" in call["args"][3]
        ),
    )
    assert admin < registry < wheel < hello < redeploy
    assert not any(_is_build(call, "tool") for call in calls)
    assert not any(_is_up(call, "builder") for call in calls)
    assert calls[redeploy]["args"][3] == (
        "sudo stratvm guest sync-stacks --server lab-uat --redeploy"
    )


def test_release_and_refresh_skip_publish_in_public_mode(tmp_path, monkeypatch):
    root = _lab_root(tmp_path)
    _projects(root)
    _switch_to_public(root)
    vagrant_home = tmp_path / "vagrant-home"
    box_dir = vagrant_home / "boxes" / "lab-VAGRANTSLASH-agent"
    box_dir.mkdir(parents=True)
    (box_dir / "metadata_url").write_text(f"{REGISTRY_URL}/lab/agent/catalog.json")
    monkeypatch.setenv("VAGRANT_HOME", str(vagrant_home))
    catalogs = {
        "/srv/lab-boxes/debian/trixie64/catalog.json": json.dumps(
            {"name": "debian/trixie64", "versions": [{"version": "13.20260519.1"}]}
        ),
        "/srv/lab-boxes/lab/base/catalog.json": json.dumps(
            {"name": "lab/base", "versions": [{"version": "0.1.20260101000000"}]}
        ),
    }
    states = {
        "admin": "running",
        "registry": "running",
        "uat": "running",
    }
    runner = FakeRunner(_pipeline_handler(catalogs, states=states))
    lab = Lab(
        root,
        runner=runner,
        platform="darwin",
        tailnet=RecordingTailnet(),
        http=lambda _url: 200,
    )
    assert Pipeline(lab, stamp=STAMP).release("uat") == 0
    calls = runner.calls
    assert not any(call["args"][:2] == ["uv", "build"] for call in calls)
    assert not any(call["args"][:2] == ["docker", "build"] for call in calls)
    packaged = _call_at(calls, lambda call: _layer(call, "vm"))
    create = _call_at(calls, lambda call: _is_up(call, "uat"))
    assert packaged < create
    runner.calls.clear()
    assert Pipeline(lab, stamp=STAMP).refresh("uat") == 0
    assert not any(call["args"][:2] == ["uv", "build"] for call in runner.calls)
    assert not any(call["args"][:2] == ["docker", "build"] for call in runner.calls)
    redeploy = [
        call
        for call in runner.calls
        if call["args"][:3] == ["vagrant", "ssh", "-c"] and "--redeploy" in call["args"][3]
    ]
    assert redeploy


def test_release_uses_the_public_box_when_the_catalog_is_up(tmp_path, monkeypatch):
    root = _lab_root(tmp_path)
    _projects(root)
    _switch_to_public(root)
    inventory = root / "vm" / "inventory.toml"
    inventory.write_text(
        inventory.read_text().replace(
            'catalog = ""\n',
            'catalog = "https://example.test/boxes"\n',
        )
    )
    vagrant_home = tmp_path / "vagrant-home"
    box_dir = vagrant_home / "boxes" / "lab-VAGRANTSLASH-agent"
    box_dir.mkdir(parents=True)
    (box_dir / "metadata_url").write_text("https://example.invalid/old.json")
    monkeypatch.setenv("VAGRANT_HOME", str(vagrant_home))
    states = {"admin": "running", "registry": "running"}
    installed = "lab/agent (libvirt, 0.1.20260101000000)\n"
    runner = FakeRunner(_pipeline_handler({}, states=states, boxes=installed))
    lab = Lab(
        root,
        runner=runner,
        platform="darwin",
        tailnet=RecordingTailnet(),
        http=lambda _url: 200,
    )
    lab.inventory = load_inventory(inventory)
    assert Pipeline(lab, stamp=STAMP).release("uat") == 0
    calls = runner.calls
    assert not any(_layer(call, "vm") for call in calls)
    assert not any(call["args"][:3] == ["vagrant", "box", "repackage"] for call in calls)
    assert (box_dir / "metadata_url").read_text() == "https://example.test/boxes/lab/agent.json"


def test_refresh_refuses_a_missing_vm(tmp_path):
    copy_tree(tmp_path)
    states = {"admin": "running", "registry": "running"}
    runner = FakeRunner(_pipeline_handler({}, states=states))
    lab = Lab(tmp_path, runner=runner, platform="darwin", http=lambda _url: 200)
    with pytest.raises(StratvmError, match="does not exist"):
        Pipeline(lab, stamp=STAMP).refresh("uat")
    assert not any(call["args"][:2] == ["uv", "build"] for call in runner.calls)


def _registry_lines(*, exited=False, missing=()):
    lines = []
    for service in ("tailscale", "routes", "boxes", "pypi", "images", "catalog"):
        name = f"lab-{service}-1"
        if name in missing:
            continue
        state = "Exited (0) 1 minute ago" if exited else "Up 3 seconds"
        lines.append(f"{name}\t{state}")
    return "\n".join(lines) + "\n"


def test_registry_start_starts_exited_containers_then_waits(tmp_path):
    copy_tree(tmp_path)
    started = []
    polls = {"n": 0}

    def http(_url):
        polls["n"] += 1
        return 200 if polls["n"] > 1 else 0

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker ps -a" in args[3]:
            return Result(0, _registry_lines(exited=True), "")
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker start" in args[3]:
            started.append(args[3])
            return Result(0, "", "")
        return Result(0, "", "")

    slept = []
    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", sleep=slept.append, http=http)
    assert lab.start("registry") == 0
    assert started and "lab-boxes-1" in started[0]
    assert "lab-images-1" in started[0]
    assert slept == [2]
    assert not any(call["args"][:2] == ["vagrant", "up"] for call in runner.calls)


def test_registry_start_fails_when_a_container_is_missing(tmp_path):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker ps -a" in args[3]:
            return Result(0, _registry_lines(missing={"lab-pypi-1"}), "")
        return Result(0, "", "")

    lab = Lab(tmp_path, runner=FakeRunner(handler), platform="darwin", http=lambda _url: 200)
    with pytest.raises(StratvmError, match="Run stratvm-update-and-wait-registry"):
        lab.start("registry")


def test_box_status_prints_this_hosts_vms(tmp_path, capsys):
    copy_tree(tmp_path)
    meta = (
        tmp_path
        / "vm"
        / "machines"
        / "uat"
        / ".vagrant"
        / "machines"
        / "default"
        / "qemu"
        / "box_meta"
    )
    meta.parent.mkdir(parents=True)
    meta.write_text('{"name":"lab/agent","version":"0.1.20261129214510","provider":"libvirt"}\n')

    def handler(args, _input, cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            state = "poweroff" if Path(cwd).name == "dev" else "running"
            return status(state)
        return Result(0, "", "")

    lab = Lab(tmp_path, runner=FakeRunner(handler), platform="darwin")
    record_install(tmp_path / "vm" / "machines" / "uat", host_bundle())
    assert lab.box_status() == 0
    payload = json.loads(capsys.readouterr().out)
    by_name = {row["name"]: row for row in payload["vms"]}
    assert "uat-linux" not in by_name
    assert by_name["uat"]["box"] == "lab/agent"
    assert by_name["uat"]["version"] == "0.1.20261129214510"
    assert by_name["uat"]["state"] == "running"
    assert by_name["dev"]["state"] == "poweroff"
    assert by_name["dev"]["version"] == ""
    assert payload["cli"] == host_bundle().identity()
    assert by_name["uat"]["cli"] == payload["cli"]
    assert by_name["dev"]["cli"] == {"version": "", "digest": ""}


def test_host_artifacts_starts_the_registry_then_asks_admin(tmp_path, capsys):
    copy_tree(tmp_path)

    def handler(args, _input, _cwd):
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running")
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker ps -a" in args[3]:
            return Result(0, _registry_lines(), "")
        if args[:3] == ["vagrant", "ssh", "-c"] and "guest artifacts" in args[3]:
            return Result(0, "VM  KIND\n", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", http=lambda _url: 200)
    assert lab.artifacts("uat") == 0
    ssh = [call["args"][3] for call in runner.calls if call["args"][:3] == ["vagrant", "ssh", "-c"]]
    assert "sudo stratvm guest artifacts --vm uat" in ssh
    assert "VM  KIND" in capsys.readouterr().out


def test_cleanup_without_a_client_secret_does_not_call_the_api(tmp_path):
    copy_tree(tmp_path)
    called = []
    vm = load_inventory(tmp_path / "vm" / "inventory.toml").vm("uat")
    Tailnet(opener=lambda request: called.append(request)).cleanup(tmp_path, vm, TAILNET)
    assert called == []


def test_apply_creates_missing_vms_and_updates_running_ones(tmp_path, monkeypatch):
    copy_tree(tmp_path)
    created = []
    updated = []
    monkeypatch.setattr(Lab, "create", lambda self, name, **_kwargs: created.append(name) or 0)
    monkeypatch.setattr(Lab, "update", lambda self, name, **_kwargs: updated.append(name) or 0)

    def handler(args, _input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            if name == "admin":
                return status("running")
            if name == "uat":
                return status("poweroff")
            return status("not_created")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", http=lambda _url: 200)
    assert lab.apply() == 0
    assert created == ["registry", "dev"]
    assert updated == ["admin"]
    created.clear()
    updated.clear()
    assert lab.apply("macbook") == 0
    assert created == ["registry", "dev"]
    assert updated == ["admin"]


def test_start_stop_and_delete_are_safe_to_rerun(tmp_path, capsys):
    copy_tree(tmp_path)
    states = {"uat": "running"}

    def handler(args, _input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status(states.get(name, "not_created"))
        if args[:2] == ["vagrant", "halt"]:
            states[name] = "poweroff"
            return Result(0, "", "")
        if args[:2] == ["vagrant", "up"]:
            states[name] = "running"
            return Result(0, "", "")
        return Result(0, "", "")

    runner = FakeRunner(handler)
    lab = Lab(tmp_path, runner=runner, platform="darwin", tailnet=RecordingTailnet())
    assert lab.start("uat") == 0
    assert "already running" in capsys.readouterr().out
    assert not any(call["args"][:2] == ["vagrant", "up"] for call in runner.calls)
    runner.calls.clear()
    assert lab.stop("uat") == 0
    assert lab.stop("uat") == 0
    assert "already stopped" in capsys.readouterr().out
    assert sum(1 for call in runner.calls if call["args"][:2] == ["vagrant", "halt"]) == 1
    runner.calls.clear()
    states["uat"] = "not_created"
    assert lab.delete("uat") == 0
    assert "does not exist" in capsys.readouterr().out
    assert not any(call["args"][:2] == ["vagrant", "destroy"] for call in runner.calls)


def test_status_prints_vms_tailscale_and_apps_without_secrets(tmp_path, capsys, monkeypatch):
    copy_tree(tmp_path)
    secret = tmp_path / "secrets" / "vms" / "dev"
    secret.mkdir(parents=True)
    (secret / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret-value\n")
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")

    def handler(args, _input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:2] == ["tailscale", "status"]:
            return Result(0, "100.64.0.2  lab-dev  tagged-devices  linux  -\n", "")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            if name == "dev":
                return status("running")
            if name == "uat":
                return status("poweroff")
            return status("not_created")
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker ps" in args[3]:
            if name != "dev":
                return Result(1, "", "ssh failed")
            return Result(
                0,
                "notes\tlab-notes-1\trunning\ncaddy\tlab-caddy-1\trunning\n",
                "",
            )
        return Result(0, "", "")

    lab = Lab(tmp_path, runner=FakeRunner(handler), platform="darwin")
    assert lab.status() == 0
    out = capsys.readouterr().out
    assert "Lab" in out
    assert "dev" in out and "running" in out and "connected" in out
    assert "uat" in out and "poweroff" in out
    assert "notes" in out and "caddy" in out
    assert "tskey-client-secret-value" not in out
    assert "KOMODO" not in out
    assert lab.view() == 0
    view_out = capsys.readouterr().out
    assert "editor tasks" not in view_out
    assert "Komodo" not in view_out


def test_status_keeps_going_when_tailscale_or_ssh_fails(tmp_path, capsys, monkeypatch):
    copy_tree(tmp_path)
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")

    def handler(args, _input, cwd):
        name = Path(cwd).name if cwd else ""
        if args[:2] == ["tailscale", "status"]:
            return Result(1, "", "Tailscale is stopped")
        if args[:3] == ["vagrant", "status", "--machine-readable"]:
            return status("running" if name == "dev" else "not_created")
        if args[:3] == ["vagrant", "ssh", "-c"]:
            return Result(1, "", "ssh failed")
        return Result(0, "", "")

    lab = Lab(tmp_path, runner=FakeRunner(handler), platform="darwin")
    assert lab.status() == 0
    out = capsys.readouterr().out
    assert "dev" in out
    assert "--" in out
    assert "connected" not in out
