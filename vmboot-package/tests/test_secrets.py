from pathlib import Path

from vmboot.envfile import load
from vmboot.secrets import prepare

ROOT = Path(__file__).resolve().parent / "fixtures"


def test_prepare_seeds_missing_files_without_overwriting(tmp_path):
    template = ROOT / "secrets-template"
    dest_root = tmp_path / "vm" / "secrets-template"
    for path in template.rglob("*.example"):
        target = dest_root / path.relative_to(template)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(path.read_text())
    prepare(tmp_path, "admin-macbook")
    tail = tmp_path / "secrets" / "vms" / "uat-desktop" / "tailscale.env"
    assert tail.is_file()
    assert tail.stat().st_mode & 0o777 == 0o600
    komodo = tmp_path / "secrets" / "vms" / "admin-macbook" / "komodo.env"
    values = load(komodo)
    assert len(values["KOMODO_DATABASE_PASSWORD"]) == 48
    assert len(values["KOMODO_INIT_ADMIN_PASSWORD"]) == 48
    values_again = values["KOMODO_DATABASE_PASSWORD"]
    prepare(tmp_path, "admin-macbook")
    assert load(komodo)["KOMODO_DATABASE_PASSWORD"] == values_again
