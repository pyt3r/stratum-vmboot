"""Secret files. 700 on directories, 600 on files. Values are never printed."""

import secrets
from pathlib import Path

from stratvm.assets import secrets_template
from stratvm.envfile import load, upsert

TOKEN_PLACEHOLDER = "replace-with-github-token"
KOMODO_PASSWORDS = ("KOMODO_DATABASE_PASSWORD", "KOMODO_INIT_ADMIN_PASSWORD")


def has_token(path):
    """True when the file holds a real token, not the seeded placeholder."""
    path = Path(path)
    if not path.is_file():
        return False
    return "".join(path.read_text().split()) not in {"", TOKEN_PLACEHOLDER}


def secrets_dir(root):
    return Path(root) / "secrets"


def template_dir(root):
    lab = Path(root) / "vm" / "secrets-template"
    if lab.is_dir():
        return lab
    return secrets_template()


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


def _inside_repo(root, path):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except ValueError:
        return False
    return True


def _copy_if_missing(source, dest, created):
    if dest.exists() or not source.is_file():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(source.read_text())
    created.append(dest)


def _legacy_example(root, relative):
    example = template_dir(root) / relative
    if example.is_file():
        return example
    packaged = secrets_template() / relative
    if packaged.is_file():
        return packaged
    return None


def seed(root, inventory):
    root = Path(root)
    created = []
    templates = template_dir(root)
    token = inventory.lab.token_path(root)
    token_example = templates / "ghcr-token.example"
    if not token_example.is_file():
        token_example = secrets_template() / "ghcr-token.example"
    _copy_if_missing(token_example, token, created)
    core = inventory.lab.core_vm
    for vm in inventory.vms:
        dest_dir = vm.secret_dir(root)
        tail_example = templates / "tailscale.env.example"
        if not tail_example.is_file():
            tail_example = secrets_template() / "tailscale.env.example"
        if not tail_example.is_file():
            tail_example = _legacy_example(root, Path("vms") / vm.name / "tailscale.env.example")
        if tail_example:
            _copy_if_missing(tail_example, dest_dir / "tailscale.env", created)
        if vm.name != core:
            continue
        komodo_example = templates / "komodo.env.example"
        if not komodo_example.is_file():
            komodo_example = secrets_template() / "komodo.env.example"
        if not komodo_example.is_file():
            komodo_example = _legacy_example(root, Path("vms") / vm.name / "komodo.env.example")
        if komodo_example:
            _copy_if_missing(komodo_example, dest_dir / "komodo.env", created)
        _fill_komodo_passwords(dest_dir / "komodo.env")
    return created


def _fill_komodo_passwords(path):
    path = Path(path)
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
        print(f"Filled empty Komodo passwords in {path}.")


def prepare(root, inventory):
    created = seed(root, inventory)
    token = inventory.lab.token_path(root)
    if token.exists():
        chmod_tree(token)
    seen = set()
    repo_secrets = secrets_dir(root)
    chmod_repo = False
    for vm in inventory.vms:
        folder = vm.secret_dir(root)
        if folder in seen:
            continue
        seen.add(folder)
        if folder.exists():
            chmod_tree(folder)
        if _inside_repo(root, folder) and repo_secrets.exists():
            chmod_repo = True
    if chmod_repo:
        chmod_tree(repo_secrets)
    elif token.exists() and _inside_repo(root, token) and repo_secrets.exists():
        chmod_tree(repo_secrets)
    return created
