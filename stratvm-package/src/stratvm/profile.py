"""Generated Vagrant profiles. Vagrant reads profile.json, not the inventory."""

import json
import urllib.error
import urllib.request
from pathlib import Path

from stratvm.assets import assemble_guest, bootstrap_sh, common_rb
from stratvm.errors import StratvmError
from stratvm.inventory import (
    DEFAULT_PREFIX,
    find_root,
    load_inventory,
    machine_dir,
    parse_inventory,
)
from stratvm.render import write_generated
from stratvm.schema import AUTO_PLATFORM, DEFAULT_HOST, TAILNET_PLACEHOLDER

VAGRANTFILE = """require {common}

Vagrant.configure("2") do |config|
  Stratvm.configure(config)
end
"""

BUILDER_VAGRANTFILE = """require {common}

Vagrant.configure("2") do |config|
  Stratvm.builder(config)
end
"""

STARTER = """# Tailscale hostname is {prefix}-{vm}. The tag is tag:{prefix}-{vm}.
schema_version = 2

[lab]
title = "{title}"
{core}
[tailscale]
tailnet = "{tailnet}"
{hosts}
[[vms]]
name = "{vm}"
"""


def catalog_reachable(url, probe=None):
    if not url:
        return False
    if probe is not None:
        try:
            return int(probe(url) or 0) == 200
        except (TypeError, ValueError, OSError):
            return False
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _registry_fallback_url(inventory, vm):
    box = vm.box or inventory.lab.box
    if inventory.lab.registry_vm and vm.name != inventory.lab.registry_vm:
        return inventory.lab.registry_catalog_url(box)
    if box == inventory.lab.box and inventory.lab.box_url:
        return inventory.lab.box_url
    return ""


def preferred_catalog_url(inventory, vm):
    box = vm.box or inventory.lab.box
    public = inventory.lab.public_catalog_url(box)
    if public:
        return public
    return _registry_fallback_url(inventory, vm)


def resolved_catalog_url(inventory, vm, probe=None):
    """Public catalog when it answers, otherwise the registry catalog."""
    box = vm.box or inventory.lab.box
    public = inventory.lab.public_catalog_url(box)
    if public and catalog_reachable(public, probe):
        return public
    fallback = _registry_fallback_url(inventory, vm)
    if fallback:
        return fallback
    return preferred_catalog_url(inventory, vm)


def public_catalog_up(inventory, box, probe=None):
    url = inventory.lab.public_catalog_url(box)
    return bool(url) and catalog_reachable(url, probe)


def _box_settings(inventory, vm, probe=None):
    box, version = inventory.box_pin(vm)
    check = inventory.box_floats(vm)
    if probe is None:
        url = preferred_catalog_url(inventory, vm)
    else:
        url = resolved_catalog_url(inventory, vm, probe)
    if not url and box == inventory.lab.box and inventory.lab.box_url:
        url = inventory.lab.box_url
    return box, version, check, url


def _guest_profile(inventory):
    guest = inventory.lab.guest
    return {
        "slug": guest.slug,
        "work_dir": guest.work_dir,
        "compose_project": guest.compose_project,
        "generated": guest.generated,
        "secrets": guest.secrets,
        "overlay": guest.overlay,
        "ghcr_token": guest.ghcr_token,
        "boxes": guest.boxes,
        "packages": guest.packages,
        "images": guest.images,
        "title": inventory.lab.title,
    }


def _bootstrap_values(inventory, vm):
    source, image = inventory.lab.stratvm_for(vm)
    guest = inventory.lab.guest
    return {
        "STRATVM_SOURCE": source,
        "STRATVM_IMAGE": image,
        "STRATVM_FALLBACK_IMAGE": inventory.lab.stratvm_fallback(vm),
        "GHCR_DOMAIN": inventory.lab.ghcr_domain,
        "GHCR_USER": inventory.lab.ghcr_user,
        "STRATVM_WORK": guest.work_dir,
        "STRATVM_GENERATED": guest.generated,
        "STRATVM_SECRETS": guest.secrets,
        "STRATVM_OVERLAY": guest.overlay,
        "STRATVM_GHCR_TOKEN": guest.ghcr_token,
        "STRATVM_SLUG": guest.slug,
        "COMPOSE_PROJECT_NAME": guest.compose_project,
    }


