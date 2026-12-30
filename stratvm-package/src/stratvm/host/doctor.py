"""Public host checks and first-run setup. These commands do not need a lab."""

import getpass
import os
import sys

from stratvm.errors import StratvmError
from stratvm.host.hook import (
    LIBVIRT_PLUGIN,
    LIBVIRT_PLUGIN_VERSION,
    QEMU_PLUGIN,
    QEMU_PLUGIN_VERSION,
    _groups,
    ensure_tailscale,
    install_tools,
    plugin_versions,
    tailscale_cli,
    tailscale_installed,
    which,
)
from stratvm.inventory import load_inventory, locate_root
from stratvm.run import Runner

LINUX_APT = (
    "sudo",
    "apt-get",
    "install",
    "-y",
    "qemu-system-x86",
    "libvirt-daemon-system",
    "libvirt-clients",
)
TAILSCALE_LINUX_INSTALL = "curl -fsSL https://tailscale.com/install.sh | sh"
MIN_PYTHON = (3, 12)


def _plugin_map(plugins):
    if plugins is None:
        return plugin_versions()
    if isinstance(plugins, dict):
        return {str(name): str(version) for name, version in plugins.items()}
    return {str(name): "" for name in plugins}


def _python_version(python_info):
    info = python_info or sys.version_info
    return (info[0], info[1], info[2] if len(info) > 2 else 0)


def _version_text(runner, binary, args):
    if not binary:
        return ""
    result = runner.run([binary, *args], check=False)
    text = (result.out or result.err or "").strip().splitlines()
    return text[0].strip() if text else ""


def _plugin_ok(installed, name, required):
    if name not in installed:
        return False, ""
    version = installed.get(name) or ""
    if version and version != required:
        return False, version
    return True, version or required


def _line(ok, text):
    if ok:
        return f"[OK] {text}"
    return f"[!] {text}"


def doctor(
    runner=None,
    finder=which,
    *,
    platform=None,
    plugins=None,
    groups=None,
    cwd=None,
    python_info=None,
    app_present=None,
):
    runner = runner or Runner()
    platform = platform or sys.platform
    installed = _plugin_map(plugins)
    lines = ["StratVM environment check", ""]
    hints = []
    failed = False

    major, minor, patch = _python_version(python_info)
    python_label = f"Python {major}.{minor}.{patch}"
    if (major, minor) >= MIN_PYTHON:
        lines.append(_line(True, python_label))
    else:
        failed = True
        lines.append(_line(False, f"{python_label} is older than 3.12"))
        hints.append("Install Python 3.12 or newer.")

    vagrant = finder("vagrant")
    if vagrant:
        version = _version_text(runner, vagrant, ["--version"])
        lines.append(_line(True, version or "Vagrant"))
    else:
        failed = True
        lines.append(_line(False, "Vagrant is not installed"))
        hints.append("Run: stratvm setup")

    qemu = finder("qemu-system-x86_64")
    if qemu:
        lines.append(_line(True, "QEMU"))
    else:
        failed = True
        lines.append(_line(False, "QEMU is not installed"))
        hints.append("Run: stratvm setup")

    if platform == "darwin":
        ok, version = _plugin_ok(installed, QEMU_PLUGIN, QEMU_PLUGIN_VERSION)
        if ok:
            lines.append(_line(True, f"{QEMU_PLUGIN} {version}"))
        else:
            failed = True
            if version:
                lines.append(_line(False, f"{QEMU_PLUGIN} {version} is not {QEMU_PLUGIN_VERSION}"))
            else:
                lines.append(_line(False, f"{QEMU_PLUGIN} is not installed"))
            hints.append("Run: stratvm setup")
    elif platform.startswith("linux"):
        if finder("virsh"):
            lines.append(_line(True, "virsh"))
        else:
            failed = True
            lines.append(_line(False, "virsh is not installed"))
            hints.append("Run: stratvm setup")
        ok, version = _plugin_ok(installed, LIBVIRT_PLUGIN, LIBVIRT_PLUGIN_VERSION)
        if ok:
            lines.append(_line(True, f"{LIBVIRT_PLUGIN} {version}"))
        else:
            failed = True
            if version:
                lines.append(
                    _line(False, f"{LIBVIRT_PLUGIN} {version} is not {LIBVIRT_PLUGIN_VERSION}")
                )
            else:
                lines.append(_line(False, f"{LIBVIRT_PLUGIN} is not installed"))
            hints.append("Run: stratvm setup")
        if "libvirt" in _groups(groups):
            lines.append(_line(True, "libvirt group"))
        else:
            failed = True
            lines.append(_line(False, "This user is not in the libvirt group"))
            hints.append("Run: stratvm setup")
    else:
        failed = True
        lines.append(_line(False, f"Unsupported platform {platform}"))

    if tailscale_installed(finder, platform=platform, app_present=app_present):
        cli = tailscale_cli(finder, platform=platform, app_present=app_present)
        signed_in = False
        if cli:
            signed_in = runner.run([cli, "status"], check=False).code == 0
        if signed_in:
            lines.append(_line(True, "Tailscale is signed in"))
        else:
            lines.append(_line(False, "Tailscale is installed but not signed in"))
            hints.append("Run: stratvm setup tailscale")
    else:
        lines.append(_line(False, "Tailscale is not installed"))
        hints.append("Run: stratvm setup tailscale")

    root = locate_root(cwd)
    if root is None:
        lines.append(_line(False, "No vm/inventory.toml in this directory"))
        hints.append("Run: stratvm init")
    else:
        lines.append(_line(True, f"Lab inventory at {root / 'vm' / 'inventory.toml'}"))
        try:
            inventory = load_inventory(root / "vm" / "inventory.toml")
        except (StratvmError, OSError) as exc:
            failed = True
            lines.append(_line(False, f"Could not read the inventory: {exc}"))
            hints.append("Fix vm/inventory.toml, then run: stratvm validate")
        else:
            missing = []
            for vm in inventory.vms:
                secret = vm.secret_dir(root) / "tailscale.env"
                if not secret.is_file():
                    missing.append(vm.name)
            for name in missing:
                lines.append(_line(False, f"Missing secrets/vms/{name}/tailscale.env"))
            if missing:
                hints.append("Write each guest Tailscale secret, or run stratvm tailscale-client.")

    print("\n".join(lines))
    unique_hints = []
    for hint in hints:
        if hint not in unique_hints:
            unique_hints.append(hint)
    if unique_hints:
        print()
        print("\n".join(unique_hints))
    return 1 if failed else 0


