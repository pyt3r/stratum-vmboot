"""Generated Vagrant profiles. Vagrant reads profile.json, not the inventory."""

import json
import sys
from pathlib import Path

from vmboot.errors import VmbootError
from vmboot.inventory import find_root, load_inventory, machine_dir
from vmboot.render import write_generated

VAGRANTFILE = """require_relative "../../shared/common"

Vagrant.configure("2") do |config|
  Stratum.configure(config)
end
"""

BUILDER_VAGRANTFILE = """require_relative "../shared/common"

Vagrant.configure("2") do |config|
  Stratum.builder(config)
end
"""

STARTER = """# Lab inventory. vmboot host renders vm/machines/<name>/ from this file.
# Tailscale hostnames are {prefix}-<vm>. Tags stay one per role.
# A VM with no box_version floats to the latest catalog version.

[lab]
tailnet = "replace-with-tailnet"
vmboot_image = "ghcr.io/pyt3r/stratum-vmboot/vmboot:latest"
vmboot_source = "ghcr"
image_source = "ghcr"
box = "debian/trixie64"
box_version = "13.20260519.1"
ghcr_domain = "ghcr.io"
ghcr_user = "replace-with-github-user"
name_prefix = "{prefix}"
ghcr_token = "secrets/ghcr-token"

[hosts.{host}]
platform = "{platform}"

[[vms]]
name = "{vm}"
role = "dev"
host = "{host}"
order = 10
sync = "copy"
cpus = 2
memory = 2048
"""


def _box_settings(inventory, vm):
    box = vm.box or inventory.lab.box
    pinned = vm.box_version
    if pinned:
        version = pinned
        check = False
    elif box == inventory.lab.box:
        version = inventory.lab.box_version
        check = False
    else:
        version = ""
        check = True
    url = ""
    if inventory.lab.registry_vm and vm.name != inventory.lab.registry_vm:
        url = f"{inventory.lab.boxes_url}/{box}/catalog.json"
    return box, version, check, url


def machine_profile(root, inventory, vm):
    root = Path(root)
    box, version, check, url = _box_settings(inventory, vm)
    source, image = inventory.lab.vmboot_for(vm)
    generated = machine_dir(root, vm.name) / ".generated"
    overlay = machine_dir(root, vm.name) / "overlay"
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
        "guest_dir": str((root / "vm" / "guest").resolve()),
        "generated_dir": str(generated.resolve()),
        "secrets_dir": str(vm.secret_dir(root).resolve()),
        "overlay_dir": str(overlay.resolve()),
        "bootstrap_path": str((root / "vm" / "shared" / "bootstrap.sh").resolve()),
        "ghcr_token": str(inventory.lab.token_path(root).resolve()),
        "vmboot_src": str((root.parent / "stratum-vmboot" / "vmboot-package").resolve()),
        "bootstrap": {
            "VMBOOT_SOURCE": source,
            "VMBOOT_IMAGE": image,
            "GHCR_DOMAIN": inventory.lab.ghcr_domain,
            "GHCR_USER": inventory.lab.ghcr_user,
        },
    }


def builder_profile(root, inventory):
    root = Path(root)
    source, image = inventory.lab.vmboot_for(_BuilderVm())
    parent_url = ""
    return {
        "name": "builder",
        "guest_dir": str((root / "vm" / "guest").resolve()),
        "bootstrap_path": str((root / "vm" / "shared" / "bootstrap.sh").resolve()),
        "ghcr_token": str(inventory.lab.token_path(root).resolve()),
        "vmboot_src": str((root.parent / "stratum-vmboot" / "vmboot-package").resolve()),
        "box_url_prefix": inventory.lab.boxes_url,
        "parent_url": parent_url,
        "bootstrap": {
            "VMBOOT_SOURCE": source,
            "VMBOOT_IMAGE": image,
            "GHCR_DOMAIN": inventory.lab.ghcr_domain,
            "GHCR_USER": inventory.lab.ghcr_user,
        },
        "compose_profiles": ["hub", "registry", "managed"],
    }


class _BuilderVm:
    name = "builder"


def _write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def write_machine(root, inventory, vm):
    dest = machine_dir(root, vm.name)
    dest.mkdir(parents=True, exist_ok=True)
    write_generated(root, inventory, vm)
    _write_json(dest / "profile.json", machine_profile(root, inventory, vm))
    vagrantfile = dest / "Vagrantfile"
    if not vagrantfile.is_file() or vagrantfile.read_text() != VAGRANTFILE:
        vagrantfile.write_text(VAGRANTFILE)
    return dest


def write_builder(root, inventory):
    dest = Path(root) / "vm" / "builder"
    dest.mkdir(parents=True, exist_ok=True)
    _write_json(dest / "profile.json", builder_profile(root, inventory))
    vagrantfile = dest / "Vagrantfile"
    if not vagrantfile.is_file():
        vagrantfile.write_text(BUILDER_VAGRANTFILE)
    return dest


def render_lab(root, inventory=None):
    root = Path(root)
    inventory = inventory or load_inventory(root / "vm" / "inventory.toml")
    for vm in inventory.vms:
        write_machine(root, inventory, vm)
    write_builder(root, inventory)
    from vmboot.host.tasks import write_tasks

    write_tasks(root, inventory)
    return 0


def init_lab(root=None, *, platform=None, host="local", vm="dev"):
    root = Path(root or Path.cwd())
    path = root / "vm" / "inventory.toml"
    if path.exists():
        raise VmbootError(f"{path} already exists.")
    platform = platform or sys.platform
    if platform == "darwin":
        host_platform = "darwin"
    elif str(platform).startswith("linux"):
        host_platform = "linux"
    else:
        host_platform = platform
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(STARTER.format(prefix="stratum", host=host, platform=host_platform, vm=vm))
    (root / "vm" / "machines" / vm).mkdir(parents=True, exist_ok=True)
    (root / "vm" / "builder").mkdir(parents=True, exist_ok=True)
    return path


def render_from_cwd():
    root = find_root()
    return render_lab(root)
