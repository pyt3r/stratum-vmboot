"""Komodo Actions. Container commands run on the VM. Host commands relay there."""

import json

# Each verb, and whether the action waits until the guest reports Ok.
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


def release_names(inventory):
    """UAT guests on the registry host. Those are the release and refresh actions."""
    host = inventory.vm(inventory.lab.registry_vm).host
    return tuple(vm.name for vm in inventory.vms if vm.role == "uat" and vm.host == host)


def render_actions(inventory):
    admin = inventory.vm(inventory.lab.core_vm)
    releases = set(release_names(inventory))
    rows = []
    for vm in inventory.vms:
        if vm.name == inventory.lab.core_vm:
            continue
        for verb, waits in VM_VERBS:
            rows.append(_host_row(admin, vm, verb, waits))
        if vm.name not in releases:
            continue
        for verb, waits in RELEASE_VERBS:
            rows.append(_host_row(admin, vm, verb, waits))
    for vm in inventory.vms:
        for verb in CONTAINER_VERBS:
            rows.append(_container_row(vm, verb))
    return {"script": render_script(), "actions": rows}


def actions_text(inventory):
    return json.dumps(render_actions(inventory), indent=2, ensure_ascii=False) + "\n"


def render_script():
    lines = [
        "const server = ARGS.server;",
        "const command = ARGS.command;",
        "const wait = ARGS.wait;",
        'let code = "";',
        "await komodo.execute_server_terminal(",
        "  {",
        "    server: server,",
        '    terminal: "vmboot-" + String(command).replaceAll(" ", "-"),',
        "    command: command,",
        '    init: { command: "bash", recreate: Types.TerminalRecreateMode.Always },',
        "  },",
        "  {",
        "    onLine: (l) => console.log(l),",
        "    onFinish: (c) => { code = String(c); },",
        "  },",
        ");",
        'if (code !== "0") throw new Error(`vmboot exited ${code}`);',
        "for (const name of wait) {",
        "  const deadline = Date.now() + 5 * 60 * 1000;",
        '  let status = "";',
        "  while (Date.now() < deadline) {",
        '    const state = await komodo.read("GetServerState", { server: name });',
        "    status = state.status;",
        "    if (status === Types.ServerState.Ok) break;",
        "    await new Promise((resolve) => setTimeout(resolve, 2000));",
        "  }",
        "  if (status !== Types.ServerState.Ok) {",
        "    throw new Error(`${name} did not report Ok`);",
        "  }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _host_command(admin, vm, verb):
    command = f"vmboot guest relay {vm.host} {verb} {vm.name}"
    if vm.host != admin.host and verb in {"create", "update"}:
        command += f" && vmboot guest sync-stacks --server {vm.hostname}"
    return command


def _host_row(admin, vm, verb, waits):
    return {
        "name": f"vmboot-{verb}-{vm.name}",
        "arguments": {
            "server": admin.hostname,
            "command": _host_command(admin, vm, verb),
            "wait": [vm.hostname] if waits else [],
        },
    }


def _container_row(vm, verb):
    return {
        "name": f"vmboot-{verb}-{vm.name}",
        "arguments": {
            "server": vm.hostname,
            "command": f"vmboot guest {verb}",
            "wait": [],
        },
    }
