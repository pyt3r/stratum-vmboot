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
    for vm in inventory.vms:
        rows.append(_artifacts_row(admin, vm))
    rows.append(
        {
            "name": "vmboot-artifacts-all",
            "arguments": _arguments([admin.hostname], "vmboot guest artifacts", []),
        }
    )
    rows.append(
        {
            "name": "vmboot-update-containers-all",
            "arguments": _arguments(
                [vm.hostname for vm in inventory.vms],
                "vmboot guest update-containers",
                [],
                skip_down=True,
            ),
        }
    )
    return {
        "script": render_script(),
        "actions": rows,
        "procedures": render_procedures(inventory),
    }


def actions_text(inventory):
    return json.dumps(render_actions(inventory), indent=2, ensure_ascii=False) + "\n"


def render_script():
    lines = [
        "const servers = ARGS.servers;",
        "const command = ARGS.command;",
        "const wait = ARGS.wait;",
        "const skipDown = ARGS.skip_down;",
        "for (const server of servers) {",
        "  if (skipDown) {",
        '    const state = await komodo.read("GetServerState", { server });',
        "    if (state.status !== Types.ServerState.Ok) continue;",
        "  }",
        '  let code = "";',
        "  await komodo.execute_server_terminal(",
        "    {",
        "      server: server,",
        '      terminal: "vmboot-" + String(command).replaceAll(" ", "-"),',
        "      command: command,",
        '      init: { command: "bash", recreate: Types.TerminalRecreateMode.Always },',
        "    },",
        "    {",
        "      onLine: (l) => console.log(l),",
        "      onFinish: (c) => { code = String(c); },",
        "    },",
        "  );",
        '  if (code !== "0") throw new Error(`vmboot exited ${code}`);',
        "}",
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


def render_procedures(inventory):
    start = f"vmboot-start-{inventory.lab.registry_vm}"
    rows = []
    for vm in inventory.vms:
        report = f"vmboot-artifacts-{vm.name}"
        rows.append(
            {
                "name": f"vmboot-check-{vm.name}",
                "stages": [
                    _stage("registry", [start]),
                    _stage("report", [report]),
                ],
            }
        )
        rows.append(
            {
                "name": f"vmboot-apply-{vm.name}",
                "stages": [
                    _stage("registry", [start]),
                    _stage("update", [f"vmboot-update-containers-{vm.name}"]),
                    _stage("report", [report]),
                ],
            }
        )
    rows.append(
        {
            "name": "vmboot-check-all",
            "stages": [
                _stage("registry", [start]),
                _stage("report", ["vmboot-artifacts-all"]),
            ],
        }
    )
    rows.append(
        {
            "name": "vmboot-apply-all",
            "stages": [
                _stage("registry", [start]),
                _stage("update", ["vmboot-update-containers-all"]),
                _stage("report", ["vmboot-artifacts-all"]),
            ],
        }
    )
    return rows


def _stage(name, actions):
    return {
        "name": name,
        "enabled": True,
        "executions": [
            {
                "enabled": True,
                "execution": {"type": "RunAction", "params": {"action": action}},
            }
            for action in actions
        ],
    }


def _arguments(servers, command, wait, *, skip_down=False):
    return {
        "servers": list(servers),
        "command": command,
        "wait": list(wait),
        "skip_down": skip_down,
    }


def _host_row(admin, vm, verb, waits):
    return {
        "name": f"vmboot-{verb}-{vm.name}",
        "arguments": _arguments(
            [admin.hostname],
            _host_command(admin, vm, verb),
            [vm.hostname] if waits else [],
        ),
    }


def _container_row(vm, verb):
    return {
        "name": f"vmboot-{verb}-{vm.name}",
        "arguments": _arguments([vm.hostname], f"vmboot guest {verb}", []),
    }


def _artifacts_row(admin, vm):
    return {
        "name": f"vmboot-artifacts-{vm.name}",
        "arguments": _arguments(
            [admin.hostname],
            f"vmboot guest artifacts --vm {vm.name}",
            [],
        ),
    }
