"""Mirror and package Vagrant boxes, then publish them on the registry VM."""

import hashlib
import json
import re
import shlex
import tarfile
import tempfile
from dataclasses import replace
from pathlib import Path

from stratvm.artifacts import STAMPED_TAG, split_channels
from stratvm.errors import StratvmError
from stratvm.host.publish import lab_version, read_version, utc_stamp
from stratvm.host.vagrant import Vagrant

_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
_STAMPED_VERSION = STAMPED_TAG
# QEMU and libvirt both consume this box format.
BOX_FORMAT = "libvirt"
# A GitHub release asset has to be smaller than this.
MAX_BOX_BYTES = 2 * 1024**3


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
        raise StratvmError(f"Invalid box name {name}.")


def _require_version(version):
    if version in {"", ".", ".."} or not _PART.match(version):
        raise StratvmError(f"Invalid box version {version}.")


def _require_base_version(lab):
    if not lab.box_version:
        raise StratvmError(
            f"Set {lab.key('box_version')} in vm/inventory.toml to pin {lab.box} for this command."
        )
    _require_version(lab.box_version)


def _version_key(version):
    parts = []
    for part in version.split("."):
        if part.isdigit():
            parts.append((0, int(part)))
        else:
            parts.append((1, part))
    return parts


KEEP_BOX_VERSIONS = 3


def stale_box_versions(name, versions, keep=KEEP_BOX_VERSIONS, pinned=(), namespace=""):
    """Versions of a namespaced lab box that are past the newest `keep`, ignoring pins.

    Other names, including the debian mirror, are never stale.
    """
    if namespace:
        if not str(name).startswith(namespace + "/"):
            return []
    elif "/" not in str(name):
        return []
    held = {str(item) for item in pinned if str(item)}
    unique = []
    seen = set()
    for version in versions:
        version = str(version)
        if not version or version in seen:
            continue
        seen.add(version)
        unique.append(version)
    public, dev = split_channels(unique)
    kept = set(sorted(public, key=_version_key, reverse=True)[:keep])
    kept.update(sorted(dev, key=_version_key, reverse=True)[:keep])
    kept.update(held & seen)
    ordered = sorted(unique, key=_version_key, reverse=True)
    return [version for version in ordered if version not in kept]


def _kept_entries(name, entries, namespace=""):
    entries = list(entries or [])
    owned = name.startswith(namespace + "/") if namespace else "/" in str(name)
    if not owned:
        return entries
    return [item for item in entries if _STAMPED_VERSION.fullmatch(str(item.get("version", "")))]


def box_role(inventory, vm):
    """Role box this VM boots. Admin and the registry boot the lab Debian box."""
    if inventory.is_registry(vm):
        raise StratvmError(f"{vm.name} is the registry and is not packaged.")
    if inventory.is_core(vm):
        return None
    return "agent"


def _json_object(text):
    """The first JSON object in text. Vagrant can print around a remote cat."""
    decoder = json.JSONDecoder()
    index = 0
    fallback = None
    while True:
        start = text.find("{", index)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            index = start + 1
            continue
        if isinstance(value, dict):
            if "versions" in value:
                return value
            fallback = fallback if fallback is not None else value
        index = max(end, start + 1)
    if fallback is not None:
        return fallback
    raise json.JSONDecodeError("Expecting object", text, 0)


def _json_excerpt(text):
    excerpt = " ".join(text.split())
    if len(excerpt) > 180:
        return excerpt[:180] + "..."
    return excerpt


def _compressed_clusters(text):
    try:
        info = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StratvmError("qemu-img check did not return JSON.") from exc
    if not isinstance(info, dict):
        raise StratvmError("qemu-img check did not return JSON.")
    try:
        return int(info.get("compressed-clusters") or 0)
    except (TypeError, ValueError) as exc:
        raise StratvmError("qemu-img check did not return JSON.") from exc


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
            raise StratvmError(check.detail("qemu-img check failed."))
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
            raise StratvmError(convert.detail("qemu-img convert failed."))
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


