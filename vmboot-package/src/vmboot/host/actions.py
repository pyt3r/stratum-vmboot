"""IDE tasks and Komodo Actions that run the same host command."""

import json
from dataclasses import dataclass

from vmboot.host.ops import ordered


@dataclass(frozen=True)
class ActionEntry:
    label: str
    name: str
    args: tuple
    kind: str
    scope: str
    target: str
    wait: tuple = ()
    komodo: bool = True


def action_entries(inventory):
    core = inventory.vm(inventory.lab.core_vm)
    rows = []
    for vm in inventory.vms:
        rows.extend(_vm_entries(vm, core))
    for group in ("macbook", "desktop"):
        if group not in inventory.hosts or not inventory.group(group):
            continue
        rows.extend(_group_entries(inventory, group, core))
    return rows


def indexed_actions(inventory):
    per_vm = {}
    per_group = {}
    for entry in action_entries(inventory):
        if entry.scope == "vm":
            per_vm.setdefault(entry.target, {})[entry.kind] = entry
        else:
            per_group.setdefault(entry.target, {})[entry.kind] = entry
    return per_vm, per_group


def render_actions(inventory):
    admin = inventory.vm(inventory.lab.core_vm).hostname
    rows = []
    for entry in action_entries(inventory):
        if not entry.komodo:
            continue
        rows.append({"name": entry.name, "file_contents": render_script(entry, admin)})
    return rows


def actions_text(inventory):
    return json.dumps(render_actions(inventory), indent=2, ensure_ascii=False) + "\n"


def render_script(entry, server):
    command = "vmboot guest relay " + " ".join(entry.args)
    lines = [
        'let code = "";',
        "await komodo.execute_server_terminal(",
        "  {",
        f'    server: "{server}",',
        f'    terminal: "vmboot-{entry.name}",',
        f'    command: "{command}",',
        '    init: { command: "bash", recreate: Types.TerminalRecreateMode.Always },',
        "  },",
        "  {",
        "    onLine: (l) => console.log(l),",
        "    onFinish: (c) => { code = String(c); },",
        "  },",
        ");",
        'if (code !== "0") throw new Error(`vmboot exited ${code}`);',
    ]
    if entry.wait:
        names = ", ".join(f'"{item}"' for item in entry.wait)
        lines.extend(
            [
                f"for (const server of [{names}]) {{",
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
        )
    return "\n".join(lines) + "\n"


def _vm_entries(vm, core):
    keeps_core = vm.name != core.name
    return [
        ActionEntry(
            f"Start VM {vm.name}",
            f"start-{vm.name}",
            ("start", vm.name),
            "start",
            "vm",
            vm.name,
            (vm.hostname,),
            keeps_core,
        ),
        ActionEntry(
            f"Stop VM {vm.name}",
            f"stop-{vm.name}",
            ("stop", vm.name),
            "stop",
            "vm",
            vm.name,
            (),
            keeps_core,
        ),
        ActionEntry(
            f"Restart VM {vm.name}",
            f"restart-{vm.name}",
            ("restart", vm.name),
            "restart",
            "vm",
            vm.name,
            (vm.hostname,),
            keeps_core,
        ),
        ActionEntry(
            f"Update Images {vm.name}",
            f"update-images-{vm.name}",
            ("update-images", vm.name),
            "update-images",
            "vm",
            vm.name,
        ),
    ]


def _group_entries(inventory, group, core):
    vms = inventory.group(group)
    hosts_core = any(vm.name == core.name for vm in vms)
    wait = tuple(vm.hostname for vm in ordered(vms, "start"))
    return [
        ActionEntry(
            f"Start All {group}",
            f"start-all-{group}",
            ("start", "--group", group),
            "start",
            "group",
            group,
            wait,
            True,
        ),
        ActionEntry(
            f"Stop All {group}",
            f"stop-all-{group}",
            ("stop", "--group", group),
            "stop",
            "group",
            group,
            (),
            not hosts_core,
        ),
        ActionEntry(
            f"Restart All {group}",
            f"restart-all-{group}",
            ("restart", "--group", group),
            "restart",
            "group",
            group,
            wait,
            not hosts_core,
        ),
        ActionEntry(
            f"Update Images All {group}",
            f"update-images-all-{group}",
            ("update-images", "--group", group),
            "update-images",
            "group",
            group,
        ),
    ]
