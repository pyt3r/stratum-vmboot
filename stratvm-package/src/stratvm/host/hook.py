"""Session start and the lab-tool check. Both fail open when called from the hook."""

import grp
import json
import os
import sys
from pathlib import Path

from stratvm.errors import StratvmError

TOOL_DIRS = ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew")
QEMU_PLUGIN = "vagrant-qemu"
QEMU_PLUGIN_VERSION = "0.8.0"
LIBVIRT_PLUGIN = "vagrant-libvirt"
LIBVIRT_PLUGIN_VERSION = "0.12.2"

VAGRANT_STEPS = """Vagrant is not installed.
  macOS: brew install --cask vagrant
  Linux: install the vagrant package, then start this session again."""

QEMU_STEPS = """QEMU is not installed.
  macOS: brew install qemu"""

QEMU_PLUGIN_STEPS = f"""The vagrant-qemu plugin is not installed.
  vagrant plugin install {QEMU_PLUGIN} --plugin-version {QEMU_PLUGIN_VERSION}"""

LIBVIRT_STEPS = """QEMU and libvirt are not installed.
  sudo apt-get install -y qemu-system-x86 libvirt-daemon-system libvirt-clients
  The hook does not install them."""

LIBVIRT_PLUGIN_STEPS = f"""The vagrant-libvirt plugin is not installed.
  vagrant plugin install {LIBVIRT_PLUGIN} --plugin-version {LIBVIRT_PLUGIN_VERSION}"""

LIBVIRT_GROUP_STEPS = """This user is not in the libvirt group.
  sudo usermod -aG libvirt "$USER"
  Log out and back in. The hook does not change groups."""

_BREW_ENV = {
    "HOMEBREW_NO_AUTO_UPDATE": "1",
    "HOMEBREW_NO_INSTALL_CLEANUP": "1",
    "HOMEBREW_NO_ENV_HINTS": "1",
}


def which(name):
    found = _on_path(name)
    if found:
        return found
    for prefix in TOOL_DIRS:
        candidate = Path(prefix) / "bin" / name
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def _on_path(name):
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        candidate = Path(directory) / name
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def plugin_versions():
    path = Path.home() / ".vagrant.d" / "plugins.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    installed = data.get("installed") if isinstance(data, dict) else None
    if isinstance(installed, dict):
        versions = {}
        for name, meta in installed.items():
            version = ""
            if isinstance(meta, dict):
                version = str(meta.get("installed_gem_version") or meta.get("gem_version") or "")
            versions[str(name)] = version
        return versions
    if isinstance(installed, list):
        return {str(item): "" for item in installed}
    return {}


def _installed_plugins():
    return set(plugin_versions())


def _group_names():
    names = set()
    for gid in os.getgroups():
        try:
            names.add(grp.getgrgid(gid).gr_name)
        except KeyError:
            continue
    return names


def _plugins(plugins):
    if plugins is None:
        return _installed_plugins()
    return set(plugins)


def _groups(groups):
    if groups is None:
        return _group_names()
    return set(groups)


def tool_report(finder=which, *, platform=None, plugins=None, groups=None):
    platform = platform or sys.platform
    lines = []
    if not finder("vagrant"):
        lines.append(VAGRANT_STEPS)
    installed = _plugins(plugins)
    if platform == "darwin":
        if not finder("qemu-system-x86_64"):
            lines.append(QEMU_STEPS)
        if QEMU_PLUGIN not in installed:
            lines.append(QEMU_PLUGIN_STEPS)
    elif platform.startswith("linux"):
        if not finder("virsh") or not finder("qemu-system-x86_64"):
            lines.append(LIBVIRT_STEPS)
        if LIBVIRT_PLUGIN not in installed:
            lines.append(LIBVIRT_PLUGIN_STEPS)
        if "libvirt" not in _groups(groups):
            lines.append(LIBVIRT_GROUP_STEPS)
    return "\n".join(lines)


def _brew_env():
    return {**os.environ, **_BREW_ENV}


