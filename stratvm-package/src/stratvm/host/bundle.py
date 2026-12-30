"""The running stratvm package as a tarball that guests install and run."""

import hashlib
import io
import json
import shlex
import tarfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import stratvm
from stratvm.guest import bridge
from stratvm.guest.launch import ENV_LINK, INSTALL_ROOT, LAUNCHER

RECORD = ".generated/cli.json"
CLIENT = INSTALL_ROOT / "client"
_SCRIPTS = {"launcher": 0o755, "client": 0o755, "entry.py": 0o644}
_UNITS = {
    "stratvm-guest.socket": bridge.SOCKET_UNIT,
    "stratvm-guest@.service": bridge.SERVICE_UNIT,
}


@dataclass(frozen=True)
class Bundle:
    version: str
    digest: str
    data: bytes

    def identity(self):
        return {"version": self.version, "digest": self.digest}


def _files(package, version):
    """(archive path, mode, content) for every file in the bundle."""
    for path in package.rglob("*"):
        relative = path.relative_to(package)
        if not path.is_file() or path.suffix == ".pyc":
            continue
        if any(part == "__pycache__" or part.startswith(".") for part in relative.parts):
            continue
        yield f"lib/stratvm/{relative.as_posix()}", 0o644, path.read_bytes()
    metadata = f"Metadata-Version: 2.1\nName: stratvm\nVersion: {version}\n"
    yield f"lib/stratvm-{version}.dist-info/METADATA", 0o644, metadata.encode()
    for name, mode in _SCRIPTS.items():
        yield name, mode, (package / "assets" / "bundle" / name).read_bytes()
    for name, text in _UNITS.items():
        yield name, 0o644, text.encode()


def build_bundle(package=None, version=None):
    """The same package and version always give the same bytes."""
    package = Path(package or Path(stratvm.__file__).resolve().parent)
    version = version or stratvm.__version__
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, mode, content in sorted(_files(package, version)):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = mode
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            archive.addfile(info, io.BytesIO(content))
    data = buffer.getvalue()
    return Bundle(version, hashlib.sha256(data).hexdigest(), data)


@cache
def host_bundle():
    return build_bundle()


def install_script(upload, digest, generated, *, socket):
    """Root shell script that installs an uploaded bundle and switches to it."""
    root = shlex.quote(str(INSTALL_ROOT))
    lines = [
        "set -eu",
        "umask 022",
        f"root={root}",
        f"upload={shlex.quote(upload)}",
        f"digest={shlex.quote(digest)}",
        "trap 'rm -f \"$upload\"' EXIT",
        'if [ "$(sha256sum "$upload" | cut -d" " -f1)" != "$digest" ]; then',
        '  echo "The uploaded stratvm bundle is damaged." >&2',
        "  exit 1",
        "fi",
        'install -d -m 755 -o root -g root "$root"',
        'if [ ! -d "$root/$digest" ]; then',
        '  stage="$(mktemp -d "$root/.stage.XXXXXX")"',
        '  tar -xf "$upload" -C "$stage" --no-same-owner',
        '  chown -R root:root "$stage"',
        '  chmod -R u=rwX,go=rX "$stage"',
        '  mv -T "$stage" "$root/$digest"',
        "fi",
        'previous="$(readlink "$root/current" || true)"',
        f"ln -sfn {shlex.quote(f'{generated}/bootstrap.env')} {ENV_LINK}",
        'ln -sfn "$digest" "$root/.current.new"',
        'mv -T "$root/.current.new" "$root/current"',
        f'install -m 755 -o root -g root "$root/$digest/launcher" {LAUNCHER}',
        f'install -m 755 -o root -g root "$root/$digest/client" {CLIENT}',
        "# Keep the previous copy for commands that started before this update.",
        'if [ "$previous" != "$digest" ]; then',
        '  for old in "$root"/*; do',
        '    name="$(basename "$old")"',
        '    if [ -d "$old" ] && [ ! -L "$old" ] && [ "$name" != "$digest" ] '
        '&& [ "$name" != "$previous" ]; then',
        '      rm -rf "$old"',
        "    fi",
        "  done",
        "fi",
    ]
    units = " ".join(f'"$root/$digest/{name}"' for name in _UNITS)
    if socket:
        lines += [
            f"install -m 644 -o root -g root {units} /etc/systemd/system/",
            "systemctl daemon-reload",
            "systemctl enable --now stratvm-guest.socket",
        ]
    else:
        lines += [
            "if [ -e /etc/systemd/system/stratvm-guest.socket ]; then",
            "  systemctl disable --now stratvm-guest.socket",
            "fi",
        ]
    return "\n".join(lines) + "\n"


def record_install(machine, bundle):
    path = Path(machine) / RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle.identity(), indent=2) + "\n")


def forget_install(machine):
    (Path(machine) / RECORD).unlink(missing_ok=True)


def installed(machine):
    """The version and digest last installed in this machine."""
    try:
        data = json.loads((Path(machine) / RECORD).read_text())
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"version": data.get("version") or "", "digest": data.get("digest") or ""}
