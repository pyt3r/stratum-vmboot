import pytest
from helpers import FakeRunner, fail, ok
from stratvm.errors import StratvmError
from stratvm.host.doctor import doctor, setup
from stratvm.profile import init_lab


def ready_macos(name):
    if name in {"vagrant", "qemu-system-x86_64", "tailscale", "brew"}:
        return f"/usr/bin/{name}"
    return ""


def ready_linux(name):
    if name in {"vagrant", "qemu-system-x86_64", "virsh", "tailscale", "apt-get"}:
        return f"/usr/bin/{name}"
    return ""


def versions(args, _input, _cwd):
    if args[-1] == "--version":
        return ok("Vagrant 2.4.9\n")
    if args[-1] == "status":
        return ok("logged in\n")
    if args[:2] in (["pgrep", "-xq"], ["systemctl", "is-active"]):
        return ok()
    return ok()


def linux_tools(name):
    if name in {"vagrant", "apt-get"}:
        return f"/usr/bin/{name}"
    return ""


def test_doctor_ok_on_macos_without_inventory(tmp_path, capsys):
    code = doctor(
        FakeRunner(versions),
        ready_macos,
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "StratVM environment check" in out
    assert "[OK] Python 3.12.4" in out
    assert "[OK] Vagrant 2.4.9" in out
    assert "[OK] QEMU" in out
    assert "[OK] vagrant-qemu 0.8.0" in out
    assert "[OK] Tailscale is signed in" in out
    assert "stratvm init" in out


def test_doctor_reports_missing_tools_with_setup_hint(tmp_path, capsys):
    code = doctor(
        FakeRunner(lambda *_args: fail("missing")),
        lambda _name: "",
        platform="darwin",
        plugins={},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=False,
    )
    out = capsys.readouterr().out

    assert code == 1
    assert "Vagrant is not installed" in out
    assert "QEMU is not installed" in out
    assert "vagrant-qemu is not installed" in out
    assert "Tailscale is not installed" in out
    assert "Run: stratvm setup" in out
    assert "Run: stratvm setup tailscale" in out


def test_doctor_linux_names_libvirt_and_setup(tmp_path, capsys):
    code = doctor(
        FakeRunner(versions),
        lambda name: "/usr/bin/vagrant" if name == "vagrant" else "",
        platform="linux",
        plugins={},
        groups=set(),
        cwd=tmp_path,
        python_info=(3, 12, 4),
    )
    out = capsys.readouterr().out

    assert code == 1
    assert "virsh is not installed" in out
    assert "vagrant-libvirt is not installed" in out
    assert "libvirt group" in out
    assert "Run: stratvm setup" in out


def test_doctor_linux_ok_when_tools_and_group_are_present(tmp_path, capsys):
    code = doctor(
        FakeRunner(versions),
        ready_linux,
        platform="linux",
        plugins={"vagrant-libvirt": "0.12.2"},
        groups={"libvirt"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "[OK] virsh" in out
    assert "[OK] vagrant-libvirt 0.12.2" in out
    assert "[OK] libvirt group" in out


def test_doctor_warns_when_a_guest_secret_is_missing(tmp_path, capsys):
    init_lab(tmp_path, platform="darwin", vm="dev", tailnet="example")

    code = doctor(
        FakeRunner(versions),
        ready_macos,
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "Lab inventory" in out
    assert "Missing secrets/vms/dev/tailscale.env" in out
    assert "tskey-" not in out


def test_doctor_fails_when_python_is_older_than_3_12(tmp_path, capsys):
    code = doctor(
        FakeRunner(versions),
        ready_macos,
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 11, 9),
        app_present=True,
    )
    out = capsys.readouterr().out

    assert code == 1
    assert "Python 3.11.9 is older than 3.12" in out
    assert "Install Python 3.12 or newer." in out


@pytest.mark.parametrize(
    ("platform", "plugins", "groups", "finder", "message"),
    [
        ("darwin", {"vagrant-qemu": "0.7.0"}, None, ready_macos, "vagrant-qemu 0.7.0 is not 0.8.0"),
        (
            "linux",
            {"vagrant-libvirt": "0.11.0"},
            {"libvirt"},
            ready_linux,
            "vagrant-libvirt 0.11.0 is not 0.12.2",
        ),
    ],
    ids=["macos-qemu-plugin", "linux-libvirt-plugin"],
)
def test_doctor_fails_when_the_plugin_version_is_wrong(
    tmp_path, capsys, platform, plugins, groups, finder, message
):
    code = doctor(
        FakeRunner(versions),
        finder,
        platform=platform,
        plugins=plugins,
        groups=groups,
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )

    assert code == 1
    assert message in capsys.readouterr().out


def test_doctor_reports_tailscale_installed_but_not_signed_in(tmp_path, capsys):
    def handler(args, _input, _cwd):
        if args[-1] == "status":
            return fail("logged out")
        return versions(args, _input, _cwd)

    code = doctor(
        FakeRunner(handler),
        ready_macos,
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "Tailscale is installed but not signed in" in out
    assert "Run: stratvm setup tailscale" in out


def test_doctor_reads_plugin_versions_when_none_are_passed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("stratvm.host.doctor.plugin_versions", lambda: {"vagrant-qemu": "0.8.0"})

    code = doctor(
        FakeRunner(versions),
        ready_macos,
        platform="darwin",
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )

    assert code == 0
    assert "[OK] vagrant-qemu 0.8.0" in capsys.readouterr().out


def test_doctor_fails_when_the_inventory_cannot_be_read(tmp_path, capsys):
    (tmp_path / "vm").mkdir()
    (tmp_path / "vm" / "inventory.toml").write_text("schema_version = 0\n")

    code = doctor(
        FakeRunner(versions),
        ready_macos,
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )
    out = capsys.readouterr().out

    assert code == 1
    assert "Could not read the inventory" in out
    assert "stratvm validate" in out


def test_doctor_fails_on_an_unsupported_platform(tmp_path, capsys):
    code = doctor(
        FakeRunner(versions),
        ready_macos,
        platform="win32",
        plugins={},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )

    assert code == 1
    assert "Unsupported platform win32" in capsys.readouterr().out


def test_macos_setup_installs_qemu_and_the_plugin():
    runner = FakeRunner(versions)

    def finder(name):
        if name in {"brew", "vagrant"}:
            return f"/usr/bin/{name}"
        return ""

    assert setup(runner, finder, platform="darwin", plugins=set(), app_present=True) == 0

    commands = [call["args"] for call in runner.calls]
    assert ["/usr/bin/brew", "install", "qemu"] in commands
    assert ["vagrant", "plugin", "install", "vagrant-qemu", "--plugin-version", "0.8.0"] in commands


def test_macos_setup_tailscale_installs_and_asks_for_sign_in(capsys):
    runner = FakeRunner()

    def finder(name):
        return "/usr/bin/brew" if name == "brew" else ""

    assert setup(runner, finder, platform="darwin", target="tailscale", app_present=False) == 0

    assert runner.calls[0]["args"] == ["/usr/bin/brew", "install", "--cask", "tailscale"]
    assert "Sign in to finish." in capsys.readouterr().out


def test_linux_setup_prints_and_skips_without_a_tty(capsys):
    runner = FakeRunner()

    assert setup(runner, linux_tools, platform="linux", plugins=set(), groups=set(), tty=False) == 0

    out = capsys.readouterr().out
    assert runner.calls == []
    assert "sudo apt-get install -y qemu-system-x86 libvirt-daemon-system libvirt-clients" in out
    assert "sudo usermod -aG libvirt" in out
    assert "vagrant plugin install vagrant-libvirt --plugin-version 0.12.2" in out
    assert "stdin is not a TTY" in out
    assert "https://tailscale.com/install.sh" in out


def test_linux_setup_skips_when_confirmation_is_declined(capsys):
    runner = FakeRunner()

    code = setup(
        runner,
        linux_tools,
        platform="linux",
        plugins=set(),
        groups=set(),
        tty=True,
        confirm=lambda: False,
    )

    assert code == 0
    assert runner.calls == []
    assert "apt-get install" in capsys.readouterr().out


def test_linux_setup_runs_after_confirmation():
    runner = FakeRunner()

    code = setup(
        runner,
        linux_tools,
        platform="linux",
        plugins=set(),
        groups=set(),
        tty=True,
        confirm=lambda: True,
    )
    commands = [call["args"] for call in runner.calls]

    assert code == 0
    assert [
        "sudo",
        "apt-get",
        "install",
        "-y",
        "qemu-system-x86",
        "libvirt-daemon-system",
        "libvirt-clients",
    ] in commands
    assert any(call[:3] == ["sudo", "usermod", "-aG"] for call in commands)
    assert [
        "vagrant",
        "plugin",
        "install",
        "vagrant-libvirt",
        "--plugin-version",
        "0.12.2",
    ] in commands


def test_linux_setup_asks_on_a_tty_when_no_confirm_is_given(monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")

    assert setup(runner, linux_tools, platform="linux", plugins=set(), groups=set()) == 0

    assert runner.calls


def test_linux_setup_prints_a_command_failure(capsys):
    runner = FakeRunner(lambda *_args: fail("apt failed"))

    setup(
        runner,
        linux_tools,
        platform="linux",
        plugins=set(),
        groups=set(),
        tty=True,
        confirm=lambda: True,
    )

    assert "apt failed" in capsys.readouterr().out


def test_linux_setup_without_apt_prints_the_documented_path(capsys):
    runner = FakeRunner()

    code = setup(
        runner,
        lambda name: "/usr/bin/vagrant" if name == "vagrant" else "",
        platform="linux",
        plugins=set(),
        groups={"libvirt"},
        tty=False,
    )

    assert code == 0
    assert "Debian or Ubuntu" in capsys.readouterr().out
    assert runner.calls == []


def test_linux_setup_notes_when_vagrant_is_missing(capsys):
    runner = FakeRunner()

    setup(
        runner,
        lambda name: "/usr/bin/apt-get" if name == "apt-get" else "",
        platform="linux",
        plugins=set(),
        groups={"libvirt"},
        tty=False,
    )
    out = capsys.readouterr().out

    assert "Install the vagrant package" in out
    assert "vagrant plugin install vagrant-libvirt" in out


def test_linux_setup_reports_when_host_tools_are_already_in_place(capsys):
    runner = FakeRunner(versions)

    code = setup(
        runner,
        ready_linux,
        platform="linux",
        plugins={"vagrant-libvirt": "0.12.2"},
        groups={"libvirt"},
        tty=False,
    )

    assert code == 0
    assert "already in place" in capsys.readouterr().out


def test_linux_setup_tailscale_prints_the_install_script_when_missing(capsys):
    runner = FakeRunner()

    assert setup(runner, lambda _name: "", platform="linux", target="tailscale") == 0

    out = capsys.readouterr().out
    assert "https://tailscale.com/install.sh" in out
    assert runner.calls == []


def test_linux_setup_tailscale_starts_the_daemon_when_installed(capsys):
    def handler(args, _input, _cwd):
        if args[:3] == ["systemctl", "is-active", "--quiet"]:
            return fail()
        return ok()

    runner = FakeRunner(handler)

    assert setup(runner, ready_linux, platform="linux", target="tailscale") == 0

    assert runner.calls[-1]["args"] == ["sudo", "-n", "systemctl", "enable", "--now", "tailscaled"]
    assert "Sign in to finish." in capsys.readouterr().out


def test_setup_rejects_an_unknown_target():
    with pytest.raises(StratvmError, match="tailscale"):
        setup(FakeRunner(), ready_linux, platform="linux", target="windows")


def test_setup_rejects_an_unsupported_platform():
    with pytest.raises(StratvmError, match="Unsupported platform"):
        setup(FakeRunner(), ready_macos, platform="win32")


def test_setup_tailscale_rejects_an_unsupported_platform():
    with pytest.raises(StratvmError, match="Unsupported platform"):
        setup(FakeRunner(), ready_macos, platform="win32", target="tailscale")
