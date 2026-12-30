"""Package assets and the assembled guest tree."""

from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"


def asset_path(*parts):
    return ASSETS.joinpath(*parts)


def common_rb():
    return asset_path("common.rb")


def bootstrap_sh():
    return asset_path("bootstrap.sh")


def guest_assets():
    return asset_path("guest")


def secrets_template():
    return asset_path("secrets-template")


def guest_build_dir(root):
    return Path(root) / "build" / "guest"


def _write_if_changed(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_bytes() == data:
        return False
    path.write_bytes(data)
    return True


def _copy_tree(source, dest):
    source = Path(source)
    dest = Path(dest)
    if not source.is_dir():
        return
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        _write_if_changed(dest / relative, path.read_bytes())


def assemble_guest(root):
    """Copy stratvm guest files, then overlay the lab's vm/guest tree."""
    dest = guest_build_dir(root)
    dest.mkdir(parents=True, exist_ok=True)
    _copy_tree(guest_assets(), dest)
    overlay = Path(root) / "vm" / "guest"
    _copy_tree(overlay, dest)
    return dest
