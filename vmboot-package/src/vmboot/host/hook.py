"""Session start and the lab-tool check. Both fail open when called from the hook."""

import os
import sys
from pathlib import Path

from vmboot.errors import VmbootError

TOOL_DIRS = ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew")

VAGRANT_STEPS = """Vagrant is not installed.
  macOS: brew install --cask vagrant
  Linux: install the vagrant package, then start this session again."""

VIRTUALBOX_STEPS = """VirtualBox is not installed.
  macOS: brew install --cask virtualbox
  VirtualBox needs an admin password and a kernel-extension approval.
  The hook does not install it.
  Linux: install virtualbox from your package manager, then approve its kernel module."""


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


def tool_report(finder=which):
    lines = []
    if not finder("vagrant"):
        lines.append(VAGRANT_STEPS)
    if not finder("VBoxManage"):
        lines.append(VIRTUALBOX_STEPS)
    return "\n".join(lines)


def install_tools(runner, finder=which):
    report = tool_report(finder)
    if report:
        print(report)
    brew = finder("brew")
    if brew and not finder("vagrant"):
        print("Installing Vagrant with Homebrew.")
        result = runner.run(
            [brew, "install", "--cask", "vagrant"],
            env={
                **os.environ,
                "HOMEBREW_NO_AUTO_UPDATE": "1",
                "HOMEBREW_NO_INSTALL_CLEANUP": "1",
                "HOMEBREW_NO_ENV_HINTS": "1",
            },
            check=False,
        )
        if result.code != 0:
            print(result.err.strip() or "brew install vagrant failed.")
    if not finder("VBoxManage"):
        print("Install VirtualBox yourself. The hook cannot approve its kernel extension.")
    return 0


def _tailscale_running(runner):
    if sys.platform == "darwin":
        return runner.run(["pgrep", "-xq", "Tailscale"], check=False).code == 0
    return runner.run(["systemctl", "is-active", "--quiet", "tailscaled"], check=False).code == 0


def ensure_tailscale(runner, finder=which):
    """Install and start Tailscale when Homebrew can. Do not sign in."""
    brew = finder("brew")
    if sys.platform == "darwin":
        if not Path("/Applications/Tailscale.app").is_dir():
            if not brew:
                return
            runner.run(
                [brew, "install", "--cask", "tailscale"],
                env={
                    **os.environ,
                    "HOMEBREW_NO_AUTO_UPDATE": "1",
                    "HOMEBREW_NO_INSTALL_CLEANUP": "1",
                    "HOMEBREW_NO_ENV_HINTS": "1",
                },
                check=False,
            )
        if Path("/Applications/Tailscale.app").is_dir() and not _tailscale_running(runner):
            runner.run(["open", "-a", "Tailscale"], check=False)
        return
    if sys.platform.startswith("linux"):
        if not finder("tailscale"):
            if not brew:
                return
            runner.run([brew, "install", "tailscale"], check=False)
        if not _tailscale_running(runner):
            runner.run(["sudo", "-n", "systemctl", "enable", "--now", "tailscaled"], check=False)


def maybe_start_admin(lab, finder=which):
    if tool_report(finder):
        return
    current = lab.current_host()
    admin = lab.inventory.vm(lab.inventory.lab.core_vm)
    if current is None or admin.host != current.name:
        return
    status = lab.vagrant_for(admin).status()
    if status == "not_created":
        return
    if status == "running":
        return
    print(f"Starting {admin.name}.")
    lab.vagrant_for(admin).up(provision=False)


def session_start(lab, finder=which):
    try:
        report = tool_report(finder)
        if report:
            print(report)
        else:
            maybe_start_admin(lab, finder)
        ensure_tailscale(lab.runner, finder)
    except (VmbootError, OSError) as exc:
        print(f"session-start: {exc}", file=sys.stderr)
    return 0
