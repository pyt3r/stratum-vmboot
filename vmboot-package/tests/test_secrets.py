from pathlib import Path

from vmboot.envfile import load
from vmboot.secrets import migrate, prepare

ROOT = Path(__file__).resolve().parents[2]


def test_migrate_splits_the_lima_env_and_drops_retired_keys(tmp_path):
    old = tmp_path / "secrets" / "stratum-vm-admin"
    old.mkdir(parents=True)
    (old / "docker-admin.env").write_text(
        "\n".join(
            [
                "TS_AUTHKEY=tskey-client-admin",
                "KOMODO_DATABASE_PASSWORD=db",
                "KOMODO_INIT_ADMIN_PASSWORD=pw",
                "KOMODO_ONBOARDING_KEY=kept",
                "BESZEL_TOKEN=drop-me",
                "PORTAINER_PASSWORD=drop-me",
            ]
        )
        + "\n"
    )
    dev = tmp_path / "secrets" / "stratum-vm-dev"
    dev.mkdir()
    (dev / "docker-admin.env").write_text("TS_AUTHKEY=tskey-auth-dev\n")
    moved = migrate(tmp_path)
    assert not (old / "docker-admin.env").exists()
    admin = tmp_path / "secrets" / "vms" / "admin-macbook"
    assert load(admin / "tailscale.env") == {"TS_AUTHKEY": "tskey-client-admin"}
    assert load(admin / "komodo.env")["KOMODO_ONBOARDING_KEY"] == "kept"
    assert "BESZEL_TOKEN" not in load(admin / "komodo.env")
    assert load(tmp_path / "secrets" / "vms" / "dev-macbook" / "tailscale.env") == {
        "TS_AUTHKEY": "tskey-auth-dev"
    }
    assert moved
    assert migrate(tmp_path) == []


def test_prepare_seeds_missing_files_without_overwriting(tmp_path):
    template = ROOT / "vm" / "secrets-template"
    dest_root = tmp_path / "vm" / "secrets-template"
    for path in template.rglob("*.example"):
        target = dest_root / path.relative_to(template)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(path.read_text())
    prepare(tmp_path)
    tail = tmp_path / "secrets" / "vms" / "uat-desktop" / "tailscale.env"
    assert tail.is_file()
    assert tail.stat().st_mode & 0o777 == 0o600
    komodo = tmp_path / "secrets" / "vms" / "admin-macbook" / "komodo.env"
    values = load(komodo)
    assert len(values["KOMODO_DATABASE_PASSWORD"]) == 48
    assert len(values["KOMODO_INIT_ADMIN_PASSWORD"]) == 48
    values_again = values["KOMODO_DATABASE_PASSWORD"]
    prepare(tmp_path)
    assert load(komodo)["KOMODO_DATABASE_PASSWORD"] == values_again