def install_tools(runner, finder=which, *, platform=None, plugins=None, groups=None):
    platform = platform or sys.platform
    report = tool_report(finder, platform=platform, plugins=plugins, groups=groups)
    if report:
        print(report)
    brew = finder("brew")
    if brew and not finder("vagrant"):
        print("Installing Vagrant with Homebrew.")
        result = runner.run(
            [brew, "install", "--cask", "vagrant"],
            env=_brew_env(),
            check=False,
        )
        if result.code != 0:
            print(result.err.strip() or "brew install vagrant failed.")
    if platform != "darwin":
        return 0
    if brew and not finder("qemu-system-x86_64"):
        print("Installing QEMU with Homebrew.")
        result = runner.run([brew, "install", "qemu"], env=_brew_env(), check=False)
        if result.code != 0:
            print(result.err.strip() or "brew install qemu failed.")
    if finder("vagrant") and QEMU_PLUGIN not in _plugins(plugins):
        print("Installing vagrant-qemu.")
        result = runner.run(
            [
                "vagrant",
                "plugin",
                "install",
                QEMU_PLUGIN,
                "--plugin-version",
                QEMU_PLUGIN_VERSION,
            ],
            check=False,
        )
        if result.code != 0:
            print(result.err.strip() or "vagrant plugin install vagrant-qemu failed.")
    return 0


def _tailscale_running(runner, platform=None):
    platform = platform or sys.platform
    if platform == "darwin":
        return runner.run(["pgrep", "-xq", "Tailscale"], check=False).code == 0
    return runner.run(["systemctl", "is-active", "--quiet", "tailscaled"], check=False).code == 0


def tailscale_cli(finder=which, *, platform=None, app_present=None):
    found = finder("tailscale")
    if found:
        return found
    platform = platform or sys.platform
    if platform != "darwin":
        return ""
    if app_present is False:
        return ""
    bundled = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    return ""


def tailscale_installed(finder=which, *, platform=None, app_present=None):
    platform = platform or sys.platform
    if tailscale_cli(finder, platform=platform, app_present=app_present):
        return True
    if platform == "darwin":
        if app_present is None:
            return Path("/Applications/Tailscale.app").is_dir()
        return bool(app_present)
    return False


def ensure_tailscale(runner, finder=which, *, platform=None, app_present=None):
    """Install and start Tailscale when Homebrew can. Do not sign in."""
    platform = platform or sys.platform
    brew = finder("brew")
    if platform == "darwin":
        present = (
            Path("/Applications/Tailscale.app").is_dir()
            if app_present is None
            else bool(app_present)
        )
        if not present:
            if not brew:
                return
            runner.run(
                [brew, "install", "--cask", "tailscale"],
                env=_brew_env(),
                check=False,
            )
            present = (
                Path("/Applications/Tailscale.app").is_dir()
                if app_present is None
                else bool(app_present)
            )
        if present and not _tailscale_running(runner, platform=platform):
            runner.run(["open", "-a", "Tailscale"], check=False)
        return
    if platform.startswith("linux"):
        if not finder("tailscale"):
            if not brew:
                return
            runner.run([brew, "install", "tailscale"], check=False)
        if not _tailscale_running(runner, platform=platform):
            runner.run(["sudo", "-n", "systemctl", "enable", "--now", "tailscaled"], check=False)


def maybe_start_admin(lab, finder=which, plugins=None):
    if tool_report(finder, platform=lab.platform, plugins=plugins):
        return
    current = lab.current_host()
    if not lab.inventory.lab.core_vm:
        return
    admin = lab.inventory.require_core()
    if current is None or admin.host != current.name:
        return
    status = lab.vagrant_for(admin).status()
    if status == "not_created":
        return
    if status == "running":
        return
    print(f"Starting {admin.name}.")
    lab.vagrant_for(admin).up(provision=False)


def session_start(lab, finder=which, plugins=None):
    try:
        report = tool_report(finder, platform=lab.platform, plugins=plugins)
        if report:
            print(report)
        else:
            maybe_start_admin(lab, finder, plugins=plugins)
        ensure_tailscale(lab.runner, finder)
    except (StratvmError, OSError) as exc:
        print(f"session-start: {exc}", file=sys.stderr)
    return 0
