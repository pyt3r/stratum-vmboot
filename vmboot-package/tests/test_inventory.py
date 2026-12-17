from pathlib import Path

import pytest
from vmboot.errors import VmbootError
from vmboot.inventory import load_inventory
from vmboot.render import render_bootstrap_env, render_vm_env

ROOT = Path(__file__).resolve().parents[2]


def inventory():
    return load_inventory(ROOT / "vm" / "inventory.toml")


def test_vmboot_image_floats_to_latest():
    lab = inventory().lab
    assert lab.vmboot_image.endswith(":latest")
    assert lab.vmboot_registry_image.endswith("/vmboot:latest")
    assert lab.vmboot_source == "registry"
    packages = {item.name: item.path for item in inventory().python}
    assert packages == {
        "stratum-package": "../stratum-apps/stratum-package",
        "vmboot-package": "vmboot-package",
    }
    hello = next(item for item in inventory().images if item.name == "hello")
    assert (hello.context, hello.package) == ("../stratum-apps/web/hello", "stratum-package")
    vmboot = next(item for item in inventory().images if item.name == "vmboot")
    assert (vmboot.context, vmboot.package, vmboot.dockerfile) == (
        "vmboot-package",
        "vmboot-package",
        "Dockerfile.registry",
    )


def test_every_vm_env_names_the_registry():
    inv = inventory()
    seen = set()
    for vm in inv.vms:
        seen.add(vm.role)
        text = render_vm_env(inv, vm)
        assert f"STRATUM_REGISTRY={inv.lab.registry_host}" in text
    assert seen == {"admin", "dev", "uat", "registry"}


def test_admin_env_uses_vm_hostnames():
    inv = inventory()
    text = render_vm_env(inv, inv.vm("admin-macbook"))
    assert "TS_HOSTNAME=stratum-admin-macbook" in text
    assert "TS_TAG=stratum-admin" in text
    assert "KOMODO_HOST=https://stratum-admin-macbook.labnet-01.ts.net" in text
    assert "PERIPHERY_CORE_ADDRESS=ws://127.0.0.1:9120" in text
    assert "RELAY_SSH_MACBOOK=lab@lab-mac" in text
    assert "RELAY_SSH_DESKTOP=desktop" in text
    assert "RELAY_SSH=" not in text
    assert "stratum-dev-macbook" in text
    assert "stratum-uat-macbook" in text
    assert "stratum-uat-desktop" in text


def test_dev_env_dials_admin_on_the_tailnet():
    inv = inventory()
    text = render_vm_env(inv, inv.vm("dev-macbook"))
    assert "STRATUM_ROLE=dev" in text
    assert "PERIPHERY_CORE_ADDRESS=ws://stratum-admin-macbook.labnet-01.ts.net:9120" in text
    assert "KOMODO_HOST" not in text
    assert "RELAY_SSH" not in text


def test_bootstrap_env_carries_the_image():
    inv = inventory()
    registry = render_bootstrap_env(inv, inv.vm("registry-macbook"))
    assert "VMBOOT_SOURCE=ghcr" in registry
    assert "VMBOOT_IMAGE=ghcr.io/pyt3r/stratum-platform/vmboot:latest" in registry
    assert "GHCR_USER=pyt3r" in registry
    dev = render_bootstrap_env(inv, inv.vm("dev-macbook"))
    assert "VMBOOT_SOURCE=registry" in dev
    assert (
        "VMBOOT_IMAGE=stratum-registry-macbook.labnet-01.ts.net/stratum-platform/vmboot:latest"
        in dev
    )