def _provider_url(catalog, version):
    for item in catalog.get("versions") or []:
        if str(item.get("version")) != str(version):
            continue
        for provider in item.get("providers") or []:
            url = str(provider.get("url") or "")
            if url:
                return url
    return ""


def file_catalog(name, version, path):
    """Vagrant catalog for one box file on this machine."""
    path = Path(path).resolve()
    provider = {
        "name": BOX_FORMAT,
        "url": path.as_uri(),
        "checksum_type": "sha256",
        "checksum": _sha256(path),
        "architecture": "amd64",
        "default_architecture": True,
    }
    return {"name": name, "versions": [{"version": version, "providers": [provider]}]}


class Boxes:
    def __init__(self, lab):
        self.lab = lab

    def _namespace(self):
        return self.lab.inventory.lab.box_namespace

    def _boxes_root(self):
        return self.lab.inventory.lab.guest.boxes

    def _owned(self, name):
        return self.lab.inventory.lab.owns_box(name)

    def mirror_base(self):
        lab = self.lab.inventory.lab
        _require_name(lab.box)
        _require_base_version(lab)
        self.lab.inventory.require_registry()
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
            raise StratvmError("vagrant box repackage did not write package.box.")
        dest = out_dir / f"{lab.box.replace('/', '-')}-{lab.box_version}.box"
        packaged.replace(dest)
        self.push(lab.box, lab.box_version, dest, "")
        return 0

    def _role(self, role):
        """Box name, parent box name, and builder layer."""
        lab = self.lab.inventory.lab
        if role == "base":
            found = lab.box_name("base"), lab.box, "base"
        elif role == "agent":
            found = lab.box_name("agent"), lab.box_name("base"), "vm"
        else:
            raise StratvmError("Package base or agent.")
        _require_name(found[0])
        return found

    def build(self, role, version, output, *, parent_file="", image="", parent_version=""):
        """Build one box file without a registry VM.

        `parent_file` is the parent .box on disk. The agent needs the base box of
        the same version. Without it the base pulls its parent by name.
        """
        name, parent, build_layer = self._role(role)
        _require_version(version)
        output = Path(output).resolve()
        if role == "agent" and not parent_file:
            raise StratvmError("The agent box needs --parent with the base box file.")
        if parent_file and not Path(parent_file).is_file():
            raise StratvmError(f"Missing {parent_file}.")
        inventory = self.lab.inventory
        if not parent_version:
            parent_version = version if role == "agent" else inventory.lab.box_version
        if image:
            lab = replace(inventory.lab, stratvm_image=image, stratvm_source="ghcr")
            inventory = replace(inventory, lab=lab)
        print(f"Building {name} {version} from {parent} {parent_version}.")
        with tempfile.TemporaryDirectory() as tmp:
            url = ""
            if parent_file:
                catalog = Path(tmp) / "parent.json"
                catalog.write_text(
                    json.dumps(file_catalog(parent, parent_version, parent_file), indent=2)
                )
                url = catalog.resolve().as_uri()
            env = {
                "STRATVM_BUILD_PARENT": parent,
                "STRATVM_BUILD_PARENT_URL": url,
                "STRATVM_BUILD_PARENT_VERSION": parent_version,
                "STRATVM_BUILD_LAYER": build_layer,
            }
            self._build(env, output, inventory)
        size = output.stat().st_size
        if size >= MAX_BOX_BYTES:
            raise StratvmError(
                f"{output} is {size} bytes. A GitHub release asset must be under {MAX_BOX_BYTES}."
            )
        print(f"Wrote {output} ({size} bytes).")
        return 0

    def package(self, role, stamp=""):
        name, parent, build_layer = self._role(role)
        if build_layer == "base":
            _require_base_version(self.lab.inventory.lab)
        self.lab.inventory.require_registry()
        registry = self.lab.registry()
        parent_version = self._parent_version(build_layer, self._read_catalog(registry, parent))
        version = lab_version(
            read_version(self.lab.root / "pyproject.toml"),
            stamp or utc_stamp(),
        )
        print(f"Packaging {name} {version}.")
        parent_file = self._parent_file(parent, parent_version)
        dest = self.lab.root / "build" / "boxes" / f"{name.replace('/', '-')}-{version}.box"
        self.build(
            role,
            version,
            dest,
            parent_file=str(parent_file),
            parent_version=parent_version,
        )
        self.push(name, version, dest, f"{parent} {parent_version}")
        return 0

    def box_path(self, name, version):
        return self.lab.root / "build" / "boxes" / f"{name.replace('/', '-')}-{version}.box"

    def _parent_file(self, name, version):
        path = self.box_path(name, version)
        if path.is_file():
            return path
        url = self._box_download_url(name, version)
        if url:
            self._download(url, path)
            return path
        if name == self.lab.inventory.lab.box:
            self._repackage_parent(path)
            return path
        raise StratvmError(f"Missing {path}. Download {name} {version} first.")

    def _box_download_url(self, name, version):
        lab = self.lab.inventory.lab
        public = lab.public_catalog_url(name)
        if public:
            found = _provider_url(self._fetch_json(public), version)
            if found:
                return found
        if lab.boxes_url:
            found = _provider_url(self._read_catalog(self.lab.registry(), name), version)
            if found:
                return found
            return f"{lab.boxes_url}/{name}/{version}/{BOX_FORMAT}.box"
        return ""

    def _fetch_json(self, url):
        fetched = self.lab.runner.run(["curl", "-fsSL", url], check=False)
        if fetched.code != 0 or not fetched.out.strip():
            return {}
        try:
            data = json.loads(fetched.out)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def _download(self, url, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fetched = self.lab.runner.run(["curl", "-fsSL", "-o", str(dest), url], check=False)
        if fetched.code != 0 or not dest.is_file():
            raise StratvmError(fetched.detail(f"Could not download {url}."))

    def _repackage_parent(self, dest):
        lab = self.lab.inventory.lab
        out_dir = dest.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        packaged = out_dir / "package.box"
        packaged.unlink(missing_ok=True)
        self.lab.runner.run(
            ["vagrant", "box", "repackage", lab.box, BOX_FORMAT, lab.box_version],
            cwd=out_dir,
            check=True,
        )
        if not packaged.is_file():
            raise StratvmError("vagrant box repackage did not write package.box.")
        packaged.replace(dest)

    def published(self, name):
        _require_name(name)
        catalog = self._read_catalog(self.lab.registry(), name)
        return bool(_kept_entries(name, catalog.get("versions"), self._namespace()))

    def push(self, name, version, path, parent):
        _require_name(name)
        _require_version(version)
        path = Path(path)
        if not path.is_file():
            raise StratvmError(f"Missing {path}.")
        vg = self.lab.registry()
        remote_dir = f"{self._boxes_root()}/{name}/{version}"
        quoted_dir = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted_dir} && sudo chown vagrant:vagrant {quoted_dir}",
            check=False,
        )
        if made.code != 0:
            raise StratvmError(made.detail(f"Could not create {remote_dir}."))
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
        entries = _kept_entries(name, versions, self._namespace())
        dropped = set(
            stale_box_versions(
                name,
                [str(item.get("version")) for item in entries if item.get("version")],
                pinned=self._pinned_versions(name),
                namespace=self._namespace(),
            )
        )
        catalog["versions"] = [item for item in entries if str(item.get("version")) not in dropped]
        catalog_path = f"{self._boxes_root()}/{name}/catalog.json"
        quoted = shlex.quote(catalog_path)
        written = vg.ssh(
            f"sudo tee {quoted} >/dev/null",
            input=json.dumps(catalog, indent=2) + "\n",
            check=False,
        )
        if written.code != 0:
            raise StratvmError(written.detail(f"Could not write {catalog_path}."))
        kept = {str(item.get("version")) for item in catalog["versions"]}
        removed = self._prune_remote_boxes(vg, name, kept)
        opened = vg.ssh(
            f"sudo chmod -R a+rX {shlex.quote(f'{self._boxes_root()}/{name}')}",
            check=False,
        )
        if opened.code != 0:
            raise StratvmError(opened.detail(f"Could not publish {name}."))
        host_removed, legacy = self._prune_host_boxes(name, kept, path)
        removed.update(host_removed)
        if removed:
            print(f"Pruned {name}: removed {len(removed)} old versions.")
        if legacy:
            print("Removed old box files from build/boxes: " + ", ".join(legacy))
        print(f"Published {name} {version}.")
        return 0

    def _pinned_versions(self, name):
        return [
            vm.box_version for vm in self.lab.inventory.vms if vm.box == name and vm.box_version
        ]

    def _prune_remote_boxes(self, vg, name, kept):
        if not self._owned(name):
            return set()
        remote = f"{self._boxes_root()}/{name}"
        listed = vg.ssh(f"ls -1 {shlex.quote(remote)}", check=False)
        if listed.code != 0:
            raise StratvmError(listed.detail(f"Could not list {remote}."))
        skip = {"catalog.json", ".", ".."}
        stale = [
            item
            for item in (line.strip() for line in listed.out.splitlines())
            if item and item not in skip and item not in kept
        ]
        if not stale:
            return set()
        targets = " ".join(shlex.quote(f"{remote}/{item}") for item in stale)
        removed = vg.ssh(f"sudo rm -rf -- {targets}", check=False)
        if removed.code != 0:
            raise StratvmError(removed.detail(f"Could not prune {name}."))
        return set(stale)

    def _box_file_prefixes(self):
        lab = self.lab.inventory.lab
        names = {lab.box_name("base"), lab.box_name("agent"), lab.box}
        for vm in self.lab.inventory.vms:
            if vm.box:
                names.add(vm.box)
        return tuple(f"{name.replace('/', '-')}-" for name in sorted(names) if name)

    def _prune_host_boxes(self, name, kept, published):
        box_dir = self.lab.root / "build" / "boxes"
        removed = set()
        legacy = []
        if not box_dir.is_dir():
            return removed, legacy
        published = Path(published).resolve()
        prefix = f"{name.replace('/', '-')}-"
        prefixes = self._box_file_prefixes()
        for path in sorted(box_dir.iterdir()):
            if not path.is_file() or not path.name.endswith(".box"):
                continue
            if path.resolve() == published:
                continue
            if self._owned(name) and path.name.startswith(prefix):
                version = path.name[len(prefix) : -len(".box")]
                if version not in kept:
                    path.unlink()
                    removed.add(version)
                continue
            if any(path.name.startswith(item) for item in prefixes):
                continue
            path.unlink()
            legacy.append(path.name)
        return removed, legacy

    def _read_catalog(self, vg, name):
        path = f"{self._boxes_root()}/{name}/catalog.json"
        result = vg.ssh(f"cat {shlex.quote(path)}", check=False)
        if result.code != 0 or not result.out.strip():
            return {"name": name, "versions": []}
        try:
            catalog = _json_object(result.out)
        except json.JSONDecodeError as exc:
            excerpt = _json_excerpt(result.out)
            detail = f" {excerpt}" if excerpt else ""
            raise StratvmError(f"{path} is not valid JSON.{detail}") from exc
        catalog.setdefault("versions", [])
        return catalog

    def _parent_version(self, layer, catalog):
        name = str(catalog.get("name") or "")
        versions = [
            str(item["version"])
            for item in _kept_entries(name, catalog.get("versions"), self._namespace())
            if item.get("version")
        ]
        if not versions:
            if layer == "base":
                command = "stratvm host box mirror-base"
            else:
                command = "stratvm host box package base"
            parent = catalog.get("name") or "parent"
            raise StratvmError(f"{parent} is not on the registry. Run {command} first.")
        if layer == "base":
            return self.lab.inventory.lab.box_version
        return max(versions, key=_version_key)

    def _build(self, env, output, inventory=None):
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        from stratvm.profile import write_builder

        write_builder(self.lab.root, inventory or self.lab.inventory)
        builder = Vagrant(self.lab.runner, self.lab.root / "vm" / "builder", env=env)
        builder.destroy()
        try:
            builder.up()
            builder.package(output)
            if not output.is_file():
                raise StratvmError(f"vagrant package did not write {output}.")
            recompress_box(output, self.lab.runner)
        finally:
            builder.destroy()
