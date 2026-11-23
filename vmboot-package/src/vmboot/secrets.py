"""Secret files. 700 on directories, 600 on files. Values are never printed."""

import secrets
from pathlib import Path

from vmboot.envfile import load, upsert, write

RETIRED = {
    "BESZEL_TOKEN",
    "BESZEL_KEY",
    "PORTAINER_USERNAME",
    "PORTAINER_PASSWORD",
}
OLD_DIRS = {
    "stratum-vm-admin": "admin-macbook",
    "stratum-vm-dev": "dev-macbook",
    "stratum-vm-uat": "uat-macbook",
}
KOMODO_PASSWORDS = ("KOMODO_DATABASE_PASSWORD", "KOMODO_INIT_ADMIN_PASSWORD")


def secrets_dir(root):
    return Path(root) / "secrets"


def template_dir(root):
    return Path(root) / "vm" / "secrets-template"


def chmod_tree(path):
    path = Path(path)
    if not path.exists():
        return
    if path.is_dir():
        path.chmod(0o700)
    for child in path.rglob("*"):
        child.chmod(0o700 if child.is_dir() else 0o600)
    if path.is_file():
        path.chmod(0o600)


def _example_destination(root, example):
    relative = example.relative_to(template_dir(root))
    name = relative.name.removesuffix(".example")
    return secrets_dir(root) / relative.parent / name


def seed(root):
    root = Path(root)
    created = []
    for example in sorted(template_dir(root).rglob("*.example")):
        dest = _example_destination(root, example)
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(example.read_text())
        created.append(dest)
    _fill_komodo_passwords(root)
    chmod_tree(secrets_dir(root))
    return created


def _fill_komodo_passwords(root):
    path = secrets_dir(root) / "vms" / "admin-macbook" / "komodo.env"
    if not path.is_file():
        return
    values = load(path)
    changed = False
    for key in KOMODO_PASSWORDS:
        if values.get(key):
            continue
        upsert(path, key, secrets.token_hex(24))
        changed = True
    if changed:
        print("Filled empty Komodo passwords in secrets/vms/admin-macbook/komodo.env.")


def _split(values):
    tailscale = {}
    komodo = {}
    for key, value in values.items():
        if key in RETIRED:
            continue
        if key.startswith("TS_"):
            tailscale[key] = value
        else:
            komodo[key] = value
    return tailscale, komodo


def migrate(root):
    """Move the Lima env files into secrets/vms/<name>/. Existing new files win."""
    root = Path(root)
    moved = []
    for old_name, vm_name in OLD_DIRS.items():
        old = secrets_dir(root) / old_name / "docker-admin.env"
        if not old.is_file():
            continue
        tailscale, komodo = _split(load(old))
        vm_dir = secrets_dir(root) / "vms" / vm_name
        vm_dir.mkdir(parents=True, exist_ok=True)
        tail_path = vm_dir / "tailscale.env"
        if not tail_path.exists() and tailscale:
            write(tail_path, tailscale)
            moved.append(tail_path)
        if komodo:
            komodo_path = vm_dir / "komodo.env"
            if not komodo_path.exists():
                write(komodo_path, komodo)
                moved.append(komodo_path)
        old.unlink()
        print(f"Moved secrets/{old_name}/docker-admin.env to secrets/vms/{vm_name}/.")
    chmod_tree(secrets_dir(root))
    return moved


def prepare(root):
    migrate(root)
    seed(root)
    chmod_tree(secrets_dir(root))
