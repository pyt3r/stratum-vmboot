"""Komodo actions and procedures. Each action runs one command on one server."""

import json
from dataclasses import dataclass

from stratvm import schema
from stratvm.schema import setting

RESERVED_SCRIPTS = frozenset({"run", "wait", "running"})
ACTIONS_SCHEMA_URL = "https://pyt3r.com/stratvm/actions.schema.json"

# Each verb, and whether a procedure waits until the guest reports Ok.
VM_VERBS = (
    ("create", True),
    ("delete", False),
    ("start", True),
    ("stop", False),
    ("restart", True),
    ("update", True),
)
RELEASE_VERBS = (
    ("release", True),
    ("refresh", True),
)
CONTAINER_VERBS = ("pull-images", "update-containers")
_SYNC_VERBS = frozenset({"create", "update"})


def release_names(inventory):
    """Guests with release = true on the registry host."""
    if not inventory.lab.registry_vm:
        return ()
    host = inventory.vm(inventory.lab.registry_vm).host
    return tuple(vm.name for vm in inventory.vms if vm.release and vm.host == host)


def render_actions(inventory):
    if not inventory.lab.core_vm:
        return {"scripts": {}, "actions": [], "procedures": []}
    admin = inventory.require_core()
    releases = set(release_names(inventory))
    rows = []
    for vm in inventory.vms:
        if inventory.is_core(vm):
            continue
        for verb, _waits in VM_VERBS:
            rows.append(
                _run_row(f"stratvm-{verb}-{vm.name}", admin.hostname, _host_command(vm, verb))
            )
        if vm.name in releases:
            for verb, _waits in RELEASE_VERBS:
                rows.append(
                    _run_row(f"stratvm-{verb}-{vm.name}", admin.hostname, _host_command(vm, verb))
                )
        rows.append(_wait_row(f"stratvm-wait-{vm.name}", vm.hostname))
        rows.append(_running_row(f"stratvm-running-{vm.name}", vm.hostname))
        if vm.host != admin.host:
            rows.append(
                _run_row(
                    f"stratvm-sync-stacks-{vm.name}",
                    admin.hostname,
                    f"stratvm guest sync-stacks --server {vm.hostname}",
                )
            )
    for vm in inventory.vms:
        for verb in CONTAINER_VERBS:
            rows.append(_run_row(f"stratvm-{verb}-{vm.name}", vm.hostname, f"stratvm guest {verb}"))
    if inventory.lab.registry_vm:
        registry = inventory.require_registry()
        rows.append(
            _run_row(
                "stratvm-registry-backup",
                admin.hostname,
                f"stratvm guest relay {registry.host} registry backup",
            )
        )
        for vm in inventory.vms:
            rows.append(
                _run_row(
                    f"stratvm-artifacts-{vm.name}",
                    admin.hostname,
                    f"stratvm guest artifacts --vm {vm.name}",
                )
            )
    return {
        "scripts": render_scripts(),
        "actions": rows,
        "procedures": render_procedures(inventory),
    }


def actions_text(inventory):
    return json.dumps(render_actions(inventory), indent=2, ensure_ascii=False) + "\n"


@dataclass(frozen=True)
class LabAction:
    name: str = setting(doc="Unique action name. Names starting with `stratvm-` are reserved")
    script: str = setting(doc="`run`, `wait`, `running`, or a name from `scripts`")
    arguments: dict = setting({}, doc="Values the script reads from `ARGS`")


@dataclass(frozen=True)
class LabProcedure:
    name: str = setting(doc="Unique procedure name. Names starting with `stratvm-` are reserved")
    stages: tuple[dict, ...] = setting((), doc="Komodo procedure stages, passed on unchanged")


@dataclass(frozen=True)
class LabActions:
    schema_ref: str = setting("", key="$schema", doc="URL of this JSON Schema, for editors")
    scripts: dict[str, str] = setting({}, doc="TypeScript bodies by script name")
    actions: tuple[LabAction, ...] = setting((), doc="Komodo actions to add")
    procedures: tuple[LabProcedure, ...] = setting((), doc="Komodo procedures to add")


def actions_schema():
    """The JSON Schema of a lab's vm/komodo/actions.json."""
    return schema.document_schema(
        LabActions,
        ACTIONS_SCHEMA_URL,
        "stratvm Komodo actions",
        "vm/komodo/actions.json. stratvm also checks for reserved and repeated names.",
    )