def machine_profile(root, inventory, vm, probe=None):
    root = Path(root)
    box, version, check, url = _box_settings(inventory, vm, probe)
    generated = machine_dir(root, vm.name) / ".generated"
    overlay = machine_dir(root, vm.name) / "overlay"
    guest_dir = assemble_guest(root)
    return {
        "name": vm.name,
        "hostname": vm.name,
        "sync": vm.sync,
        "cpus": vm.cpus,
        "memory": vm.memory,
        "box": box,
        "box_version": version,
        "box_check_update": check,
        "box_url": url,
        "guest_dir": str(guest_dir.resolve()),
        "generated_dir": str(generated.resolve()),
        "secrets_dir": str(vm.secret_dir(root).resolve()),
        "overlay_dir": str(overlay.resolve()),
        "bootstrap_path": str(bootstrap_sh().resolve()),
        "common_rb": str(common_rb().resolve()),
        "ghcr_token": str(inventory.lab.token_path(root).resolve()),
        "stratvm_src": str(inventory.stratvm_src(root).resolve()),
        "name_prefix": inventory.lab.name_prefix,
        "guest": _guest_profile(inventory),
        "bootstrap": _bootstrap_values(inventory, vm),
    }


def builder_profile(root, inventory):
    root = Path(root)
    guest_dir = assemble_guest(root)
    return {
        "name": "builder",
        "guest_dir": str(guest_dir.resolve()),
        "bootstrap_path": str(bootstrap_sh().resolve()),
        "common_rb": str(common_rb().resolve()),
        "ghcr_token": str(inventory.lab.token_path(root).resolve()),
        "stratvm_src": str(inventory.stratvm_src(root).resolve()),
        "box_url_prefix": inventory.lab.public_boxes or inventory.lab.boxes_url,
        "parent_url": "",
        "name_prefix": inventory.lab.name_prefix,
        "guest": _guest_profile(inventory),
        "bootstrap": _bootstrap_values(inventory, _BuilderVm()),
        "compose_profiles": ["managed"],
    }


class _BuilderVm:
    name = "builder"


def _write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def _vagrantfile(template):
    common = json.dumps(str(common_rb().resolve()))
    return template.format(common=common)


def write_machine(root, inventory, vm, probe=None):
    dest = machine_dir(root, vm.name)
    dest.mkdir(parents=True, exist_ok=True)
    write_generated(root, inventory, vm)
    _write_json(dest / "profile.json", machine_profile(root, inventory, vm, probe))
    vagrantfile = dest / "Vagrantfile"
    text = _vagrantfile(VAGRANTFILE)
    if not vagrantfile.is_file() or vagrantfile.read_text() != text:
        vagrantfile.write_text(text)
    return dest


def write_builder(root, inventory):
    dest = Path(root) / "vm" / "builder"
    dest.mkdir(parents=True, exist_ok=True)
    _write_json(dest / "profile.json", builder_profile(root, inventory))
    vagrantfile = dest / "Vagrantfile"
    text = _vagrantfile(BUILDER_VAGRANTFILE)
    if not vagrantfile.is_file() or vagrantfile.read_text() != text:
        vagrantfile.write_text(text)
    return dest


def render_lab(root, inventory=None, probe=None):
    root = Path(root)
    inventory = inventory or load_inventory(root / "vm" / "inventory.toml")
    from stratvm.host.tasks import write_tasks

    write_tasks(root, inventory)
    assemble_guest(root)
    for vm in inventory.vms:
        write_machine(root, inventory, vm, probe)
    write_builder(root, inventory)
    return 0


def init_lab(
    root=None,
    *,
    platform=None,
    host=None,
    vm="dev",
    tailnet=None,
    core=False,
):
    root = Path(root or Path.cwd())
    path = root / "vm" / "inventory.toml"
    if path.exists():
        raise StratvmError(f"{path} already exists.")
    hosts = ""
    if platform or host:
        host_platform = platform or AUTO_PLATFORM
        if host_platform.startswith("linux"):
            host_platform = "linux"
        hosts = f'\n[hosts.{host or DEFAULT_HOST}]\nplatform = "{host_platform}"\n'
    text = STARTER.format(
        prefix=DEFAULT_PREFIX,
        title=DEFAULT_PREFIX,
        vm=vm,
        tailnet=tailnet or TAILNET_PLACEHOLDER,
        core=f'core_vm = "{vm}"\n' if core else "",
        hosts=hosts,
    )
    # Refuse flags that would write an inventory no command can load.
    parse_inventory(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    (root / "vm" / "machines" / vm).mkdir(parents=True, exist_ok=True)
    (root / "vm" / "builder").mkdir(parents=True, exist_ok=True)
    (root / "vm" / "guest").mkdir(parents=True, exist_ok=True)
    return path


def render_from_cwd():
    root = find_root()
    return render_lab(root)
