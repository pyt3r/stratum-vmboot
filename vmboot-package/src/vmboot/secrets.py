"""Secret files. 700 on directories, 600 on files. Values are never printed."""

import secrets
from pathlib import Path

from vmboot.envfile import load, upsert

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


def seed(root, core_vm):
    root = Path(root)
    created = []
    for example in sorted(template_dir(root).rglob("*.example")):
        dest = _example_destination(root, example)
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(example.read_text())
        created.append(dest)
    _fill_komodo_passwords(root, core_vm)
    return created


def _fill_komodo_passwords(root, core_vm):
    path = secrets_dir(root) / "vms" / core_vm / "komodo.env"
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
        print(f"Filled empty Komodo passwords in secrets/vms/{core_vm}/komodo.env.")


def prepare(root, core_vm):
    created = seed(root, core_vm)
    chmod_tree(secrets_dir(root))
    return created