def merge_lab_actions(base, extra, path="vm/komodo/actions.json"):
    lab, errors = schema.check_json(LabActions, extra)
    if len(errors) == 1:
        errors = [f"{path}: {errors[0]}"]
    schema.report(errors, path)
    merged_scripts = dict(base.get("scripts") or {})
    for name, body in lab.scripts.items():
        if name in RESERVED_SCRIPTS:
            errors.append(f"{path} cannot replace the generated {name} script.")
        elif not name or not body:
            errors.append(f"{path} scripts must be non-empty names and bodies.")
        else:
            merged_scripts[name] = body
    action_names = {row.get("name") for row in base.get("actions") or [] if row.get("name")}
    for action in lab.actions:
        named = _lab_name(action.name, action_names, path, "action", errors)
        if named and action.script not in merged_scripts:
            errors.append(f"{path} action {action.name} names an unknown script.")
    procedure_names = {row.get("name") for row in base.get("procedures") or [] if row.get("name")}
    for procedure in lab.procedures:
        _lab_name(procedure.name, procedure_names, path, "procedure", errors)
    schema.report(errors, path)
    # Rows pass through as written, so the generated file keeps their key order.
    return {
        "scripts": merged_scripts,
        "actions": [*(base.get("actions") or []), *extra.get("actions", [])],
        "procedures": [*(base.get("procedures") or []), *extra.get("procedures", [])],
    }


def _lab_name(name, seen, path, kind, errors):
    if name.startswith("stratvm-"):
        errors.append(f"{path} cannot use the reserved name {name}.")
        return False
    if name in seen:
        errors.append(f"{path} repeats the {kind} name {name}.")
        return False
    seen.add(name)
    return True


def render_scripts():
    return {"run": _run_script(), "wait": _wait_script(), "running": _running_script()}


def _run_script():
    lines = [
        "const server = ARGS.server;",
        "const command = ARGS.command;",
        'let code = "";',
        "await komodo.execute_server_terminal(",
        "  {",
        "    server: server,",
        '    terminal: "stratvm-" + String(command).replaceAll(" ", "-"),',
        "    command: command,",
        '    init: { command: "bash", recreate: Types.TerminalRecreateMode.Always },',
        "  },",
        "  {",
        "    onLine: (l) => console.log(l),",
        "    onFinish: (c) => { code = String(c); },",
        "  },",
        ");",
        'if (code !== "0") throw new Error(`stratvm exited ${code}`);',
    ]
    return "\n".join(lines) + "\n"


