import pytest
from stratvm.cli import _build_parser, main
from stratvm.inventory import load_inventory
from stratvm.profile import init_lab


def test_public_commands_parse_without_host():
    parser = _build_parser()
    created = parser.parse_args(["create", "dev"])
    opened = parser.parse_args(["open", "dev"])
    viewed = parser.parse_args(["view"])
    overview = parser.parse_args(["status"])
    applied = parser.parse_args(["apply", "--group", "local"])
    hosted = parser.parse_args(["host", "create", "dev"])
    checked = parser.parse_args(["doctor"])
    prepared = parser.parse_args(["setup", "tailscale"])
    hosted_doctor = parser.parse_args(["host", "doctor"])
    assert created.command == "create"
    assert created.name == "dev"
    assert opened.name == "dev"
    assert viewed.command == "view"
    assert overview.command == "status"
    assert applied.group == "local"
    assert hosted.command == "host"
    assert hosted.host_command == "create"
    assert checked.command == "doctor"
    assert prepared.command == "setup"
    assert prepared.target == "tailscale"
    assert hosted_doctor.host_command == "doctor"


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
    assert path.is_file()
    inventory = load_inventory(path)
    assert inventory.lab.tailnet == "example"
    assert inventory.lab.core_vm == "hub"
    assert inventory.vm("hub").name == "hub"
    assert str(path) in capsys.readouterr().out
    assert main(["init", "--yes"]) == 1


def test_init_lab_core_flag(tmp_path):
    path = init_lab(tmp_path, platform="darwin", vm="hub", tailnet="example", core=True)
    inventory = load_inventory(path)
    assert inventory.lab.core_vm == "hub"
    assert inventory.lab.tailnet == "example"


def test_doctor_and_setup_run_without_inventory(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("stratvm.cli.doctor", lambda: 0)
    monkeypatch.setattr("stratvm.cli.setup", lambda target="": 0)
    assert main(["doctor"]) == 0
    assert main(["setup"]) == 0
    assert main(["setup", "tailscale"]) == 0
    assert main(["host", "doctor"]) == 0
    assert main(["host", "setup"]) == 0
    err = capsys.readouterr().err
    assert "inventory.toml" not in err
