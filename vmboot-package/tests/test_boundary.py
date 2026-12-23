import re
import zipfile
from pathlib import Path

from vmboot.assets import assemble_guest, bootstrap_sh, common_rb
from vmboot.guest.roles import GuestPaths, discover_guest_paths
from vmboot.inventory import load_inventory
from vmboot.profile import builder_profile, init_lab, render_lab
from vmboot.render import render_vm_env

ROOT = Path(__file__).resolve().parent / "fixtures"
SRC = Path(__file__).resolve().parents[1] / "src" / "vmboot"
FORBIDDEN = (
    "admin-macbook",
    "registry-macbook",
    "dev-macbook",
    "uat-macbook",
    "uat-desktop",
    "stratum/",
    "stratum-platform",
    "stratum-vps",
)


# Tailscale's generated tailnet names, such as tail followed by hex digits.
TAILNET = re.compile(r"\btail[0-9a-f]{4,}\b")


def test_package_names_no_real_tailnet():
    hits = []
    for folder in (SRC, Path(__file__).resolve().parent):
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix != ".pyc":
                hits.extend(
                    f"{path}: {m}" for m in TAILNET.findall(path.read_text("utf-8", "ignore"))
                )
    assert hits == []


def test_builder_ships_no_shared_identity():
    builder = common_rb().read_text().split("def self.builder", 1)[1]
    builder = builder.split("def self.providers", 1)[0]
    assert "config.ssh.insert_key = false" in builder
    assert "rm -f /etc/ssh/ssh_host_*" in builder
    assert "truncate -s 0 /etc/machine-id" in builder
    assert "ExecStart=/usr/bin/ssh-keygen -A" in builder


def test_builder_pulls_only_the_managed_profile(tmp_path):
    init_lab(tmp_path, platform="linux")
    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    assert builder_profile(tmp_path, inventory)["compose_profiles"] == ["managed"]


def test_src_has_no_lab_literals():
    hits = []
    for path in SRC.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix in {".pyc"}:
            continue
        text = path.read_text(errors="ignore")
        for needle in FORBIDDEN:
            if needle in text:
                hits.append(f"{path.relative_to(SRC)}: {needle}")
    assert hits == []


def test_custom_inventory_derives_paths_and_names():
    inventory = load_inventory(ROOT / "custom-inventory.toml")
    lab = inventory.lab
    assert lab.title == "Acme"
    assert lab.box_namespace == "acme"
    assert lab.image_namespace == "acme-lab"
    assert lab.guest.slug == "acme"
    assert lab.guest.work_dir == "/work/acme"
    assert lab.guest.compose_project == "acme-stack"
    assert lab.guest.generated == "/opt/acme-generated"
    assert lab.guest.boxes == "/srv/acme-boxes"
    assert lab.guest.container("images") == "acme-stack-images-1"
    assert lab.box_name("agent") == "acme/agent"
    assert lab.provision_tag == "tag:acme-provisioned"
    widget = next(item for item in inventory.images if item.name == "widget")
    assert widget.refresh is True
    text = render_vm_env(inventory, inventory.vm("work"))
    assert "COMPOSE_PROJECT_NAME=acme-stack" in text
    assert "STRATUM_WORK=/work/acme" in text
    assert "KOMODO_TITLE=Acme" in text
    assert "TS_HOSTNAME=acme-work" in text


def test_common_rb_reads_the_profile():
    common = common_rb().read_text()
    assert "profile.json" in common
    assert "box_url" in common
    assert "natdnshostresolver1" not in common
    assert 'provider "qemu"' in common
    assert 'provider "libvirt"' in common
    assert "discard=unmap" in common
    assert 'lv.graphics_type = "vnc"' in common
    assert 'lv.graphics_ip = "127.0.0.1"' in common
    assert ':discard => "unmap"' in common
    assert "qe.ssh_auto_correct = true" in common
    assert "fstrim -av" in common
    assert "ghcr-token" in common
    assert "/root/.docker" in common
    assert "docker logout ghcr.io" in common
    assert "def self.builder" in common
    assert "STRATUM_BUILD_PARENT_VERSION" in common
    assert "def self.guest_dir" in common
    assert "def self.bootstrap_path" in common
    assert "def self.profile" in common
    assert "\n      end\n" not in common.split("def self.mount_script", 1)[1]
    assert "STRATUM_BOXES" in common
    assert "COMPOSE_PROJECT_NAME" in common
    assert bootstrap_sh().is_file()


def test_init_then_render_has_no_stratum_paths(tmp_path):
    init_lab(tmp_path, platform="darwin")
    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    render_lab(tmp_path, inventory)
    guest = assemble_guest(tmp_path)
    profile = (tmp_path / "vm" / "machines" / "dev" / "profile.json").read_text()
    texts = [
        (tmp_path / "vm" / "inventory.toml").read_text(),
        (guest / "docker-admin" / "compose.yaml").read_text(),
        common_rb().read_text(),
        bootstrap_sh().read_text(),
        profile,
    ]
    joined = "\n".join(texts)
    assert inventory.lab.vmboot_image == "pyt3r/vmboot:latest"
    assert "ghcr.io/pyt3r/stratum-vmboot" not in (tmp_path / "vm" / "inventory.toml").read_text()
    assert inventory.lab.guest.slug == "vmboot"
    assert inventory.lab.guest.work_dir == "/work/vmboot"
    assert inventory.lab.guest.compose_project == "vmboot"
    assert '"work_dir": "/work/vmboot"' in profile
    assert '"generated": "/opt/vmboot-generated"' in profile
    assert "https://pyt3r.github.io/stratum-vmboot/boxes/debian/trixie64.json" in profile
    assert "/opt/stratum-" not in joined
    assert "/srv/stratum-" not in joined
    assert "/work/stratum-platform" not in joined
    assert "stratum-vps" not in joined
    assert "stratum-platform" not in joined
    assert (tmp_path / "vm" / "builder" / "Vagrantfile").is_file()
    assert "Vmboot.configure" in (tmp_path / "vm" / "machines" / "dev" / "Vagrantfile").read_text()


def test_guest_discovers_paths_from_the_working_directory(tmp_path, monkeypatch):
    generated = tmp_path / "opt" / "lab-generated"
    generated.mkdir(parents=True)
    monkeypatch.delenv("VMBOOT_WORK", raising=False)
    monkeypatch.delenv("VMBOOT_GENERATED", raising=False)
    monkeypatch.delenv("VMBOOT_SLUG", raising=False)
    monkeypatch.setattr(
        "vmboot.guest.roles._opt_dir",
        lambda suffix: generated if suffix == "generated" else None,
    )
    monkeypatch.chdir(tmp_path)
    found = discover_guest_paths()
    assert found["work"] == tmp_path
    assert found["generated"] == generated
    assert found["slug"] == "lab"
    paths = GuestPaths()
    assert paths.work == tmp_path
    assert paths.slug == "lab"


def test_wheel_contains_assets(tmp_path):
    import subprocess

    out = tmp_path / "dist"
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out)],
        cwd=SRC.parents[1],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    wheels = list(out.glob("*.whl"))
    assert wheels
    with zipfile.ZipFile(wheels[0]) as archive:
        names = archive.namelist()
    assert any(name.endswith("vmboot/assets/common.rb") for name in names)
    assert any(name.endswith("vmboot/assets/bootstrap.sh") for name in names)
    assert any(name.endswith("vmboot/assets/guest/docker-admin/compose.yaml") for name in names)
    assert any(name.endswith("vmboot/assets/secrets-template/ghcr-token.example") for name in names)