def _wait_script():
    lines = [
        "const server = ARGS.server;",
        "const deadline = Date.now() + 5 * 60 * 1000;",
        'let status = "";',
        "while (Date.now() < deadline) {",
        '  const state = await komodo.read("GetServerState", { server });',
        "  status = state.status;",
        "  if (status === Types.ServerState.Ok) break;",
        "  await new Promise((resolve) => setTimeout(resolve, 2000));",
        "}",
        "if (status !== Types.ServerState.Ok) {",
        "  throw new Error(`${server} did not report Ok`);",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _running_script():
    lines = [
        "const server = ARGS.server;",
        'const state = await komodo.read("GetServerState", { server });',
        "if (state.status !== Types.ServerState.Ok) {",
        "  throw new Error(`${server} is not running`);",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _host_command(vm, verb):
    return f"stratvm guest relay {vm.host} {verb} {vm.name}"


def render_procedures(inventory):
    if not inventory.lab.core_vm:
        return []
    admin = inventory.require_core()
    releases = set(release_names(inventory))
    registry = inventory.lab.registry_vm
    start = f"stratvm-start-{registry}" if registry else ""
    wait = f"stratvm-wait-{registry}" if registry else ""
    rows = []
    for vm in inventory.vms:
        if inventory.is_core(vm):
            continue
        for verb, waits in VM_VERBS:
            if waits:
                rows.append(_followup(admin, vm, verb))
        if vm.name not in releases:
            continue
        for verb, waits in RELEASE_VERBS:
            if waits:
                rows.append(_followup(admin, vm, verb))
    for vm in inventory.vms:
        if inventory.is_core(vm):
            continue
        rows.append(
            {
                "name": f"stratvm-delete-vm-{vm.name}",
                "stages": [
                    _stage("running", [f"stratvm-running-{vm.name}"]),
                    _stage("delete", [f"stratvm-delete-{vm.name}"]),
                ],
            }
        )
    pulls = [f"stratvm-pull-images-{vm.name}" for vm in inventory.vms]
    updates = [f"stratvm-update-containers-{vm.name}" for vm in inventory.vms]
    reports = [f"stratvm-artifacts-{vm.name}" for vm in inventory.vms]
    if inventory.lab.registry_vm:
        for vm in inventory.vms:
            report = f"stratvm-artifacts-{vm.name}"
            rows.append(
                {
                    "name": f"stratvm-check-{vm.name}",
                    "stages": [
                        _stage("registry", [start]),
                        _stage("wait", [wait]),
                        _stage("report", [report]),
                    ],
                }
            )
            rows.append(
                {
                    "name": f"stratvm-apply-{vm.name}",
                    "stages": [
                        _stage("registry", [start]),
                        _stage("wait", [wait]),
                        _stage("pull", [f"stratvm-pull-images-{vm.name}"]),
                        _stage("update", [f"stratvm-update-containers-{vm.name}"]),
                        _stage("report", [report]),
                    ],
                }
            )
    else:
        for vm in inventory.vms:
            rows.append(
                {
                    "name": f"stratvm-apply-{vm.name}",
                    "stages": [
                        _stage("pull", [f"stratvm-pull-images-{vm.name}"]),
                        _stage("update", [f"stratvm-update-containers-{vm.name}"]),
                    ],
                }
            )
    rows.append({"name": "stratvm-pull-images-all", "stages": [_stage("pull", pulls)]})
    rows.append(
        {
            "name": "stratvm-update-containers-all",
            "stages": [
                _stage("pull", procedures=["stratvm-pull-images-all"]),
                _stage("update", updates),
            ],
        }
    )
    if inventory.lab.registry_vm:
        rows.append({"name": "stratvm-artifacts-all", "stages": [_stage("report", reports)]})
        rows.append(
            {
                "name": "stratvm-check-all",
                "stages": [
                    _stage("registry", [start]),
                    _stage("wait", [wait]),
                    _stage("report", reports),
                ],
            }
        )
        rows.append(
            {
                "name": "stratvm-apply-all",
                "stages": [
                    _stage("registry", [start]),
                    _stage("wait", [wait]),
                    _stage("update", procedures=["stratvm-update-containers-all"]),
                    _stage("report", reports),
                ],
            }
        )
        rows.append(
            {
                "name": "stratvm-backup-registry",
                "stages": [
                    _stage("registry", [start]),
                    _stage("wait", [wait]),
                    _stage("backup", ["stratvm-registry-backup"]),
                ],
            }
        )
    else:
        rows.append(
            {
                "name": "stratvm-apply-all",
                "stages": [_stage("update", procedures=["stratvm-update-containers-all"])],
            }
        )
    return rows


def _followup(admin, vm, verb):
    remote = vm.host != admin.host and verb in _SYNC_VERBS
    if remote:
        name = f"stratvm-{verb}-sync-and-wait-{vm.name}"
    else:
        name = f"stratvm-{verb}-and-wait-{vm.name}"
    stages = [_stage("run", [f"stratvm-{verb}-{vm.name}"])]
    if remote:
        stages.append(_stage("sync", [f"stratvm-sync-stacks-{vm.name}"]))
    stages.append(_stage("wait", [f"stratvm-wait-{vm.name}"]))
    return {"name": name, "stages": stages}


def _stage(name, actions=(), procedures=()):
    executions = [
        {
            "enabled": True,
            "execution": {"type": "RunAction", "params": {"action": action}},
        }
        for action in actions
    ]
    executions.extend(
        {
            "enabled": True,
            "execution": {"type": "RunProcedure", "params": {"procedure": procedure}},
        }
        for procedure in procedures
    )
    return {"name": name, "enabled": True, "executions": executions}


def _arguments(server, command=None):
    if command is None:
        return {"server": server}
    return {"server": server, "command": command}


def _run_row(name, server, command):
    return {"name": name, "script": "run", "arguments": _arguments(server, command)}


def _wait_row(name, server):
    return {"name": name, "script": "wait", "arguments": _arguments(server)}


def _running_row(name, server):
    return {"name": name, "script": "running", "arguments": _arguments(server)}
