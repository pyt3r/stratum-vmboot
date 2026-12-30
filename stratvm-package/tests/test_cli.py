import io

import pytest
from helpers import STAMP, write_projects
from stratvm.cli import main
from stratvm.inventory import load_inventory


class RecordingLab:
    def __init__(self, root):
        self.root = root
        self.inventory = load_inventory(root / "vm" / "inventory.toml")
        self.runner = object()
        self.calls = []

    def __getattr__(self, name):
        def method(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return 0

        return method


class Recording:
    def __init__(self, calls, prefix):
        self.calls = calls
        self.prefix = prefix

    def __getattr__(self, name):
        def method(*args, **kwargs):
            self.calls.append((f"{self.prefix}.{name}", args, kwargs))
            return 0

        return method


def record(calls, name, result=0):
    def method(*args, **kwargs):
        calls.append((name, args, kwargs))
        return result

    return method


@pytest.fixture
def commands(lab_root, monkeypatch):
    lab = RecordingLab(lab_root)
    calls = lab.calls
    monkeypatch.chdir(lab_root)
    monkeypatch.setattr("stratvm.cli.Lab", lambda _root: lab)
    monkeypatch.setattr("stratvm.cli.doctor", record(calls, "doctor"))
    monkeypatch.setattr("stratvm.cli.setup", record(calls, "setup"))
    monkeypatch.setattr("stratvm.cli.validate_lab", record(calls, "validate"))
    monkeypatch.setattr("stratvm.cli.render_lab", record(calls, "render"))
    monkeypatch.setattr("stratvm.cli.provision_client", record(calls, "tailscale-client"))
    monkeypatch.setattr("stratvm.cli.install_tools", record(calls, "install-tools"))
    monkeypatch.setattr("stratvm.cli.session_start", record(calls, "session-start"))
    monkeypatch.setattr("stratvm.cli.write_tasks", record(calls, "tasks"))
    monkeypatch.setattr("stratvm.cli.stage_package", lambda *_args: (None, STAMP))
    monkeypatch.setattr("stratvm.cli.Pipeline", lambda _lab: Recording(calls, "pipeline"))
    monkeypatch.setattr("stratvm.cli.Backup", lambda _lab: Recording(calls, "backup"))
    monkeypatch.setattr("stratvm.cli.Publisher", lambda _lab: Recording(calls, "publish"))
    monkeypatch.setattr("stratvm.cli.Boxes", lambda _lab: Recording(calls, "box"))
    monkeypatch.setattr("stratvm.cli.update_guest", record(calls, "guest.update"))
    monkeypatch.setattr("stratvm.cli.pull_images", record(calls, "guest.pull-images"))
    monkeypatch.setattr("stratvm.cli.update_containers", record(calls, "guest.update-containers"))
    monkeypatch.setattr("stratvm.cli.guest_artifacts", record(calls, "guest.artifacts"))
    monkeypatch.setattr("stratvm.cli.relay", record(calls, "guest.relay"))
    monkeypatch.setattr("stratvm.cli.sync_guest_stacks", record(calls, "guest.sync-stacks"))
    monkeypatch.setattr("stratvm.cli.serve_http", record(calls, "internal.http"))
    monkeypatch.setattr("stratvm.cli.serve_stdio", record(calls, "internal.bridge"))
    monkeypatch.setattr("stratvm.cli.GuestPaths", lambda: "paths")
    monkeypatch.setattr("stratvm.cli.Runner", lambda: "runner")
    return lab


@pytest.mark.parametrize(
    ("argv", "call"),
    [
        (["doctor"], ("doctor", (), {})),
        (["setup"], ("setup", (), {"target": ""})),
        (["setup", "tailscale"], ("setup", (), {"target": "tailscale"})),
        (["host", "doctor"], ("doctor", (), {})),
        (["host", "setup"], ("setup", (), {"target": ""})),
        (["validate"], ("validate", (), {})),
        (["apply"], ("apply", (None,), {})),
        (["apply", "--group", "local"], ("apply", ("local",), {})),
        (["create", "dev"], ("create", ("dev",), {"onboarding_key": ""})),
        (["host", "create", "dev"], ("create", ("dev",), {"onboarding_key": ""})),
        (["delete", "dev"], ("delete", ("dev",), {})),
        (["start", "dev"], ("start", ("dev",), {})),
        (["stop", "dev"], ("stop", ("dev",), {})),
        (["update", "dev"], ("update", ("dev",), {"onboarding_key": ""})),
        (["restart", "dev"], ("restart", ("dev",), {})),
        (["pull-images", "dev"], ("pull_images", ("dev",), {})),
        (["update-containers", "dev"], ("update_containers", ("dev",), {})),
        (["open", "dev"], ("open", ("dev",), {})),
        (["status"], ("status", (), {})),
        (["view"], ("view", (), {})),
        (["render"], ("render", (), {})),
        (["host", "relay-key"], ("relay_key", (), {})),
        (["host", "gate"], ("gate", (), {})),
        (["host", "box-status"], ("box_status", (), {})),
        (["host", "artifacts"], ("artifacts", ("",), {})),
        (["host", "artifacts", "uat"], ("artifacts", ("uat",), {})),
        (["host", "open-browser", "dev"], ("open_browser", ("dev",), {})),
        (["host", "install-tools"], ("install-tools", (), {})),
        (["host", "release", "uat"], ("pipeline.release", ("uat",), {})),
        (["host", "refresh", "uat"], ("pipeline.refresh", ("uat",), {})),
        (["host", "sync-stacks"], ("sync_stacks", (), {"server": "", "redeploy": False})),
        (
            ["host", "sync-stacks", "--server", "lab-uat", "--redeploy"],
            ("sync_stacks", (), {"server": "lab-uat", "redeploy": True}),
        ),
        (["host", "hook", "session-start"], ("session-start", (), {})),
        (["host", "tasks", "write"], ("tasks", (), {"check": False})),
        (["host", "tasks", "write", "--check"], ("tasks", (), {"check": True})),
        (["host", "publish", "python"], ("publish.python", ("",), {})),
        (["host", "publish", "image", "app"], ("publish.image", ("app",), {})),
        (["host", "registry", "backup"], ("backup.run", (), {})),
        (["host", "box", "mirror-base"], ("box.mirror_base", (), {})),
        (["host", "box", "package", "base"], ("box.package", ("base",), {})),
        (
            ["host", "box", "build", "agent", "--version", "1", "--output", "out.box"],
            ("box.build", ("agent", "1", "out.box"), {"parent_file": ""}),
        ),
        (
            ["guest", "update", "--vm", "dev"],
            ("guest.update", ("paths", "runner"), {"expect_vm": "dev"}),
        ),
        (["guest", "pull-images"], ("guest.pull-images", ("paths", "runner"), {})),
        (
            ["guest", "update-containers"],
            ("guest.update-containers", ("paths", "runner"), {}),
        ),
        (
            ["guest", "artifacts", "--vm", "dev", "--json"],
            ("guest.artifacts", ("paths", "runner"), {"vm": "dev", "as_json": True}),
        ),
        (["guest", "relay", "macbook", "start", "dev"], ("guest.relay", ("paths", "runner"), {})),
        (
            ["guest", "sync-stacks", "--server", "lab-uat", "--redeploy"],
            ("guest.sync-stacks", ("paths", "runner"), {"server": "lab-uat", "redeploy": True}),
        ),
        (["internal", "bridge"], ("internal.bridge", (), {})),
    ],
    ids=[
        "doctor",
        "setup",
        "setup-tailscale",
        "host-doctor",
        "host-setup",
        "validate",
        "apply",
        "apply-group",
        "create",
        "host-create",
        "delete",
        "start",
        "stop",
        "update",
        "restart",
        "pull-images",
        "update-containers",
        "open",
        "status",
        "view",
        "render",
        "relay-key",
        "gate",
        "box-status",
        "artifacts",
        "artifacts-named",
        "open-browser",
        "install-tools",
        "release",
        "refresh",
        "sync-stacks",
        "sync-stacks-server",
        "hook",
        "tasks",
        "tasks-check",
        "publish-python",
        "publish-image",
        "registry-backup",
        "box-mirror",
        "box-package",
        "box-build",
        "guest-update",
        "guest-pull-images",
        "guest-update-containers",
        "guest-artifacts",
        "guest-relay",
        "guest-sync-stacks",
        "internal-bridge",
    ],
)
def test_command_triggers_the_matching_action(commands, argv, call):
    assert main(argv) == 0

    name, args, kwargs = commands.calls[-1]
    assert name == call[0]
    if name in {"render", "validate", "tasks"}:
        assert args[0] == commands.root
        assert kwargs == call[2]
    elif name == "install-tools":
        assert args[0] is commands.runner
    elif name == "session-start":
        assert args[0] is commands
    elif name == "guest.relay":
        assert args[2] == ["macbook", "start", "dev"]
    elif name.startswith("guest."):
        assert args[:2] == ("paths", "runner")
        assert kwargs == call[2]
    else:
        assert (name, args, kwargs) == call


def test_create_group_passes_the_group_name(commands):
    assert main(["create", "--group", "macbook"]) == 0
    assert commands.calls == [("create_group", ("macbook",), {"onboarding_key": ""})]


def test_start_group_does_not_take_an_onboarding_key(commands):
    assert main(["start", "--group", "macbook"]) == 0
    assert commands.calls == [("start_group", ("macbook",), {})]


def test_create_reads_the_onboarding_key_from_stdin(commands, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("  onboarding-key  \n"))

    assert main(["create", "dev", "--key-stdin"]) == 0

    assert commands.calls == [("create", ("dev",), {"onboarding_key": "onboarding-key"})]


def test_update_group_reads_the_onboarding_key_from_stdin(commands, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("group-key"))

    assert main(["update", "--group", "macbook", "--key-stdin"]) == 0

    assert commands.calls == [("update_group", ("macbook",), {"onboarding_key": "group-key"})]


def test_internal_http_reads_the_request_from_stdin(commands, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO('{"ok": true}'))

    assert main(["internal", "http"]) == 0

    assert commands.calls == [("internal.http", ('{"ok": true}',), {})]


def test_stage_prints_the_stamped_version(commands, lab_root, capsys):
    write_projects(lab_root)

    assert main(["stage", "app-package", "--stamp", STAMP]) == 0

    assert capsys.readouterr().out.strip() == STAMP


def test_tailscale_client_forwards_its_flags(commands):
    argv = [
        "tailscale-client",
        "dev",
        "--tag",
        "tag:dev",
        "--like",
        "tag:uat",
        "--force",
        "--dry-run",
    ]

    assert main(argv) == 0

    name, args, kwargs = commands.calls[-1]
    assert name == "tailscale-client"
    assert args == ("dev",)
    assert kwargs["tag"] == "tag:dev"
    assert kwargs["like"] == "tag:uat"
    assert kwargs["force"] is True
    assert kwargs["dry_run"] is True
    assert kwargs["root"] == commands.root


@pytest.mark.parametrize(
    "argv",
    [
        ["create"],
        ["host", "hook", "nope"],
        ["host", "tasks", "erase"],
        ["host", "box", "package", "iso"],
    ],
    ids=["missing-vm", "unknown-hook", "unknown-tasks", "unknown-box-layer"],
)
def test_rejected_input_exits_1(commands, argv, capsys):
    assert main(argv) == 1
    assert capsys.readouterr().err


def test_lifecycle_without_a_name_or_group_asks_for_one(commands, capsys):
    assert main(["start"]) == 1
    assert "Name a VM, or pass --group." in capsys.readouterr().err


def test_oserror_from_an_action_exits_1(commands, monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(commands, "status", boom)

    assert main(["status"]) == 1
    assert "disk full" in capsys.readouterr().err


def test_unknown_host_command_is_rejected_by_the_parser():
    with pytest.raises(SystemExit):
        main(["host", "republish"])


def test_short_help_lists_public_commands_and_hides_lab_verbs(capsys):
    with pytest.raises(SystemExit) as exited:
        main(["--help"])

    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert out.index("doctor") < out.index("setup") < out.index("init") < out.index("host")
    assert "apply" in out
    assert "create" in out
    assert "status" in out
    assert "gate" not in out
    assert "{doctor," in out
    assert "internal" not in out.split("positional arguments:", 1)[0]

    with pytest.raises(SystemExit):
        main(["host", "--help"])
    host_help = capsys.readouterr().out
    assert host_help.index("doctor") < host_help.index("setup") < host_help.index("init")
    assert host_help.index("init") < host_help.index("create")
    assert "gate" not in host_help
    assert "hook" not in host_help
    assert "==SUPPRESS==" not in host_help


def test_init_flags_write_the_starter(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert main(["init", "--yes", "--tailnet", "example", "--vm", "hub", "--core"]) == 0

    path = tmp_path / "vm" / "inventory.toml"
    inventory = load_inventory(path)
    assert inventory.lab.tailnet == "example"
    assert inventory.lab.core_vm == "hub"
    assert inventory.vm("hub").name == "hub"
    assert str(path) in capsys.readouterr().out
    assert main(["init", "--yes"]) == 1


def test_init_accepts_the_default_core_answer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["example", "hub", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert main(["init"]) == 0

    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    assert inventory.lab.core_vm == ""


def test_init_prompts_when_stdin_is_a_tty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["example", "hub", "yes"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))

    assert main(["init"]) == 0

    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    assert inventory.lab.tailnet == "example"
    assert inventory.lab.core_vm == "hub"


def test_doctor_and_setup_run_without_inventory(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("stratvm.cli.doctor", lambda: 0)
    monkeypatch.setattr("stratvm.cli.setup", lambda target="": 0)

    assert main(["doctor"]) == 0
    assert main(["setup"]) == 0
    assert main(["setup", "tailscale"]) == 0
    assert main(["host", "doctor"]) == 0
    assert main(["host", "setup"]) == 0
    assert "inventory.toml" not in capsys.readouterr().err


def test_unknown_setup_target_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert main(["setup", "windows"]) == 1
    assert "setup tailscale" in capsys.readouterr().err