def _linux_user():
    return os.environ.get("USER") or getpass.getuser()


def _linux_steps(finder, plugins, groups):
    steps = []
    if not finder("vagrant"):
        steps.append(("note", "Install the vagrant package, then run stratvm setup again."))
    if not finder("qemu-system-x86_64") or not finder("virsh"):
        if finder("apt-get"):
            steps.append(("run", list(LINUX_APT)))
        else:
            steps.append(
                (
                    "note",
                    "The documented Linux path is Debian or Ubuntu with apt.",
                )
            )
            steps.append(("note", " ".join(LINUX_APT)))
    if "libvirt" not in _groups(groups):
        steps.append(("run", ["sudo", "usermod", "-aG", "libvirt", _linux_user()]))
        steps.append(("note", "Log out and back in after adding this user to the libvirt group."))
    if LIBVIRT_PLUGIN not in _plugin_map(plugins):
        if finder("vagrant"):
            steps.append(
                (
                    "run",
                    [
                        "vagrant",
                        "plugin",
                        "install",
                        LIBVIRT_PLUGIN,
                        "--plugin-version",
                        LIBVIRT_PLUGIN_VERSION,
                    ],
                )
            )
        else:
            steps.append(
                (
                    "note",
                    "vagrant plugin install "
                    f"{LIBVIRT_PLUGIN} --plugin-version {LIBVIRT_PLUGIN_VERSION}",
                )
            )
    return steps


def _print_steps(steps):
    for kind, value in steps:
        if kind == "run":
            print(" ".join(value))
        else:
            print(value)


def _confirm_linux(confirm, tty):
    if tty is None:
        tty = sys.stdin.isatty()
    if not tty:
        print("stdin is not a TTY, so these commands were not run.")
        return False
    if confirm is None:
        raw = input("Run these commands? [y/N]: ").strip().lower()
        return raw in {"y", "yes"}
    return bool(confirm())


def _setup_linux(runner, finder, plugins, groups, confirm, tty):
    steps = _linux_steps(finder, plugins, groups)
    runnable = [step for step in steps if step[0] == "run"]
    if not steps:
        print("Host tools for creating a VM are already in place.")
    else:
        print("Linux host setup:")
        _print_steps(steps)
        if runnable and _confirm_linux(confirm, tty):
            for kind, value in steps:
                if kind != "run":
                    continue
                result = runner.run(value, check=False, stream=True)
                if result.code != 0:
                    print(result.err.strip() or f"{' '.join(value)} failed.")
    if not tailscale_installed(finder, platform="linux"):
        print("Install Tailscale:")
        print(f"  {TAILSCALE_LINUX_INSTALL}")
        print("Then sign in. stratvm setup does not sign in.")
    else:
        ensure_tailscale(runner, finder, platform="linux")
    return 0


def setup(
    runner=None,
    finder=which,
    *,
    platform=None,
    plugins=None,
    groups=None,
    target="",
    confirm=None,
    tty=None,
    app_present=None,
):
    runner = runner or Runner()
    platform = platform or sys.platform
    if target not in {"", "tailscale"}:
        raise StratvmError("Use stratvm setup, or stratvm setup tailscale.")
    if target == "tailscale":
        if platform == "darwin":
            ensure_tailscale(runner, finder, platform=platform, app_present=app_present)
            print("Tailscale was installed or started if needed. Sign in to finish.")
            return 0
        if platform.startswith("linux"):
            if not tailscale_installed(finder, platform=platform):
                print("Install Tailscale:")
                print(f"  {TAILSCALE_LINUX_INSTALL}")
                print("Then sign in. stratvm setup does not sign in.")
                return 0
            ensure_tailscale(runner, finder, platform=platform)
            print("Tailscale was started if needed. Sign in to finish.")
            return 0
        raise StratvmError(f"Unsupported platform {platform}.")
    if platform == "darwin":
        install_tools(runner, finder, platform=platform, plugins=plugins, groups=groups)
        ensure_tailscale(runner, finder, platform=platform, app_present=app_present)
        return 0
    if platform.startswith("linux"):
        return _setup_linux(runner, finder, plugins, groups, confirm, tty)
    raise StratvmError(f"Unsupported platform {platform}.")
