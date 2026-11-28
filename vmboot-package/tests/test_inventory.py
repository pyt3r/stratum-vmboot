import tomllib
from pathlib import Path

from vmboot.inventory import load_inventory
from vmboot.render import render_bootstrap_env, render_vm_env

ROOT = Path(__file__).resolve().parents[2]


def inventory():
    return load_inventory(ROOT / "vm" / "inventory.toml")


def test_image_tag_matches_package_version():
    pyproject = tomllib.loads((ROOT / "vmboot-package" / "pyproject.toml").read_text())
    version = pyproject["project"]["version"]
    lab = inventory().lab
    assert lab.vmboot_image.endswith(f":{version}")
    assert lab.vmboot_source == "ghcr"


def test_admin_env_uses_vm_hostnames():
    inv = inventory()
    text = render_vm_env(inv, inv.vm("admin-macbook"))
    assert "TS_HOSTNAME=stratum-admin-macbook" in text
    assert "TS_TAG=stratum-admin" in text
    assert "KOMODO_HOST=https://stratum-admin-macbook.labnet-01.ts.net" in text
    assert "PERIPHERY_CORE_ADDRESS=ws://127.0.0.1:9120" in text
    assert "stratum-dev-macbook" in text
    assert "stratum-uat-macbook" in text
    assert "stratum-uat-desktop" in text


def test_dev_env_dials_admin_on_the_tailnet():
    inv = inventory()
    text = render_vm_env(inv, inv.vm("dev-macbook"))
    assert "STRATUM_ROLE=dev" in text
    assert "PERIPHERY_CORE_ADDRESS=ws://stratum-admin-macbook.labnet-01.ts.net:9120" in text
    assert "KOMODO_HOST" not in text


def test_bootstrap_env_carries_the_image():
    text = render_bootstrap_env(inventory())
    assert "VMBOOT_SOURCE=ghcr" in text
    assert "VMBOOT_IMAGE=ghcr.io/pyt3r/stratum-platform/vmboot:0.1.2" in text
    assert "GHCR_USER=pyt3r" in text


def test_registry_is_a_catalog_and_not_a_stack_server():
    inv = inventory()
    assert inv.lab.registry_vm == "registry-macbook"
    assert inv.lab.registry_url == "https://stratum-registry-macbook.labnet-01.ts.net"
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
    assert "def self.builder" in common
    assert "STRATUM_BUILD_PARENT_VERSION" in common
    assert "def self.guest_dir" in common
    assert "def self.bootstrap_path" in common
    assert "def self.vm_field" in common
    dev = inv.vm("dev-macbook")
    assert dev.box == "stratum/dev-macbook"
    assert dev.box_version == ""
    uat = inv.vm("uat-macbook")
    assert uat.box == "stratum/uat-macbook"
    assert uat.box_version == "2026.1128.1"
    desktop = inv.vm("uat-desktop")
    assert desktop.box == "stratum/uat-desktop"
    assert desktop.box_version == "2026.1128.1"
    assert inv.vm("registry-macbook").box == ""
    assert inv.vm("registry-macbook").box_version == ""
    assert inv.vm("admin-macbook").box_version == ""