def test_registry_is_a_catalog_and_not_a_stack_server():
    inv = inventory()
    assert inv.lab.registry_vm == "registry-macbook"
    assert inv.lab.registry_host == "stratum-registry-macbook.labnet-01.ts.net"
    assert inv.lab.registry_url == "https://stratum-registry-macbook.labnet-01.ts.net"
    assert inv.lab.boxes_url == "https://stratum-registry-macbook.labnet-01.ts.net/boxes"
    assert inv.lab.pypi_url == "https://stratum-registry-macbook.labnet-01.ts.net/pypi/simple/"
    source, image = inv.lab.vmboot_for(inv.vm("registry-macbook"))
    assert (source, image) == ("ghcr", inv.lab.vmboot_image)
    source, image = inv.lab.vmboot_for(inv.vm("dev-macbook"))
    assert (source, image) == ("registry", inv.lab.vmboot_registry_image)
    assert inv.vm("registry-macbook").role == "registry"
    admin = render_vm_env(inv, inv.vm("admin-macbook"))
    for line in admin.splitlines():
        if line.startswith("KOMODO_STACK_SERVERS="):
            assert "registry" not in line
            assert "stratum-dev-macbook" in line
        if line.startswith("DOZZLE_REMOTE_AGENT="):
            assert "stratum-registry-macbook.labnet-01.ts.net:7007" in line
    guest = render_vm_env(inv, inv.vm("registry-macbook"))
    assert "STRATUM_ROLE=registry" in guest
    assert "ROUTES_FILE=routes-registry.Caddyfile" in guest
    assert "PERIPHERY_CORE_ADDRESS=ws://stratum-admin-macbook.labnet-01.ts.net:9120" in guest


def test_vagrantfiles_follow_the_inventory():
    inv = inventory()
    for vm in inv.vms:
        text = (ROOT / "vm" / "machines" / vm.name / "Vagrantfile").read_text()
        assert f'name: "{vm.name}"' in text
        assert f"sync: :{vm.sync}" in text
    common = (ROOT / "vm" / "shared" / "common.rb").read_text()
    assert 'lab("box")' in common
    assert 'lab("vmboot_image")' in common
    assert "box_url" in common
    assert "/boxes/" in common
    assert "natdnshostresolver1" not in common
    assert 'provider "qemu"' in common
    assert 'provider "libvirt"' in common
    assert "discard=unmap" in common
    assert ':discard => "unmap"' in common
    assert "qe.ssh_auto_correct = true" in common
    assert "fstrim -av" in common
    assert inv.lab.box == "debian/trixie64"
    assert inv.lab.box_version == "13.20260519.1"
    assert "def self.vmboot_for" in common
    assert "def self.builder" in common
    assert "STRATUM_BUILD_PARENT_VERSION" in common
    assert "def self.guest_dir" in common
    assert "def self.bootstrap_path" in common
    assert "def self.vm_field" in common
    dev = inv.vm("dev-macbook")
    assert dev.box == "stratum/agent"
    assert dev.box_version == ""
    uat = inv.vm("uat-macbook")
    assert uat.box == "stratum/agent"
    assert uat.box_version == ""
    desktop = inv.vm("uat-desktop")
    assert desktop.box == "stratum/agent"
    assert desktop.box_version == ""
    assert inv.vm("registry-macbook").box == ""
    assert inv.vm("registry-macbook").box_version == ""
    assert inv.vm("admin-macbook").box_version == ""


def _rewritten(tmp_path, **replacements):
    lines = []
    for line in (ROOT / "vm" / "inventory.toml").read_text().splitlines():
        key = line.split("=", 1)[0].strip()
        if key in replacements:
            value = replacements[key]
            if value is None:
                continue
            line = f'{key} = "{value}"'
        lines.append(line)
    path = tmp_path / "inventory.toml"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_registry_source_requires_the_registry_image(tmp_path):
    path = _rewritten(tmp_path, vmboot_registry_image=None)
    with pytest.raises(VmbootError, match="vmboot_registry_image"):
        load_inventory(path)


def test_ghcr_source_does_not_need_a_registry_image(tmp_path):
    path = _rewritten(tmp_path, vmboot_source="ghcr", vmboot_registry_image=None)
    lab = load_inventory(path).lab
    assert lab.vmboot_source == "ghcr"
    assert lab.vmboot_registry_image == ""
