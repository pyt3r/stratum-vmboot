import shutil
from pathlib import Path

from vmboot.envfile import load
from vmboot.inventory import load_inventory
from vmboot.secrets import prepare

ROOT = Path(__file__).resolve().parent / "fixtures"


def test_prepare_seeds_missing_files_without_overwriting(tmp_path):
    template = ROOT / "secrets-template"
    dest_root = tmp_path / "vm" / "secrets-template"
    shutil.copytree(template, dest_root)
    shutil.copy(ROOT / "inventory.toml", tmp_path / "vm" / "inventory.toml")
    inventory = load_inventory(tmp_path / "vm" / "inventory.toml")
    prepare(tmp_path, inventory)
    tail = tmp_path / "secrets" / "vms" / "uat-desktop" / "tailscale.env"
    assert tail.is_file()
    assert tail.stat().st_mode & 0o777 == 0o600
    komodo = tmp_path / "secrets" / "vms" / "admin-macbook" / "komodo.env"
    values = load(komodo)
    assert len(values["KOMODO_DATABASE_PASSWORD"]) == 48
    assert len(values["KOMODO_INIT_ADMIN_PASSWORD"]) == 48
    values_again = values["KOMODO_DATABASE_PASSWORD"]
    prepare(tmp_path, inventory)
    assert load(komodo)["KOMODO_DATABASE_PASSWORD"] == values_again
