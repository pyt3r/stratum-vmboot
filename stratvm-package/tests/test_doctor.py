from pathlib import Path

import pytest
from stratvm.errors import StratvmError
from stratvm.host.doctor import doctor, setup
from stratvm.profile import init_lab
from stratvm.run import Result


class FakeRunner:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler or (lambda *_args: Result(0, "", ""))

    def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
        self.calls.append(
            {"args": list(args), "input": input, "cwd": cwd, "env": env, "stream": stream}
        )
        result = self.handler(list(args), input, cwd)
        if check and result.code != 0:
            raise StratvmError(result.err or result.out or "failed")
        return result


def _ready_macos(name):
    if name in {"vagrant", "qemu-system-x86_64", "tailscale", "brew"}:
        return f"/usr/bin/{name}"
    return ""


def _ready_linux(name):
    if name in {"vagrant", "qemu-system-x86_64", "virsh", "tailscale", "apt-get"}:
        return f"/usr/bin/{name}"
    return ""


def _versions(args, _input, _cwd):
    if args[-1] == "--version":
        return Result(0, "Vagrant 2.4.9\n", "")
    if args[-1] == "status":
        return Result(0, "logged in\n", "")
    return Result(0, "", "")


def test_doctor_ok_on_macos_without_inventory(tmp_path, capsys):
    runner = FakeRunner(_versions)
    code = doctor(
        runner,
        _ready_macos,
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
    runner = FakeRunner(lambda *_args: Result(1, "", "missing"))
    code = doctor(
        runner,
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
    runner = FakeRunner(_versions)
    code = doctor(
        runner,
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


def test_doctor_warns_when_a_guest_secret_is_missing(tmp_path, capsys):
    init_lab(tmp_path, platform="darwin", vm="dev", tailnet="example")
    runner = FakeRunner(_versions)
    code = doctor(
        runner,
        _ready_macos,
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


def test_macos_setup_installs_qemu_and_the_plugin():
    runner = FakeRunner()

    def finder(name):
        if name in {"brew", "vagrant"}:
            return f"/usr/bin/{name}"
        return ""

    assert (
        setup(
            runner,
            finder,
            platform="darwin",
            plugins=set(),
            app_present=True,
        )
        == 0
    )
    commands = [call["args"] for call in runner.calls]
    assert ["/usr/bin/brew", "install", "qemu"] in commands
    assert [
        "vagrant",
        "plugin",
        "install",
        "vagrant-qemu",
        "--plugin-version",
        "0.8.0",
    ] in commands


def test_linux_setup_prints_and_skips_without_a_tty(capsys):
    runner = FakeRunner()

    def finder(name):
        if name in {"vagrant", "apt-get"}:
            return f"/usr/bin/{name}"
        return ""

    assert (
        setup(
            runner,
            finder,
            platform="linux",
            plugins=set(),
            groups=set(),
            tty=False,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert runner.calls == []
    assert "sudo apt-get install -y qemu-system-x86 libvirt-daemon-system libvirt-clients" in out
    assert "sudo usermod -aG libvirt" in out
    assert "vagrant plugin install vagrant-libvirt --plugin-version 0.12.2" in out
    assert "stdin is not a TTY" in out
    assert "https://tailscale.com/install.sh" in out


def test_linux_setup_skips_when_confirmation_is_declined(capsys):
    runner = FakeRunner()

    def finder(name):
        if name in {"vagrant", "apt-get"}:
            return f"/usr/bin/{name}"
        return ""

    assert (
        setup(
            runner,
            finder,
            platform="linux",
            plugins=set(),
            groups=set(),
            tty=True,
            confirm=lambda: False,
        )
        == 0
    )
    assert runner.calls == []
    assert "apt-get install" in capsys.readouterr().out


def test_linux_setup_runs_after_confirmation():
    runner = FakeRunner()

    def finder(name):
        if name in {"vagrant", "apt-get"}:
            return f"/usr/bin/{name}"
        return ""

    assert (
        setup(
            runner,
            finder,
            platform="linux",
            plugins=set(),
            groups=set(),
            tty=True,
            confirm=lambda: True,
        )
        == 0
    )
    commands = [call["args"] for call in runner.calls]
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


def test_linux_setup_without_apt_prints_the_documented_path(capsys):
    runner = FakeRunner()
    assert (
        setup(
            runner,
            lambda name: "/usr/bin/vagrant" if name == "vagrant" else "",
            platform="linux",
            plugins=set(),
            groups={"libvirt"},
            tty=False,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Debian or Ubuntu" in out
    assert runner.calls == []


def test_setup_rejects_an_unknown_target():
    with pytest.raises(StratvmError, match="tailscale"):
        setup(FakeRunner(), _ready_linux, platform="linux", target="windows")


def test_doctor_linux_ok_when_tools_and_group_are_present(tmp_path, capsys):
    runner = FakeRunner(_versions)
    secret_root = tmp_path
    code = doctor(
        runner,
        _ready_linux,
        platform="linux",
        plugins={"vagrant-libvirt": "0.12.2"},
        groups={"libvirt"},
        cwd=secret_root,
        python_info=(3, 12, 4),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "[OK] virsh" in out
    assert "[OK] vagrant-libvirt 0.12.2" in out
    assert "[OK] libvirt group" in out
    assert Path(secret_root).is_dir()
