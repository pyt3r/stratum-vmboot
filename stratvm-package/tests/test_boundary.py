import re
import subprocess
import zipfile
from pathlib import Path

from helpers import FIXTURES
from stratvm.assets import assemble_guest, bootstrap_sh, common_rb
from stratvm.guest.roles import GuestPaths, discover_guest_paths
from stratvm.inventory import load_inventory
from stratvm.profile import builder_profile, init_lab, render_lab
from stratvm.render import render_vm_env

SRC = Path(__file__).resolve().parents[1] / "src" / "stratvm"
FORBIDDEN = (
    "admin-macbook",
    "registry-macbook",
    "dev-macbook",
    "uat-macbook",
    "uat-desktop",
    "stratvm-platform",
    "stratvm-vps",
)
TAILNET = re.compile(r"\btail[0-9a-f]{4,}\b")


def test_package_names_no_real_tailnet():
    hits = []
    for folder in (SRC, Path(__file__).resolve().parent):
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix != ".pyc":
                hits.extend(
                    f"{path}: {match}"
                    for match in TAILNET.findall(path.read_text("utf-8", "ignore"))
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
        if not path.is_file() or path.suffix == ".pyc":
            continue
        text = path.read_text(errors="ignore")
        for needle in FORBIDDEN:
            if needle in text:
                hits.append(f"{path.relative_to(SRC)}: {needle}")

    assert hits == []


def test_custom_inventory_derives_paths_and_names():
    inventory = load_inventory(FIXTURES / "custom-inventory.toml")
    lab = inventory.lab
    widget = next(item for item in inventory.images if item.name == "widget")
    text = render_vm_env(inventory, inventory.vm("work"))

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
    assert widget.refresh is True
    assert "COMPOSE_PROJECT_NAME=acme-stack" in text
    assert "STRATVM_WORK=/work/acme" in text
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
    assert "ghcr" not in common
    assert "stratvm-src" not in common
    assert "/root/.docker" in common
    assert "def self.builder" in common
    assert "STRATVM_BUILD_PARENT_VERSION" in common
    assert "def self.guest_dir" in common
    assert "def self.bootstrap_path" in common
    assert "def self.profile" in common
    assert "\n      end\n" not in common.split("def self.mount_script", 1)[1]
    assert "STRATVM_BOXES" in common
    assert "COMPOSE_PROJECT_NAME" in common
    assert bootstrap_sh().is_file()


def test_init_then_render_has_no_lab_paths(tmp_path):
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

    assert "ghcr.io/pyt3r/stratvm" not in (tmp_path / "vm" / "inventory.toml").read_text()
    assert inventory.lab.guest.slug == "stratvm"
    assert inventory.lab.guest.work_dir == "/work/stratvm"
    assert inventory.lab.guest.compose_project == "stratvm"
    assert '"work_dir": "/work/stratvm"' in profile
    assert '"generated": "/opt/stratvm-generated"' in profile
    assert "https://pyt3r.com/stratvm/boxes/debian/trixie64.json" in profile
    assert "/work/stratvm-platform" not in joined
    assert "stratvm-vps" not in joined
    assert "stratvm-platform" not in joined
    assert (tmp_path / "vm" / "builder" / "Vagrantfile").is_file()
    assert "Stratvm.configure" in (tmp_path / "vm" / "machines" / "dev" / "Vagrantfile").read_text()


def test_guest_discovers_paths_from_the_working_directory(tmp_path, monkeypatch):
    generated = tmp_path / "opt" / "lab-generated"
    generated.mkdir(parents=True)
    monkeypatch.delenv("STRATVM_WORK", raising=False)
    monkeypatch.delenv("STRATVM_GENERATED", raising=False)
    monkeypatch.delenv("STRATVM_SLUG", raising=False)
    monkeypatch.setattr(
        "stratvm.guest.roles._opt_dir",
        lambda suffix: generated if suffix == "generated" else None,
    )
    monkeypatch.chdir(tmp_path)

    found = discover_guest_paths()
    paths = GuestPaths()

    assert found["work"] == tmp_path
    assert found["generated"] == generated
    assert found["slug"] == "lab"
    assert paths.work == tmp_path
    assert paths.slug == "lab"


def test_assemble_guest_lets_the_lab_overlay_win(tmp_path):
    overlay = tmp_path / "vm" / "guest" / "docker-admin"
    overlay.mkdir(parents=True)
    (overlay / "compose.yaml").write_text("name: overlay\n")

    guest = assemble_guest(tmp_path)

    assert (guest / "docker-admin" / "compose.yaml").read_text() == "name: overlay\n"
    assert (guest / "docker-admin" / "Caddyfile").is_file()


def test_wheel_contains_assets(tmp_path):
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
    assert any(name.endswith("stratvm/assets/common.rb") for name in names)
    assert any(name.endswith("stratvm/assets/bootstrap.sh") for name in names)
    assert any(name.endswith("stratvm/assets/guest/docker-admin/compose.yaml") for name in names)
    token = "stratvm/assets/secrets-template/ghcr-token.example"
    assert any(name.endswith(token) for name in names)
