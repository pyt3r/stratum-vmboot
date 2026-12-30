from types import SimpleNamespace

import pytest
from helpers import FakeRunner, edit_inventory, fail, ok, write_file
from stratvm.errors import StratvmError
from stratvm.host.hook import (
    ensure_tailscale,
    install_tools,
    maybe_start_admin,
    plugin_versions,
    session_start,
    tool_report,
)


def present(name):
    return f"/usr/bin/{name}"


def missing_qemu(name):
    if name in {"brew", "vagrant"}:
        return f"/usr/bin/{name}"
    return ""


@pytest.fixture
def ignore_tailscale(monkeypatch):
    monkeypatch.setattr("stratvm.host.hook.ensure_tailscale", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("stratvm.host.hook.os.getgroups", lambda: [42, 99])

    def group(gid):
        if gid == 99:
            raise KeyError(gid)
        return SimpleNamespace(gr_name="libvirt")

    monkeypatch.setattr("stratvm.host.hook.grp.getgrgid", group)


def test_session_start_starts_a_stopped_admin(make_lab, ignore_tailscale, capsys):
    lab = make_lab({"admin": "poweroff"})

    assert session_start(lab, present, plugins={"vagrant-qemu"}) == 0

    assert lab.runner.machines("up") == ["admin"]
    assert "Starting admin." in capsys.readouterr().out


def test_session_start_does_not_create_a_missing_admin(make_lab, ignore_tailscale):
    lab = make_lab({"admin": "not_created"})

    assert session_start(lab, present, plugins={"vagrant-qemu"}) == 0

    assert lab.runner.machines("up") == []


def test_session_start_leaves_a_running_admin_alone(make_lab, ignore_tailscale):
    lab = make_lab({"admin": "running"})

    assert session_start(lab, present, plugins={"vagrant-qemu"}) == 0

    assert lab.runner.machines("up") == []


def test_session_start_on_the_desktop_does_not_start_admin(make_lab, ignore_tailscale):
    lab = make_lab({"admin": "poweroff"}, platform="linux")

    assert session_start(lab, present, plugins={"vagrant-libvirt"}) == 0

    assert lab.runner.machines("up") == []


def test_session_start_prints_missing_tools_and_skips_admin(make_lab, ignore_tailscale, capsys):
    lab = make_lab({"admin": "poweroff"})

    assert session_start(lab, lambda _name: "", plugins=set()) == 0

    assert lab.runner.machines("up") == []
    assert "Vagrant is not installed" in capsys.readouterr().out


def test_session_start_fails_open_when_vagrant_errors(make_lab, ignore_tailscale, capsys):
    def handler(_args, _input, _cwd):
        raise OSError("vagrant missing")

    lab = make_lab(runner=FakeRunner(handler))

    assert session_start(lab, present, plugins={"vagrant-qemu"}) == 0

    assert "session-start: vagrant missing" in capsys.readouterr().err


def test_session_start_fails_open_on_a_lab_error(make_lab, ignore_tailscale, monkeypatch, capsys):
    lab = make_lab({"admin": "poweroff"})

    def boom(*_args, **_kwargs):
        raise StratvmError("inventory unreadable")

    monkeypatch.setattr(lab, "current_host", boom)

    assert session_start(lab, present, plugins={"vagrant-qemu"}) == 0

    assert "session-start: inventory unreadable" in capsys.readouterr().err


def test_maybe_start_admin_skips_when_tools_are_missing(make_lab, ignore_tailscale):
    lab = make_lab({"admin": "poweroff"})

    maybe_start_admin(lab, lambda _name: "", plugins=set())

    assert lab.runner.machines("up") == []


def test_maybe_start_admin_skips_when_the_lab_has_no_core(make_lab, lab_root, ignore_tailscale):
    edit_inventory(lab_root, 'core_vm = "admin"\n', "")
    lab = make_lab({"admin": "poweroff"})

    maybe_start_admin(lab, present, plugins={"vagrant-qemu"})

    assert lab.runner.machines("up") == []


def test_tool_report_on_linux_names_libvirt():
    text = tool_report(lambda _name: "", platform="linux", plugins=set(), groups=set())

    assert "qemu-system-x86" in text
    assert "vagrant-libvirt --plugin-version 0.12.2" in text
    assert "libvirt group" in text


def test_tool_report_on_macos_is_empty_when_the_tools_are_present():
    text = tool_report(present, platform="darwin", plugins={"vagrant-qemu"})

    assert text == ""


def test_install_tools_on_macos_installs_qemu_and_the_plugin():
    runner = FakeRunner()

    assert install_tools(runner, missing_qemu, platform="darwin", plugins=set()) == 0

    commands = [call["args"] for call in runner.calls]
    assert commands[0][:3] == ["/usr/bin/brew", "install", "qemu"]
    assert commands[1] == [
        "vagrant",
        "plugin",
        "install",
        "vagrant-qemu",
        "--plugin-version",
        "0.8.0",
    ]


def test_install_tools_on_linux_prints_the_manual_steps_and_stops(capsys):
    runner = FakeRunner()

    code = install_tools(runner, lambda _name: "", platform="linux", plugins=set(), groups=set())

    assert code == 0

    assert runner.calls == []
    assert "libvirt" in capsys.readouterr().out


def test_install_tools_on_macos_installs_vagrant_with_homebrew():
    runner = FakeRunner()

    def finder(name):
        return "/usr/bin/brew" if name == "brew" else ""

    assert install_tools(runner, finder, platform="darwin", plugins=set()) == 0

    assert runner.calls[0]["args"] == ["/usr/bin/brew", "install", "--cask", "vagrant"]


def test_install_tools_prints_a_homebrew_failure(capsys):
    runner = FakeRunner(lambda *_args: fail("brew exploded"))

    assert install_tools(runner, missing_qemu, platform="darwin", plugins={"vagrant-qemu"}) == 0

    assert "brew exploded" in capsys.readouterr().out


def test_install_tools_prints_a_vagrant_install_failure(capsys):
    runner = FakeRunner(lambda *_args: fail(""))

    def finder(name):
        return "/usr/bin/brew" if name == "brew" else ""

    assert install_tools(runner, finder, platform="darwin", plugins=set()) == 0

    assert "brew install vagrant failed." in capsys.readouterr().out


def test_install_tools_prints_a_plugin_install_failure(capsys):
    runner = FakeRunner(lambda *_args: fail("plugin failed"))

    def finder(name):
        if name in {"vagrant", "qemu-system-x86_64"}:
            return f"/usr/bin/{name}"
        return ""

    assert install_tools(runner, finder, platform="darwin", plugins=set()) == 0

    assert "plugin failed" in capsys.readouterr().out


def test_plugin_versions_reads_the_vagrant_plugin_file(tmp_path, monkeypatch):
    monkeypatch.setattr("stratvm.host.hook.Path.home", lambda: tmp_path)
    write_file(
        tmp_path / ".vagrant.d" / "plugins.json",
        '{"installed": {"vagrant-qemu": {"installed_gem_version": "0.8.0"}}}',
    )

    assert plugin_versions() == {"vagrant-qemu": "0.8.0"}


def test_plugin_versions_accepts_a_list_of_plugin_names(tmp_path, monkeypatch):
    monkeypatch.setattr("stratvm.host.hook.Path.home", lambda: tmp_path)
    write_file(tmp_path / ".vagrant.d" / "plugins.json", '{"installed": ["vagrant-libvirt"]}')

    assert plugin_versions() == {"vagrant-libvirt": ""}


def test_plugin_versions_is_empty_when_the_file_is_missing_or_invalid(tmp_path, monkeypatch):
    monkeypatch.setattr("stratvm.host.hook.Path.home", lambda: tmp_path)

    assert plugin_versions() == {}

    write_file(tmp_path / ".vagrant.d" / "plugins.json", "{")
    assert plugin_versions() == {}

    write_file(tmp_path / ".vagrant.d" / "plugins.json", '{"installed": "vagrant-qemu"}')
    assert plugin_versions() == {}


def test_tool_report_reads_installed_plugins_when_none_are_passed(tmp_path, monkeypatch):
    monkeypatch.setattr("stratvm.host.hook.Path.home", lambda: tmp_path)
    write_file(
        tmp_path / ".vagrant.d" / "plugins.json",
        '{"installed": {"vagrant-qemu": {"gem_version": "0.8.0"}}}',
    )

    text = tool_report(present, platform="darwin")

    assert text == ""


def running_tailscale(args, _input, _cwd):
    if args[:2] in (["pgrep", "-xq"], ["systemctl", "is-active"]):
        return ok()
    return ok()


def stopped_tailscale(args, _input, _cwd):
    if args[:2] == ["pgrep", "-xq"] or args[:3] == ["systemctl", "is-active", "--quiet"]:
        return fail()
    return ok()


def test_ensure_tailscale_on_macos_installs_the_app_with_homebrew():
    runner = FakeRunner()

    def finder(name):
        return "/opt/homebrew/bin/brew" if name == "brew" else ""

    ensure_tailscale(runner, finder, platform="darwin", app_present=False)

    assert runner.calls[0]["args"] == ["/opt/homebrew/bin/brew", "install", "--cask", "tailscale"]
    assert runner.find("open") == []


def test_ensure_tailscale_on_macos_opens_the_app_when_it_is_not_running():
    runner = FakeRunner(stopped_tailscale)

    ensure_tailscale(runner, present, platform="darwin", app_present=True)

    assert runner.calls[-1]["args"] == ["open", "-a", "Tailscale"]


def test_ensure_tailscale_on_macos_leaves_a_running_app_alone():
    runner = FakeRunner(running_tailscale)

    ensure_tailscale(runner, present, platform="darwin", app_present=True)

    assert runner.find("open") == []
    assert runner.find("brew") == []


def test_ensure_tailscale_on_macos_does_nothing_without_homebrew():
    runner = FakeRunner()

    ensure_tailscale(runner, lambda _name: "", platform="darwin", app_present=False)

    assert runner.calls == []


def test_ensure_tailscale_on_linux_installs_with_homebrew_and_starts_the_daemon():
    runner = FakeRunner(stopped_tailscale)
    installed = {"tailscale": False}

    def finder(name):
        if name == "brew":
            return "/home/linuxbrew/.linuxbrew/bin/brew"
        if name == "tailscale" and installed["tailscale"]:
            return "/usr/bin/tailscale"
        return ""

    def handler(args, input, cwd):
        if args[:2] == ["/home/linuxbrew/.linuxbrew/bin/brew", "install"]:
            installed["tailscale"] = True
        return stopped_tailscale(args, input, cwd)

    runner.handler = handler

    ensure_tailscale(runner, finder, platform="linux")

    commands = [call["args"] for call in runner.calls]
    assert commands[0] == ["/home/linuxbrew/.linuxbrew/bin/brew", "install", "tailscale"]
    assert commands[-1] == ["sudo", "-n", "systemctl", "enable", "--now", "tailscaled"]


def test_ensure_tailscale_on_linux_starts_the_daemon_when_the_cli_is_present():
    runner = FakeRunner(stopped_tailscale)

    ensure_tailscale(runner, present, platform="linux")

    assert runner.calls[-1]["args"] == ["sudo", "-n", "systemctl", "enable", "--now", "tailscaled"]
    assert runner.find("brew") == []


def test_ensure_tailscale_on_linux_does_nothing_without_the_cli_or_homebrew():
    runner = FakeRunner()

    ensure_tailscale(runner, lambda _name: "", platform="linux")

    assert runner.calls == []
