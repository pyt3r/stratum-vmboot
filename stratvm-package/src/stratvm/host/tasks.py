"""Editor tasks for the host build steps and the admin and registry VMs."""

import json
from pathlib import Path

from stratvm.errors import StratvmError
from stratvm.host.actions import actions_text, merge_lab_actions
from stratvm.urls import vm_urls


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
    command = '"${workspaceFolder}/.venv/bin/stratvm" ' + " ".join(args)
    return {
        "label": label,
        "type": "shell",
        "command": command,
        "problemMatcher": [],
        "presentation": presentation,
    }


def _sequence(label, labels):
    return {
        "label": label,
        "dependsOn": list(labels),
        "dependsOrder": "sequence",
        "problemMatcher": [],
    }


def _editor_vms(inventory):
    if not inventory.lab.core_vm:
        return list(inventory.vms)
    names = {inventory.lab.core_vm, inventory.lab.registry_vm}
    names.discard("")
    return [vm for vm in inventory.vms if vm.name in names]


def _browser_task(vm):
    return _task(
        f"Open Browser {vm.name}",
        ["host", "open-browser", vm.name],
        _presentation(reveal="silent", close=True, panel="shared"),
    )


def _vm_tasks(vm, urls):
    specs = (
        ("Create VM", "create", _presentation()),
        ("Delete VM", "delete", _presentation()),
        ("Open VM", "open", _presentation()),
        ("Start VM", "start", _presentation()),
        ("Stop VM", "stop", _presentation(panel="shared")),
        ("Restart VM", "restart", _presentation()),
        ("Update VM", "update", _presentation()),
        ("Pull Latest Images", "pull-images", _presentation()),
        ("Update and Restart Containers", "update-containers", _presentation()),
    )
    rows = [
        _task(f"{label} {vm.name}", ["host", verb, vm.name], presentation)
        for label, verb, presentation in specs
    ]
    if urls:
        rows.append(_browser_task(vm))
    return rows


def render_tasks(inventory, root=None):
    tasks = [
        _task("View VMs", ["host", "view"], _presentation(focus=True)),
        _task("Install Lab Tools", ["host", "install-tools"], _presentation()),
    ]
    if inventory.lab.registry_vm:
        tasks.extend(
            [
                _task("Mirror Base Box", ["host", "box", "mirror-base"], _presentation()),
                _task(
                    "Package & Push Box - base",
                    ["host", "box", "package", "base"],
                    _presentation(),
                ),
                _task(
                    "Package & Push Box - agent",
                    ["host", "box", "package", "agent"],
                    _presentation(),
                ),
                _sequence(
                    "Package & Push Box - base then agent",
                    ["Package & Push Box - base", "Package & Push Box - agent"],
                ),
                _task(
                    "Package & Push Python (all)",
                    ["host", "publish", "python"],
                    _presentation(),
                ),
                _task(
                    "Package & Push Images (all)",
                    ["host", "publish", "image"],
                    _presentation(),
                ),
                _task("Backup Registry", ["host", "registry", "backup"], _presentation()),
                _sequence(
                    "Package & Push Python then Images (all)",
                    ["Package & Push Python (all)", "Package & Push Images (all)"],
                ),
            ]
        )
        if inventory.lab.core_vm:
            tasks.append(_task("Check Artifacts (all)", ["host", "artifacts"], _presentation()))
    editor_vms = _editor_vms(inventory)
    for vm in editor_vms:
        tasks.extend(_vm_tasks(vm, vm_urls(root, inventory, vm)))
    if inventory.lab.schema_version >= 2:
        for vm in inventory.vms:
            if vm not in editor_vms and vm_urls(root, inventory, vm):
                tasks.append(_browser_task(vm))
    registry = inventory.lab.registry_vm
    admin = inventory.lab.core_vm
    if registry and admin:
        update_both = f"Update VM {registry} then {admin}"
        tasks.append(
            _sequence(
                update_both,
                [f"Update VM {registry}", f"Update VM {admin}"],
            )
        )
        tasks.append(
            _sequence(
                "Package, Push, & Update (registry & admin)",
                ["Package & Push Python then Images (all)", update_both],
            )
        )
    return {"version": "2.0.0", "tasks": tasks}


def tasks_text(inventory, root=None):
    return json.dumps(render_tasks(inventory, root), indent=2, ensure_ascii=False) + "\n"


def lab_actions_text(root, inventory):
    text = actions_text(inventory)
    path = Path(root) / "vm" / "komodo" / "actions.json"
    if not path.is_file():
        return text
    try:
        extra = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise StratvmError(f"Could not read {path}. {exc}") from exc
    merged = merge_lab_actions(json.loads(text), extra, path)
    return json.dumps(merged, indent=2, ensure_ascii=False) + "\n"


def write_tasks(root, inventory, *, check=False):
    root = Path(root)
    files = [(root / ".vscode" / "tasks.json", tasks_text(inventory, root))]
    if inventory.lab.core_vm:
        files.append(
            (root / "vm" / "guest" / "komodo" / "actions.json", lab_actions_text(root, inventory))
        )
    files = tuple(files)
    if check:
        for path, text in files:
            current = path.read_text() if path.is_file() else ""
            if current != text:
                raise StratvmError(f"{path.relative_to(root)} does not match vm/inventory.toml.")
        return files[0][0]
    for path, text in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return files[0][0]
