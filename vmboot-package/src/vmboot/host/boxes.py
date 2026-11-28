"""Mirror and package Vagrant boxes, then publish them on the registry VM."""

import hashlib
import json
import re
import shlex
from datetime import date
from pathlib import Path

from vmboot.errors import VmbootError
from vmboot.host.vagrant import Vagrant

_PART = re.compile(r"^[A-Za-z0-9_.-]+$")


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
        str(item.get("version"))
        for item in catalog.get("versions") or []
        if item.get("version")
    ]


class Boxes:
    def __init__(self, lab, *, today=None):
        self.lab = lab
        self.today = today

    def mirror_base(self):
        lab = self.lab.inventory.lab
        _require_name(lab.box)
        _require_version(lab.box_version)
        self._registry()
        out_dir = self.lab.root / "build" / "boxes"
        out_dir.mkdir(parents=True, exist_ok=True)
        packaged = out_dir / "package.box"
        packaged.unlink(missing_ok=True)
        self.lab.runner.run(
            ["vagrant", "box", "repackage", lab.box, "virtualbox", lab.box_version],
            cwd=out_dir,
            check=True,
        )
        if not packaged.is_file():
            raise VmbootError("vagrant box repackage did not write package.box.")
        dest = out_dir / f"{lab.box.replace('/', '-')}-{lab.box_version}.box"
        packaged.replace(dest)
        self.push(lab.box, lab.box_version, dest, "")
        return 0

    def package(self, layer, vm_name=None):
        lab = self.lab.inventory.lab
        if layer == "base":
            name = "stratum/base"
            parent = lab.box
            hub = False
            build_layer = "base"
        elif layer == "vm":
            if not vm_name:
                raise VmbootError("Name the VM to package.")
            vm = self.lab.inventory.vm(vm_name)
            if vm.role == "registry":
                raise VmbootError(f"{vm.name} is the registry and is not packaged.")
            name = f"stratum/{vm.name}"
            parent = "stratum/base"
            hub = vm.role == "admin"
            build_layer = "vm"
        else:
            raise VmbootError(f"Unknown layer {layer}.")
        _require_name(name)
        registry = self._registry()
        version = self._next_version(self._read_catalog(registry, name))
        parent_version = self._parent_version(layer, self._read_catalog(registry, parent))
        print(f"Packaging {name} {version}.")
        env = {
            "STRATUM_BUILD_PARENT": parent,
            "STRATUM_BUILD_PARENT_URL": f"{lab.registry_url}/{parent}/catalog.json",
            "STRATUM_BUILD_PARENT_VERSION": parent_version,
            "STRATUM_BUILD_LAYER": build_layer,
            "STRATUM_BUILD_HUB": "1" if hub else "0",
        }
        dest = self.lab.root / "build" / "boxes" / f"{name.replace('/', '-')}-{version}.box"
        self._build(env, dest)
        self.push(name, version, dest, f"{parent} {parent_version}")
        if layer == "vm":
            print(
                f"Bump box_version to {version} for {vm_name} in vm/inventory.toml to pin it."
            )
        return 0

    def push(self, name, version, path, parent):
        _require_name(name)
        _require_version(version)
        path = Path(path)
        if not path.is_file():
            raise VmbootError(f"Missing {path}.")
        vg = self._registry()
        remote_dir = f"/srv/stratum-boxes/{name}/{version}"
        quoted_dir = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted_dir} && sudo chown vagrant:vagrant {quoted_dir}",
            check=False,
        )
        if made.code != 0:
            raise VmbootError(made.detail(f"Could not create {remote_dir}."))
        vg.upload(path, f"{remote_dir}/virtualbox.box")
        catalog = self._read_catalog(vg, name)
        catalog["name"] = name
        if parent:
            catalog["description"] = f"Parent: {parent}"
        provider = {
            "name": "virtualbox",
            "url": f"{self.lab.inventory.lab.registry_url}/{name}/{version}/virtualbox.box",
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

    def _registry(self):
        vm = self.lab.inventory.vm(self.lab.inventory.lab.registry_vm)
        if not self.lab.is_local(vm):
            raise VmbootError(f"{vm.name} is not on this machine.")
        vg = self.lab.vagrant_for(vm)
        if vg.status() != "running":
            raise VmbootError(f"{vm.name} is not running. Run Start VM {vm.name}.")
        return vg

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
        finally:
            builder.destroy()
