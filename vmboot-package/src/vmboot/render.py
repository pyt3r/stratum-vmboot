"""Rendered guest env. vm.env is not hand-edited."""

from vmboot.envfile import dump
from vmboot.inventory import machine_dir


def render_vm_env(inventory, vm):
    tailnet = inventory.lab.tailnet
    guest = inventory.lab.guest
    values = {
        "STRATUM_ROLE": vm.role,
        "STRATUM_VM": vm.name,
        "TS_HOSTNAME": vm.hostname,
        "TS_TAG": vm.tag,
        "TS_TAILNET": tailnet,
        "COMPOSE_PROJECT_NAME": guest.compose_project,
        "KOMODO_TITLE": inventory.lab.title,
        "STRATUM_WORK": guest.work_dir,
        "STRATUM_BOXES": guest.boxes,
        "STRATUM_PACKAGES": guest.packages,
        "STRATUM_IMAGES": guest.images,
        "STRATUM_PREFIX": inventory.lab.name_prefix,
    }
    if inventory.lab.registry_vm:
        values["STRATUM_REGISTRY"] = inventory.lab.registry_host
    for image in inventory.images:
        key = "STRATUM_IMAGE_" + image.name.upper().replace("-", "_")
        values[key] = inventory.lab.image_ref(image)
    values["STRATUM_PROFILES"] = ",".join(inventory.guest_profiles(vm))
    if inventory.is_core(vm):
        others = [item for item in inventory.vms if not inventory.is_core(item)]
        stack_servers = [item for item in others if not inventory.is_registry(item)]
        if not stack_servers:
            stack_servers = [vm]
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
    elif inventory.lab.core_vm:
        core = inventory.vm(inventory.lab.core_vm)
        values["PERIPHERY_CORE_ADDRESS"] = f"ws://{core.hostname}.{tailnet}.ts.net:9120"
    if inventory.is_registry(vm):
        values["ROUTES_FILE"] = "routes-registry.Caddyfile"
    return dump(values)


def render_bootstrap_env(inventory, vm):
    source, image = inventory.lab.vmboot_for(vm)
    guest = inventory.lab.guest
    return dump(
        {
            "VMBOOT_SOURCE": source,
            "VMBOOT_IMAGE": image,
            "VMBOOT_FALLBACK_IMAGE": inventory.lab.vmboot_fallback(vm),
            "GHCR_DOMAIN": inventory.lab.ghcr_domain,
            "GHCR_USER": inventory.lab.ghcr_user,
            "VMBOOT_WORK": guest.work_dir,
            "VMBOOT_GENERATED": guest.generated,
            "VMBOOT_SECRETS": guest.secrets,
            "VMBOOT_OVERLAY": guest.overlay,
            "VMBOOT_GHCR_TOKEN": guest.ghcr_token,
            "VMBOOT_SLUG": guest.slug,
            "COMPOSE_PROJECT_NAME": guest.compose_project,
        }
    )


def write_generated(root, inventory, vm):
    dest = machine_dir(root, vm.name) / ".generated"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "vm.env").write_text(render_vm_env(inventory, vm))
    (dest / "bootstrap.env").write_text(render_bootstrap_env(inventory, vm))
    return dest
