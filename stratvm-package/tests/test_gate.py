from pathlib import Path

import pytest
from helpers import INVENTORY, FakeVagrant, edit_inventory, fail, ok
from stratvm.errors import StratvmError
from stratvm.host.ops import accepted_gate
from stratvm.host.remote import remote_args

ALLOWED = [
    ("update-uat", "update uat", "macbook", ["update", "uat"]),
    ("delete-dev", "delete dev", "macbook", ["delete", "dev"]),
    ("restart-uat", "restart uat", "macbook", ["restart", "uat"]),
    ("release-uat", "release uat", "macbook", ["release", "uat"]),
    ("refresh-uat", "refresh uat", "macbook", ["refresh", "uat"]),
    ("create-key", "create uat --key-stdin", "macbook", ["create", "uat", "--key-stdin"]),
    (
        "desktop-create-key",
        "create uat-linux --key-stdin",
        "desktop",
        ["create", "uat-linux", "--key-stdin"],
    ),
    ("box-status-macbook", "box-status", "macbook", ["box-status"]),
    ("box-status-desktop", "box-status", "desktop", ["box-status"]),
    ("registry-backup", "registry backup", "macbook", ["registry", "backup"]),
]

REFUSED = [
    ("update-admin", "update admin", "macbook"),
    ("delete-admin", "delete admin", "macbook"),
    ("start-admin", "start admin", "macbook"),
    ("restart-admin", "restart admin", "macbook"),
    ("pull-images", "pull-images dev", "macbook"),
    ("update-containers", "update-containers dev", "macbook"),
    ("update-images", "update-images dev", "macbook"),
    ("release-admin", "release admin", "macbook"),
    ("refresh-admin", "refresh admin", "macbook"),
    ("release-desktop-vm", "release uat-linux", "macbook"),
    ("refresh-dev", "refresh dev", "macbook"),
    ("start-group", "start --group macbook", "macbook"),
    ("restart-bare", "restart", "macbook"),
    ("restart-unknown-group", "restart --group nope", "macbook"),
    ("gate-prefix", "gate restart uat", "macbook"),
    ("open", "open uat", "macbook"),
    ("start-with-key", "start dev --key-stdin", "macbook"),
    ("create-remote-from-macbook", "create uat-linux", "macbook"),
    ("start-local-from-desktop", "start dev", "desktop"),
    ("box-status-with-vm", "box-status uat", "macbook"),
    ("box-status-with-key", "box-status --key-stdin", "macbook"),
    ("backup-from-desktop", "registry backup", "desktop"),
    ("backup-with-key", "registry backup --key-stdin", "macbook"),
]


def relay_runner():
    runner = FakeVagrant()

    def keygen(args, _input, _cwd):
        dest = Path(args[args.index("-f") + 1])
        dest.write_text("private\n")
        dest.with_name(dest.name + ".pub").write_text("ssh-ed25519 AAAArelay komodo-relay\n")
        return ok()

    def keyscan(args, _input, _cwd):
        host = args[-1]
        return ok(f"{host} ssh-ed25519 AAAAhost\n")

    runner.on("ssh-keygen", keygen)
    runner.on("ssh-keyscan", keyscan)
    runner.on("bash -s", "Installed the relay key in $dest.\n")
    return runner


@pytest.mark.parametrize(
    ("command", "host", "parts"),
    [(command, host, parts) for _id, command, host, parts in ALLOWED],
    ids=[row[0] for row in ALLOWED],
)
def test_gate_allows_inventory_targets(command, host, parts):
    assert accepted_gate(command, INVENTORY, host) == parts


@pytest.mark.parametrize(
    ("command", "host"),
    [(command, host) for _id, command, host in REFUSED],
    ids=[row[0] for row in REFUSED],
)
def test_gate_refuses_commands_outside_the_allow_list(command, host):
    with pytest.raises(StratvmError, match="Refused relay command"):
        accepted_gate(command, INVENTORY, host)


@pytest.mark.parametrize(
    "command",
    ["start unknown-vm", "restart --group"],
    ids=["unknown-vm", "restart-group-flag"],
)
def test_gate_refuses_an_unknown_vm(command):
    with pytest.raises(StratvmError, match="Unknown VM"):
        accepted_gate(command, INVENTORY, "macbook")


def test_gate_refuses_an_unparseable_command():
    with pytest.raises(StratvmError, match="Could not parse the relay command"):
        accepted_gate('start "uat', INVENTORY, "macbook")


def test_gate_invokes_the_host_command(make_lab):
    seen = []
    lab = make_lab()

    assert lab.gate("start dev", invoke=lambda argv: seen.append(argv) or 0) == 0

    assert seen == [["host", "start", "dev"]]


def test_gate_reads_the_ssh_original_command(make_lab, monkeypatch):
    seen = []
    lab = make_lab()
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "stop uat")

    assert lab.gate(invoke=lambda argv: seen.append(argv) or 0) == 0

    assert seen == [["host", "stop", "uat"]]


