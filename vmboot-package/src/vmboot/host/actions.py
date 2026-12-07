"""Komodo Actions that relay one host command for every VM except Core."""

import json

# Each verb, and whether the action waits until the guest reports Ok.
VM_VERBS = (
    ("create", True),
    ("delete", False),
    ("start", True),
    ("stop", False),
    ("restart", True),
    ("update", True),
    ("update-images", False),
)
RELEASE_VERBS = (
    ("release", True),
    ("refresh", True),
)


def release_names(inventory):
    """UAT guests on the registry host. Those are the release and refresh actions."""
    host = inventory.vm(inventory.lab.registry_vm).host
    return tuple(vm.name for vm in inventory.vms if vm.role == "uat" and vm.host == host)


def render_actions(inventory):
    admin = inventory.vm(inventory.lab.core_vm).hostname
    releases = set(release_names(inventory))
    rows = []
    for vm in inventory.vms:
        if vm.name == inventory.lab.core_vm:
            continue
        for verb, waits in VM_VERBS:
            rows.append(_row(verb, vm, waits))
        if vm.name not in releases:
            continue
        for verb, waits in RELEASE_VERBS:
            rows.append(_row(verb, vm, waits))
    return {"script": render_script(admin), "actions": rows}


def actions_text(inventory):
    return json.dumps(render_actions(inventory), indent=2, ensure_ascii=False) + "\n"


def render_script(server):
    lines = [
        "const command = ARGS.command;",
        "const wait = ARGS.wait;",
        'let code = "";',
        "await komodo.execute_server_terminal(",
        "  {",
        f'    server: "{server}",',
        '    terminal: "vmboot-" + String(command).replaceAll(" ", "-"),',
        '    command: "vmboot guest relay " + command,',
        '    init: { command: "bash", recreate: Types.TerminalRecreateMode.Always },',
        "  },",
        "  {",
        "    onLine: (l) => console.log(l),",
        "    onFinish: (c) => { code = String(c); },",
        "  },",
        ");",
        'if (code !== "0") throw new Error(`vmboot exited ${code}`);',
        "for (const server of wait) {",
        "  const deadline = Date.now() + 5 * 60 * 1000;",
        '  let status = "";',
        "  while (Date.now() < deadline) {",
        '    const state = await komodo.read("GetServerState", { server });',
        "    status = state.status;",
        "    if (status === Types.ServerState.Ok) break;",
        "    await new Promise((resolve) => setTimeout(resolve, 2000));",
        "  }",
        "  if (status !== Types.ServerState.Ok) {",
        "    throw new Error(`${server} did not report Ok`);",
        "  }",
        "}",
    ]
    return "\n".join(lines) + "\n"


def _row(verb, vm, waits):
    return {
        "name": f"vmboot-{verb}-{vm.name}",
        "arguments": {
            "command": f"{verb} {vm.name}",
            "wait": [vm.hostname] if waits else [],
        },
    }
