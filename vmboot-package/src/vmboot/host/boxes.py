"""Mirror and package Vagrant boxes, then publish them on the registry VM."""

import hashlib
import json
import re
import shlex
import tarfile
import tempfile
from datetime import date
from pathlib import Path

from vmboot.errors import VmbootError
from vmboot.host.vagrant import Vagrant

_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
# QEMU and libvirt both consume this box format.
BOX_FORMAT = "libvirt"


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_name(name):
    parts = name.split("/")
    bad = any(part in {"", ".", ".."} or not _PART.match(part) for part in parts)
    if len(parts) < 2 or bad:
        raise VmbootError(f"Invalid box name {name}.")


def _require_version(version):
    if version in {"", ".", ".."} or not _PART.match(version):
        raise VmbootError(f"Invalid box version {version}.")


def _version_key(version):
    parts = []
    for part in version.split("."):
        if part.isdigit():
            parts.append((0, int(part)))
        else:
            parts.append((1, part))
    return parts


def _catalog_versions(catalog):
    return [
        str(item.get("version")) for item in catalog.get("versions") or [] if item.get("version")
    ]


def box_role(vm):
    if vm.role == "registry":
        raise VmbootError(f"{vm.name} is the registry and is not packaged.")
    if vm.role == "admin":
        return "hub"
    return "agent"


def _compressed_clusters(text):
    try:
        info = json.loads(text)
    except json.JSONDecodeError as exc:
        raise VmbootError("qemu-img check did not return JSON.") from exc
    if not isinstance(info, dict):
        raise VmbootError("qemu-img check did not return JSON.")
    try:
        return int(info.get("compressed-clusters") or 0)
    except (TypeError, ValueError) as exc:
        raise VmbootError("qemu-img check did not return JSON.") from exc


def recompress_box(path, runner):
    """Compress box.img when vagrant package left it uncompressed."""
    path = Path(path)
    if not tarfile.is_tarfile(path):
        return
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        with tarfile.open(path) as archive:
            archive.extractall(tmp, filter="data")
        image = tmp / "box.img"
        if not image.is_file():
            return
        check = runner.run(
            ["qemu-img", "check", "--output=json", str(image)],
            check=False,
        )
        if check.code != 0:
            raise VmbootError(check.detail("qemu-img check failed."))
        if _compressed_clusters(check.out) > 0:
            return
        compressed = tmp / "box.img.compressed"
        convert = runner.run(
            [
                "qemu-img",
                "convert",
                "-c",
                "-O",
                "qcow2",
                str(image),
                str(compressed),
            ],
            check=False,
        )
        if convert.code != 0 or not compressed.is_file():
            raise VmbootError(convert.detail("qemu-img convert failed."))
        if compressed.stat().st_size >= image.stat().st_size:
            return
        compressed.replace(image)
        packed = path.with_name(path.name + ".repack")
        try:
            with tarfile.open(packed, "w") as archive:
                for member in sorted(tmp.iterdir()):
                    archive.add(member, arcname=member.name)
            packed.replace(path)
        finally:
            packed.unlink(missing_ok=True)


