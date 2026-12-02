"""Editor tasks, one per inventory VM, plus the two host groups."""

import json
from pathlib import Path

from vmboot.errors import VmbootError
from vmboot.host.actions import actions_text, indexed_actions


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


def _from_entry(entry, presentation=None):
    return _task(entry.label, ["host", *entry.args], presentation or _presentation())


def render_tasks(inventory):
    tasks = [
        _task("View VMs", ["host", "view"], _presentation(focus=True)),
        _task("Install Lab Tools", ["host", "install-tools"], _presentation()),
        _task("Mirror Base Box", ["host", "box", "mirror-base"], _presentation()),
        _task("Package & Push Base", ["host", "box", "package", "base"], _presentation()),
        _task(
            "Package & Push Box agent",
            ["host", "box", "package", "agent"],
            _presentation(),
        ),
    ]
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
    per_vm, per_group = indexed_actions(inventory)
    for vm in inventory.vms:
        power = per_vm[vm.name]
        tasks.append(_task(f"Create VM {vm.name}", ["host", "create", vm.name], _presentation()))
        tasks.append(_task(f"Delete VM {vm.name}", ["host", "delete", vm.name], _presentation()))
        tasks.append(_task(f"Open VM {vm.name}", ["host", "open", vm.name], _presentation()))
        tasks.append(_from_entry(power["start"]))
        tasks.append(_from_entry(power["stop"], _presentation(panel="shared")))
        tasks.append(_from_entry(power["restart"]))
        tasks.append(_task(f"Update VM {vm.name}", ["host", "update", vm.name], _presentation()))
        tasks.append(_from_entry(power["update-images"]))
        if vm.urls:
            tasks.append(
                _task(
                    f"Open Browser {vm.name}",
                    ["host", "open-browser", vm.name],
                    _presentation(reveal="silent", close=True, panel="shared"),
                )
            )
    for group in ("macbook", "desktop"):
        if group not in per_group:
            continue
        power = per_group[group]
        tasks.append(
            _task(f"Create All {group}", ["host", "create", "--group", group], _presentation())
        )
        tasks.append(
            _task(f"Delete All {group}", ["host", "delete", "--group", group], _presentation())
        )
        tasks.append(_from_entry(power["start"]))
        tasks.append(_from_entry(power["stop"]))
        tasks.append(_from_entry(power["restart"]))
        tasks.append(
            _task(f"Update All {group}", ["host", "update", "--group", group], _presentation())
        )
        tasks.append(_from_entry(power["update-images"]))
    return {"version": "2.0.0", "tasks": tasks}


def tasks_text(inventory):
    return json.dumps(render_tasks(inventory), indent=2, ensure_ascii=False) + "\n"


def write_tasks(root, inventory, *, check=False):
    root = Path(root)
    files = (
        (root / ".vscode" / "tasks.json", tasks_text(inventory)),
        (root / "vm" / "guest" / "komodo" / "actions.json", actions_text(inventory)),
    )
    if check:
        for path, text in files:
            current = path.read_text() if path.is_file() else ""
            if current != text:
                raise VmbootError(f"{path.relative_to(root)} does not match vm/inventory.toml.")
        return files[0][0]
    for path, text in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return files[0][0]
