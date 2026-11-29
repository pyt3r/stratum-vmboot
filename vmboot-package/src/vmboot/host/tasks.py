"""Editor tasks, one per inventory VM, plus the two host groups."""

import json
from pathlib import Path

from vmboot.errors import VmbootError


def _presentation(reveal="always", focus=False, close=False, panel="dedicated"):
    return {
        "reveal": reveal,
        "panel": panel,
        "focus": focus,
        "close": close,
        "echo": True,
        "showReuseMessage": False,
    }


def _task(label, args, presentation):
    command = '"${workspaceFolder}/.venv/bin/vmboot" ' + " ".join(args)
    return {
        "label": label,
        "type": "shell",
        "command": command,
        "problemMatcher": [],
        "presentation": presentation,
    }


def render_tasks(inventory):
    tasks = [
        _task("View VMs", ["host", "view"], _presentation(focus=True)),
        _task("Install Lab Tools", ["host", "install-tools"], _presentation()),
        _task("Mirror Base Box", ["host", "box", "mirror-base"], _presentation()),
        _task("Package & Push Base", ["host", "box", "package", "base"], _presentation()),
    ]
    for role in ("agent", "hub"):
        tasks.append(
            _task(
                f"Package & Push Box {role}",
                ["host", "box", "package", role],
                _presentation(),
            )
        )
    tasks.append(
        _task(
            "Package & Push Python (all)",
            ["host", "publish", "python"],
            _presentation(),
        )
    )
    tasks.append(
        _task(
            "Package & Push Images (all)",
            ["host", "publish", "image"],
            _presentation(),
        )
    )
    tasks.append(_task("Republish Lab", ["host", "republish"], _presentation()))
    registry_host = inventory.vm(inventory.lab.registry_vm).host
    for vm in inventory.vms:
        if vm.role == "uat" and vm.host == registry_host:
            tasks.append(
                _task(
                    f"Build & Create VM {vm.name}",
                    ["host", "release", vm.name],
                    _presentation(),
                )
            )
            tasks.append(
                _task(
                    f"Build & Update VM {vm.name}",
                    ["host", "refresh", vm.name],
                    _presentation(),
                )
            )
    for vm in inventory.vms:
        tasks.append(_task(f"Create VM {vm.name}", ["host", "create", vm.name], _presentation()))
        tasks.append(_task(f"Delete VM {vm.name}", ["host", "delete", vm.name], _presentation()))
        tasks.append(_task(f"Open VM {vm.name}", ["host", "open", vm.name], _presentation()))
        tasks.append(_task(f"Start VM {vm.name}", ["host", "start", vm.name], _presentation()))
        tasks.append(
            _task(
                f"Stop VM {vm.name}",
                ["host", "stop", vm.name],
                _presentation(panel="shared"),
            )
        )
        tasks.append(_task(f"Update VM {vm.name}", ["host", "update", vm.name], _presentation()))
        if vm.urls:
            tasks.append(
                _task(
                    f"Open Browser {vm.name}",
                    ["host", "open-browser", vm.name],
                    _presentation(reveal="silent", close=True, panel="shared"),
                )
            )
    for group in ("macbook", "desktop"):
        if not inventory.group(group):
            continue
        for action, verb in (
            ("create", "Create"),
            ("delete", "Delete"),
            ("start", "Start"),
            ("stop", "Stop"),
            ("update", "Update"),
        ):
            tasks.append(
                _task(
                    f"{verb} All {group}",
                    ["host", action, "--group", group],
                    _presentation(),
                )
            )
    return {"version": "2.0.0", "tasks": tasks}


def tasks_text(inventory):
    return json.dumps(render_tasks(inventory), indent=2, ensure_ascii=False) + "\n"


def write_tasks(root, inventory, *, check=False):
    path = Path(root) / ".vscode" / "tasks.json"
    text = tasks_text(inventory)
    if check:
        current = path.read_text() if path.is_file() else ""
        if current != text:
            raise VmbootError("tasks.json does not match vm/inventory.toml.")
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path
