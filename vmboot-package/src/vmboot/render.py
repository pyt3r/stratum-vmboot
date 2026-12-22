"""Rendered guest env. vm.env is not hand-edited."""

from vmboot.envfile import dump
from vmboot.inventory import machine_dir


def render_vm_env(inventory, vm):
    tailnet = inventory.lab.tailnet
    core = inventory.vm(inventory.lab.core_vm)
    values = {
        "STRATUM_ROLE": vm.role,
        "STRATUM_VM": vm.name,
        "TS_HOSTNAME": vm.hostname,
        "TS_TAG": vm.tag,
        "TS_TAILNET": tailnet,
        "STRATUM_REGISTRY": inventory.lab.registry_host,
    }
    for image in inventory.images:
        key = "STRATUM_IMAGE_" + image.name.upper().replace("-", "_")
        values[key] = inventory.lab.image_ref(image)
    if vm.role == "admin":
        others = [item for item in inventory.vms if item.role != "admin"]
        stack_servers = [item for item in others if item.role != "registry"]
        values["PERIPHERY_CORE_ADDRESS"] = "ws://127.0.0.1:9120"
        values["KOMODO_DATABASE_USERNAME"] = "admin"
        values["KOMODO_INIT_ADMIN_USERNAME"] = "admin"
        values["KOMODO_FIRST_SERVER_NAME"] = vm.hostname
        values["KOMODO_HOST"] = f"https://{vm.hostname}.{tailnet}.ts.net"
        values["KOMODO_STACK_SERVERS"] = ",".join(item.hostname for item in stack_servers)
        values["DOZZLE_REMOTE_AGENT"] = ",".join(
            f"{item.hostname}.{tailnet}.ts.net:7007" for item in others
        )
        for host in inventory.hosts.values():
            if host.relay:
                values["RELAY_SSH_" + host.name.upper().replace("-", "_")] = host.relay
    else:
        values["PERIPHERY_CORE_ADDRESS"] = f"ws://{core.hostname}.{tailnet}.ts.net:9120"
    if vm.role == "registry":
        values["ROUTES_FILE"] = "routes-registry.Caddyfile"
    return dump(values)


def render_bootstrap_env(inventory, vm):
    source, image = inventory.lab.vmboot_for(vm)
    return dump(
        {
            "VMBOOT_SOURCE": source,
            "VMBOOT_IMAGE": image,
            "GHCR_DOMAIN": inventory.lab.ghcr_domain,
            "GHCR_USER": inventory.lab.ghcr_user,
        }
    )


def write_generated(root, inventory, vm):
    dest = machine_dir(root, vm.name) / ".generated"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "vm.env").write_text(render_vm_env(inventory, vm))
    (dest / "bootstrap.env").write_text(render_bootstrap_env(inventory, vm))
    return dest
