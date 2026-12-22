"""The lab inventory. Hostnames and tags are derived so the VMs cannot drift."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from vmboot.errors import VmbootError

ROLES = {"admin", "uat", "dev", "registry"}
SYNCS = {"copy", "mount"}
IMAGE_SOURCES = {"ghcr", "registry"}


@dataclass(frozen=True)
class LabInfo:
    tailnet: str
    vmboot_image: str
    vmboot_source: str
    vmboot_registry_image: str
    image_source: str
    box: str
    box_version: str
    ghcr_domain: str
    ghcr_user: str
    core_vm: str
    registry_vm: str

    @property
    def registry_host(self):
        return f"stratum-{self.registry_vm}.{self.tailnet}.ts.net"

    @property
    def registry_url(self):
        return f"https://{self.registry_host}"

    @property
    def boxes_url(self):
        return f"{self.registry_url}/boxes"

    @property
    def pypi_url(self):
        return f"{self.registry_url}/pypi/simple/"

    def vmboot_for(self, vm):
        if self.vmboot_source == "registry" and vm.name == self.registry_vm:
            return "ghcr", self.vmboot_image
        if self.vmboot_source == "registry":
            return "registry", self.vmboot_registry_image
        return self.vmboot_source, self.vmboot_image

    def image_ref(self, spec):
        if self.image_source == "ghcr":
            if not spec.ghcr:
                raise VmbootError(f"Image {spec.name} needs a ghcr ref when image_source is ghcr.")
            image = spec.ghcr
            if image.endswith(":latest"):
                return image
            return f"{image}:latest"
        return f"{self.registry_host}/stratum-platform/{spec.name}:latest"


@dataclass(frozen=True)
class Host:
    name: str
    platform: str
    ssh: str = ""
    repo: str = ""
    relay: str = ""


def _clone_sibling(relative):
    for part in Path(relative).parts:
        if part not in {".", ".."}:
            return f"Clone {part} next to stratum-platform."
    return "Clone the missing sibling next to stratum-platform."


@dataclass(frozen=True)
class PythonPackage:
    name: str
    path: str


@dataclass(frozen=True)
class ImageBuild:
    name: str
    context: str
    package: str
    dockerfile: str = ""
    ghcr: str = ""


@dataclass(frozen=True)
class Vm:
    name: str
    role: str
    host: str
    order: int
    sync: str
    urls: tuple = ()
    box: str = ""
    box_version: str = ""

    @property
    def hostname(self):
        return f"stratum-{self.name}"

    @property
    def tag(self):
        return f"stratum-{self.role}"


@dataclass(frozen=True)
class Inventory:
    lab: LabInfo
    hosts: dict
    vms: tuple
    python: tuple
    images: tuple

    def vm(self, name):
        for item in self.vms:
            if item.name == name:
                return item
        raise VmbootError(f"Unknown VM {name}.")

    def host_for_platform(self, platform):
        for host in self.hosts.values():
            if host.platform == platform:
                return host
        return None

    def group(self, name):
        if name not in self.hosts:
            raise VmbootError(f"Unknown host group {name}.")
        return [item for item in self.vms if item.host == name]

    def package_dir(self, root, name):
        for item in self.python:
            if item.name == name:
                return _require_tree(root, item.path, package=True)
        raise VmbootError(f"Unknown python {name}.")

    def context_dir(self, root, relative):
        return _require_tree(root, relative, package=False)


def load_inventory(path):
    path = Path(path)
    if not path.is_file():
        raise VmbootError(f"Missing {path}.")
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    raw_lab = data.get("lab") or {}
    try:
        lab = LabInfo(
            tailnet=raw_lab["tailnet"],
            vmboot_image=raw_lab["vmboot_image"],
            vmboot_source=raw_lab["vmboot_source"],
            vmboot_registry_image=raw_lab.get("vmboot_registry_image") or "",
            image_source=raw_lab.get("image_source") or "registry",
            box=raw_lab["box"],
            box_version=raw_lab["box_version"],
            ghcr_domain=raw_lab["ghcr_domain"],
            ghcr_user=raw_lab["ghcr_user"],
            core_vm=raw_lab["core_vm"],
            registry_vm=raw_lab["registry_vm"],
        )
    except KeyError as exc:
        raise VmbootError(f"inventory lab is missing {exc.args[0]}.") from exc
    if lab.vmboot_source not in {"ghcr", "mount", "registry"}:
        raise VmbootError("vmboot_source must be ghcr, mount, or registry.")
    if lab.vmboot_source == "registry" and not lab.vmboot_registry_image:
        raise VmbootError("vmboot_registry_image is required when vmboot_source is registry.")
    if lab.image_source not in IMAGE_SOURCES:
        raise VmbootError("image_source must be ghcr or registry.")
    hosts = {}
    for name, raw in (data.get("hosts") or {}).items():
        ssh = raw.get("ssh", "")
        hosts[name] = Host(
            name=name,
            platform=raw["platform"],
            ssh=ssh,
            repo=raw.get("repo", ""),
            relay=raw.get("relay") or ssh,
        )
    vms = []
    for raw in data.get("vms") or []:
        vm = Vm(
            name=raw["name"],
            role=raw["role"],
            host=raw["host"],
            order=int(raw["order"]),
            sync=raw["sync"],
            urls=tuple(raw.get("urls") or ()),
            box=raw.get("box") or "",
            box_version=raw.get("box_version") or "",
        )
        if vm.role not in ROLES:
            raise VmbootError(f"{vm.name} has unknown role {vm.role}.")
        if vm.sync not in SYNCS:
            raise VmbootError(f"{vm.name} has unknown sync {vm.sync}.")
        if vm.host not in hosts:
            raise VmbootError(f"{vm.name} is on unknown host {vm.host}.")
        vms.append(vm)
    names = [item.name for item in vms]
    if len(names) != len(set(names)):
        raise VmbootError("VM names must be unique.")
    if lab.core_vm not in names:
        raise VmbootError(f"core_vm {lab.core_vm} is not a VM.")
    if lab.registry_vm not in names:
        raise VmbootError(f"registry_vm {lab.registry_vm} is not a VM.")
    return Inventory(
        lab=lab,
        hosts=hosts,
        vms=tuple(vms),
        python=_load_python(data),
        images=_load_images(data),
    )


def _load_named(data, key):
    rows = []
    seen = set()
    for raw in data.get(key) or []:
        try:
            name = raw["name"]
        except KeyError as exc:
            raise VmbootError(f"inventory {key} is missing name.") from exc
        if not name or name in seen:
            raise VmbootError(f"Invalid {key} entry {name}.")
        seen.add(name)
        rows.append(raw)
    return rows


def _load_python(data):
    rows = []
    for raw in _load_named(data, "python"):
        rows.append(PythonPackage(name=raw["name"], path=raw.get("path") or raw["name"]))
    return tuple(rows)


def _locate(root, relative):
    root = Path(root)
    raw = root / relative
    resolved = raw.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        return resolved, True
    return raw, False


def _require_tree(root, relative, *, package):
    path, outside = _locate(root, relative)
    marker = path / "pyproject.toml" if package else path
    exists = marker.is_file() if package else path.is_dir()
    if exists:
        return path
    if outside:
        raise VmbootError(_clone_sibling(relative))
    missing = path / "pyproject.toml" if package else path
    raise VmbootError(f"Missing {missing}.")


def _load_images(data):
    rows = []
    for raw in _load_named(data, "images"):
        try:
            context = raw["context"]
            package = raw["package"]
        except KeyError as exc:
            raise VmbootError(f"inventory images is missing {exc.args[0]}.") from exc
        if not context or not package:
            raise VmbootError(f"Image {raw['name']} needs a context and a package.")
        rows.append(
            ImageBuild(
                name=raw["name"],
                context=context,
                package=package,
                dockerfile=raw.get("dockerfile") or "",
                ghcr=raw.get("ghcr") or "",
            )
        )
    images = tuple(rows)
    lab = data.get("lab") or {}
    if (lab.get("image_source") or "registry") == "ghcr":
        missing = [item.name for item in images if not item.ghcr]
        if missing:
            raise VmbootError(
                "image_source is ghcr, so each image needs a ghcr ref: " + ", ".join(missing) + "."
            )
    return images


def machine_dir(root, name):
    return Path(root) / "vm" / "machines" / name


def find_root(start=None):
    current = Path(start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / "vm" / "inventory.toml").is_file():
            return candidate
    raise VmbootError("vm/inventory.toml was not found from the working directory.")