def test_gate_refuses_a_machine_that_is_not_an_inventory_host(make_lab):
    lab = make_lab(platform="win32")

    with pytest.raises(StratvmError, match="not an inventory host"):
        lab.gate("start dev", invoke=lambda _argv: 0)


def test_relay_key_installs_a_forced_command(lab_root, make_lab):
    auth = lab_root / "authorized_keys"
    lab = make_lab(runner=relay_runner())

    assert lab.relay_key(authorized_keys=auth) == 0

    text = auth.read_text()
    gate = 'PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin .venv/bin/stratvm host gate"'
    assert gate in text
    assert text.strip().endswith("ssh-ed25519 AAAArelay komodo-relay")
    known = lab_root / "secrets" / "vms" / "admin" / "komodo-relay" / "known_hosts"
    known_text = known.read_text()
    assert "lab-mac" in known_text
    assert "desktop" in known_text
    remote = [call for call in lab.runner.calls if call["args"][0] == "ssh"]
    assert len(remote) == 1
    assert "desktop" in remote[0]["args"]
    assert remote[0]["args"][-2:] == ["bash", "-s"]
    assert "cd /home/lab/Projects/lab &&" in (remote[0]["input"] or "")


def test_relay_key_reuses_an_existing_private_key(lab_root, make_lab):
    auth = lab_root / "authorized_keys"
    lab = make_lab(runner=relay_runner())
    lab.relay_key(authorized_keys=auth)
    lab.runner.calls.clear()

    assert lab.relay_key(authorized_keys=auth) == 0

    assert not lab.runner.find("ssh-keygen")
    assert auth.read_text().count("AAAArelay") == 1


def test_relay_key_replaces_an_older_line_with_the_same_blob(lab_root, make_lab):
    auth = lab_root / "authorized_keys"
    auth.write_text("ssh-ed25519 AAAArelay old-comment\n")
    lab = make_lab(runner=relay_runner())

    assert lab.relay_key(authorized_keys=auth) == 0

    text = auth.read_text()
    assert "old-comment" not in text
    assert text.count("AAAArelay") == 1


def test_relay_key_refuses_when_the_admin_host_has_no_ssh(lab_root, make_lab):
    edit_inventory(lab_root, 'ssh = "lab@lab-mac"\n', 'ssh = ""\n')
    lab = make_lab(runner=relay_runner())

    with pytest.raises(StratvmError, match="hosts.macbook.ssh"):
        lab.relay_key(authorized_keys=lab_root / "authorized_keys")


def test_relay_key_fails_when_keygen_cannot_write_the_key(lab_root, make_lab):
    runner = relay_runner()
    runner.on("ssh-keygen", fail("keygen failed"))
    lab = make_lab(runner=runner)

    with pytest.raises(StratvmError, match="keygen failed"):
        lab.relay_key(authorized_keys=lab_root / "authorized_keys")


def test_relay_key_fails_when_the_local_host_key_cannot_be_scanned(lab_root, make_lab):
    runner = relay_runner()

    def keyscan(args, _input, _cwd):
        if args[-1] == "lab-mac":
            return fail("no route")
        return ok(f"{args[-1]} ssh-ed25519 AAAAhost\n")

    runner.on("ssh-keyscan", keyscan)
    lab = make_lab(runner=runner)

    with pytest.raises(StratvmError, match="no route"):
        lab.relay_key(authorized_keys=lab_root / "authorized_keys")


def test_relay_key_skips_a_remote_host_whose_key_cannot_be_scanned(lab_root, make_lab, capsys):
    runner = relay_runner()

    def keyscan(args, _input, _cwd):
        if args[-1] == "desktop":
            return fail("offline")
        return ok(f"{args[-1]} ssh-ed25519 AAAAhost\n")

    runner.on("ssh-keyscan", keyscan)
    lab = make_lab(runner=runner)

    assert lab.relay_key(authorized_keys=lab_root / "authorized_keys") == 0

    assert "Skipping desktop" in capsys.readouterr().out
    assert not [call for call in lab.runner.calls if call["args"][0] == "ssh"]


def test_relay_key_reports_when_the_remote_install_fails(lab_root, make_lab, capsys):
    runner = relay_runner()
    runner.on("bash -s", fail("permission denied"))
    lab = make_lab(runner=runner)

    assert lab.relay_key(authorized_keys=lab_root / "authorized_keys") == 0

    assert "relay key was not installed" in capsys.readouterr().out


def test_remote_command_quotes_the_repo():
    args = remote_args("desktop", "/home/lab/Projects/lab", ["create", "uat-linux"])

    assert args[0] == "ssh"
    assert args[1] == "desktop"
    assert "cd /home/lab/Projects/lab &&" in args[2]
    assert ".venv/bin/stratvm host create uat-linux" in args[2]
