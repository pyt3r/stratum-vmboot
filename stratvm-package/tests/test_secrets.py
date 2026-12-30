import shutil

import pytest
from helpers import copy_tree, write_file
from stratvm.envfile import load
from stratvm.inventory import load_inventory
from stratvm.secrets import TOKEN_PLACEHOLDER, has_token, prepare, seed


def inventory_for(root):
    return load_inventory(root / "vm" / "inventory.toml")


def test_prepare_seeds_missing_files_without_overwriting(lab_root):
    inventory = inventory_for(lab_root)

    prepare(lab_root, inventory)

    tail = lab_root / "secrets" / "vms" / "uat-linux" / "tailscale.env"
    komodo = lab_root / "secrets" / "vms" / "admin" / "komodo.env"
    token = lab_root / "secrets" / "ghcr-token"
    values = load(komodo)
    assert tail.is_file()
    assert tail.stat().st_mode & 0o777 == 0o600
    assert komodo.parent.stat().st_mode & 0o777 == 0o700
    assert token.read_text().strip() == TOKEN_PLACEHOLDER
    assert token.stat().st_mode & 0o777 == 0o600
    assert len(values["KOMODO_DATABASE_PASSWORD"]) == 48
    assert len(values["KOMODO_INIT_ADMIN_PASSWORD"]) == 48
    kept = values["KOMODO_DATABASE_PASSWORD"]

    prepare(lab_root, inventory)

    assert load(komodo)["KOMODO_DATABASE_PASSWORD"] == kept


def test_seed_keeps_komodo_passwords_that_are_already_set(lab_root):
    inventory = inventory_for(lab_root)
    komodo = lab_root / "secrets" / "vms" / "admin" / "komodo.env"
    write_file(komodo, "KOMODO_DATABASE_PASSWORD=kept-db\nKOMODO_INIT_ADMIN_PASSWORD=kept-admin\n")

    seed(lab_root, inventory)

    values = load(komodo)
    assert values["KOMODO_DATABASE_PASSWORD"] == "kept-db"
    assert values["KOMODO_INIT_ADMIN_PASSWORD"] == "kept-admin"


def test_seed_uses_packaged_templates_when_the_lab_has_none(tmp_path):
    copy_tree(tmp_path)
    shutil.rmtree(tmp_path / "vm" / "secrets-template")
    inventory = inventory_for(tmp_path)

    created = seed(tmp_path, inventory)

    assert (tmp_path / "secrets" / "ghcr-token").is_file()
    assert (tmp_path / "secrets" / "vms" / "dev" / "tailscale.env").is_file()
    assert created


def test_seed_falls_back_to_packaged_files_missing_from_the_lab_template(lab_root):
    inventory = inventory_for(lab_root)
    (lab_root / "vm" / "secrets-template" / "ghcr-token.example").unlink()
    (lab_root / "vm" / "secrets-template" / "tailscale.env.example").unlink()
    (lab_root / "vm" / "secrets-template" / "komodo.env.example").unlink()

    seed(lab_root, inventory)

    assert (lab_root / "secrets" / "ghcr-token").is_file()
    assert (lab_root / "secrets" / "vms" / "admin" / "tailscale.env").is_file()
    assert (lab_root / "secrets" / "vms" / "admin" / "komodo.env").is_file()


def test_seed_reads_legacy_per_vm_templates(lab_root, monkeypatch, tmp_path):
    inventory = inventory_for(lab_root)
    templates = lab_root / "vm" / "secrets-template"
    for name in ("ghcr-token.example", "tailscale.env.example", "komodo.env.example"):
        (templates / name).unlink()
    write_file(templates / "vms" / "admin" / "tailscale.env.example", "TS_AUTHKEY=legacy-admin\n")
    write_file(
        templates / "vms" / "admin" / "komodo.env.example",
        "KOMODO_DATABASE_PASSWORD=legacy-db\nKOMODO_INIT_ADMIN_PASSWORD=legacy-admin\n",
    )
    write_file(templates / "vms" / "dev" / "tailscale.env.example", "TS_AUTHKEY=legacy-dev\n")
    empty = tmp_path / "packaged"
    empty.mkdir()
    monkeypatch.setattr("stratvm.secrets.secrets_template", lambda: empty)

    seed(lab_root, inventory)

    assert load(lab_root / "secrets" / "vms" / "admin" / "tailscale.env")["TS_AUTHKEY"] == (
        "legacy-admin"
    )
    dev = load(lab_root / "secrets" / "vms" / "dev" / "tailscale.env")
    assert dev["TS_AUTHKEY"] == "legacy-dev"
    values = load(lab_root / "secrets" / "vms" / "admin" / "komodo.env")
    assert values["KOMODO_DATABASE_PASSWORD"] == "legacy-db"
    assert values["KOMODO_INIT_ADMIN_PASSWORD"] == "legacy-admin"


def test_legacy_templates_can_come_from_the_packaged_tree(lab_root, monkeypatch, tmp_path):
    inventory = inventory_for(lab_root)
    templates = lab_root / "vm" / "secrets-template"
    for name in ("tailscale.env.example", "komodo.env.example"):
        (templates / name).unlink()
    packaged = tmp_path / "packaged"
    write_file(packaged / "ghcr-token.example", "packaged-token\n")
    write_file(packaged / "vms" / "admin" / "tailscale.env.example", "TS_AUTHKEY=packaged\n")
    write_file(
        packaged / "vms" / "admin" / "komodo.env.example",
        "KOMODO_DATABASE_PASSWORD=pkg-db\nKOMODO_INIT_ADMIN_PASSWORD=pkg-admin\n",
    )
    monkeypatch.setattr("stratvm.secrets.secrets_template", lambda: packaged)

    seed(lab_root, inventory)

    tail = load(lab_root / "secrets" / "vms" / "admin" / "tailscale.env")
    komodo = load(lab_root / "secrets" / "vms" / "admin" / "komodo.env")
    assert tail["TS_AUTHKEY"] == "packaged"
    assert komodo["KOMODO_DATABASE_PASSWORD"] == "pkg-db"


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        (None, False),
        ("", False),
        (TOKEN_PLACEHOLDER, False),
        (f"  {TOKEN_PLACEHOLDER}  \n", False),
        ("ghp_real_token", True),
    ],
    ids=["missing", "empty", "placeholder", "spaced-placeholder", "real-token"],
)
def test_has_token_accepts_only_a_real_token(tmp_path, contents, expected):
    path = tmp_path / "ghcr-token"
    if contents is not None:
        path.write_text(contents)

    assert has_token(path) is expected


def test_prepare_does_not_replace_an_existing_guest_secret(lab_root):
    inventory = inventory_for(lab_root)
    secret = lab_root / "secrets" / "vms" / "dev" / "tailscale.env"
    write_file(secret, "TS_AUTHKEY=already-here\n")

    prepare(lab_root, inventory)

    assert secret.read_text() == "TS_AUTHKEY=already-here\n"


def test_seed_skips_komodo_passwords_when_the_core_template_is_missing(
    lab_root, monkeypatch, tmp_path
):
    inventory = inventory_for(lab_root)
    (lab_root / "vm" / "secrets-template" / "komodo.env.example").unlink()
    empty = tmp_path / "packaged"
    empty.mkdir()
    write_file(empty / "ghcr-token.example", TOKEN_PLACEHOLDER)
    write_file(empty / "tailscale.env.example", "TS_AUTHKEY=\n")
    monkeypatch.setattr("stratvm.secrets.secrets_template", lambda: empty)

    seed(lab_root, inventory)

    assert not (lab_root / "secrets" / "vms" / "admin" / "komodo.env").exists()