class Boxes:
    def __init__(self, lab, *, today=None):
        self.lab = lab
        self.today = today

    def mirror_base(self):
        lab = self.lab.inventory.lab
        _require_name(lab.box)
        _require_version(lab.box_version)
        self.lab.registry()
        out_dir = self.lab.root / "build" / "boxes"
        out_dir.mkdir(parents=True, exist_ok=True)
        packaged = out_dir / "package.box"
        packaged.unlink(missing_ok=True)
        self.lab.runner.run(
            ["vagrant", "box", "repackage", lab.box, BOX_FORMAT, lab.box_version],
            cwd=out_dir,
            check=True,
        )
        if not packaged.is_file():
            raise VmbootError("vagrant box repackage did not write package.box.")
        dest = out_dir / f"{lab.box.replace('/', '-')}-{lab.box_version}.box"
        packaged.replace(dest)
        self.push(lab.box, lab.box_version, dest, "")
        return 0

    def package(self, role):
        lab = self.lab.inventory.lab
        if role == "base":
            name = "stratum/base"
            parent = lab.box
            hub = False
            build_layer = "base"
        elif role in {"agent", "hub"}:
            name = f"stratum/{role}"
            parent = "stratum/base"
            hub = role == "hub"
            build_layer = "vm"
        else:
            raise VmbootError("Package base, agent, or hub.")
        _require_name(name)
        registry = self.lab.registry()
        version = self._next_version(self._read_catalog(registry, name))
        parent_version = self._parent_version(build_layer, self._read_catalog(registry, parent))
        print(f"Packaging {name} {version}.")
        env = {
            "STRATUM_BUILD_PARENT": parent,
            "STRATUM_BUILD_PARENT_URL": f"{lab.boxes_url}/{parent}/catalog.json",
            "STRATUM_BUILD_PARENT_VERSION": parent_version,
            "STRATUM_BUILD_LAYER": build_layer,
            "STRATUM_BUILD_HUB": "1" if hub else "0",
        }
        dest = self.lab.root / "build" / "boxes" / f"{name.replace('/', '-')}-{version}.box"
        self._build(env, dest)
        self.push(name, version, dest, f"{parent} {parent_version}")
        return 0

    def published(self, name):
        _require_name(name)
        catalog = self._read_catalog(self.lab.registry(), name)
        return bool(_catalog_versions(catalog))

    def push(self, name, version, path, parent):
        _require_name(name)
        _require_version(version)
        path = Path(path)
        if not path.is_file():
            raise VmbootError(f"Missing {path}.")
        vg = self.lab.registry()
        remote_dir = f"/srv/stratum-boxes/{name}/{version}"
        quoted_dir = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted_dir} && sudo chown vagrant:vagrant {quoted_dir}",
            check=False,
        )
        if made.code != 0:
            raise VmbootError(made.detail(f"Could not create {remote_dir}."))
        vg.upload(path, f"{remote_dir}/{BOX_FORMAT}.box")
        catalog = self._read_catalog(vg, name)
        catalog["name"] = name
        if parent:
            catalog["description"] = f"Parent: {parent}"
        provider = {
            "name": BOX_FORMAT,
            "url": f"{self.lab.inventory.lab.boxes_url}/{name}/{version}/{BOX_FORMAT}.box",
            "checksum_type": "sha256",
            "checksum": _sha256(path),
            "architecture": "amd64",
        }
        versions = [
            item for item in catalog.get("versions") or [] if item.get("version") != version
        ]
        versions.append({"version": version, "providers": [provider]})
        catalog["versions"] = versions
        catalog_path = f"/srv/stratum-boxes/{name}/catalog.json"
        quoted = shlex.quote(catalog_path)
        written = vg.ssh(
            f"sudo tee {quoted} >/dev/null",
            input=json.dumps(catalog, indent=2) + "\n",
            check=False,
        )
        if written.code != 0:
            raise VmbootError(written.detail(f"Could not write {catalog_path}."))
        opened = vg.ssh(
            f"sudo chmod -R a+rX {shlex.quote(f'/srv/stratum-boxes/{name}')}",
            check=False,
        )
        if opened.code != 0:
            raise VmbootError(opened.detail(f"Could not publish {name}."))
        print(f"Published {name} {version}.")
        return 0

    def _read_catalog(self, vg, name):
        path = f"/srv/stratum-boxes/{name}/catalog.json"
        result = vg.ssh(f"cat {shlex.quote(path)}", check=False)
        if result.code != 0 or not result.out.strip():
            return {"name": name, "versions": []}
        try:
            catalog = json.loads(result.out)
        except json.JSONDecodeError as exc:
            raise VmbootError(f"{path} is not valid JSON.") from exc
        if not isinstance(catalog, dict):
            raise VmbootError(f"{path} is not valid JSON.")
        catalog.setdefault("versions", [])
        return catalog

    def _next_version(self, catalog):
        today = self.today or date.today()
        prefix = today.strftime("%Y.%m%d.")
        best = 0
        for item in catalog.get("versions") or []:
            version = str(item.get("version", ""))
            if not version.startswith(prefix):
                continue
            suffix = version[len(prefix) :]
            if suffix.isdigit():
                best = max(best, int(suffix))
        return f"{prefix}{best + 1}"

    def _parent_version(self, layer, catalog):
        versions = _catalog_versions(catalog)
        if not versions:
            if layer == "base":
                command = "vmboot host box mirror-base"
            else:
                command = "vmboot host box package base"
            parent = catalog.get("name") or "parent"
            raise VmbootError(f"{parent} is not on the registry. Run {command} first.")
        if layer == "base":
            return self.lab.inventory.lab.box_version
        return max(versions, key=_version_key)

    def _build(self, env, output):
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        builder = Vagrant(self.lab.runner, self.lab.root / "vm" / "builder", env=env)
        builder.destroy()
        try:
            builder.up()
            builder.package(output)
            if not output.is_file():
                raise VmbootError(f"vagrant package did not write {output}.")
            recompress_box(output, self.lab.runner)
        finally:
            builder.destroy()
