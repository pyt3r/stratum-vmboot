"""The lab inventory. Hostnames and tags are derived so the VMs cannot drift."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from stratvm import schema
from stratvm.errors import StratvmError

DEFAULT_PREFIX = "stratvm"
DEFAULT_TITLE = "stratvm"
DEFAULT_BOX_NAMESPACE = "stratvm"
DEFAULT_IMAGE_NAMESPACE = "stratvm"
DEFAULT_GUEST_SLUG = "stratvm"
DEFAULT_WORK_DIR = "/work/stratvm"
DEFAULT_COMPOSE_PROJECT = "stratvm"
DEFAULT_PROVISION_TAG = "tag:cli-provisioned"
DEFAULT_GHCR_TOKEN = "secrets/ghcr-token"
DEFAULT_CPUS = 2
DEFAULT_MEMORY = 2048


def resolve_path(root, value):
    """Repo-relative, absolute, or ~ paths. Resolved on this host."""
    raw = Path(str(value)).expanduser()
    if raw.is_absolute():
        return raw
    return Path(root) / raw


@dataclass(frozen=True)
class GuestLayout:
    slug: str = DEFAULT_GUEST_SLUG
    work_dir: str = DEFAULT_WORK_DIR
    compose_project: str = DEFAULT_COMPOSE_PROJECT

    @property
    def generated(self):
        return f"/opt/{self.slug}-generated"

    @property
    def secrets(self):
        return f"/opt/{self.slug}-secrets"

    @property
    def ghcr_token(self):
        return f"/opt/{self.slug}-ghcr-token"

    @property
    def overlay(self):
        return f"/opt/{self.slug}-overlay"

    @property
    def boxes(self):
        return f"/srv/{self.slug}-boxes"

    @property
    def packages(self):
        return f"/srv/{self.slug}-packages"

    @property
    def images(self):
        return f"/srv/{self.slug}-images"

    @property
    def stores(self):
        return (self.boxes, self.packages, self.images)

    def container(self, service):
        return f"{self.compose_project}-{service}-1"

    def volume_key(self):
        return f"/var/lib/docker/volumes/{self.compose_project}_komodo-keys/_data/periphery.key"


@dataclass(frozen=True)
class LabInfo:
    tailnet: str
    image_source: str
    box: str
    box_version: str
    ghcr_domain: str
    ghcr_user: str
    core_vm: str
    registry_vm: str
    name_prefix: str = DEFAULT_PREFIX
    ghcr_token: str = DEFAULT_GHCR_TOKEN
    title: str = DEFAULT_TITLE
    box_namespace: str = DEFAULT_BOX_NAMESPACE
    image_namespace: str = DEFAULT_IMAGE_NAMESPACE
    guest: GuestLayout = GuestLayout()
    provision_tag: str = DEFAULT_PROVISION_TAG
    box_url: str = ""
    public_boxes: str = ""
    schema_version: int = schema.SCHEMA_VERSION

    @property
    def registry_host(self):
        if not self.registry_vm:
            return ""
        return f"{self.name_prefix}-{self.registry_vm}.{self.tailnet}.ts.net"

    @property
    def registry_url(self):
        if not self.registry_host:
            return ""
        return f"https://{self.registry_host}"

    @property
    def boxes_url(self):
        if not self.registry_url:
            return ""
        return f"{self.registry_url}/boxes"

    @property
    def pypi_url(self):
        if not self.registry_url:
            return ""
        return f"{self.registry_url}/pypi/simple/"

    def public_catalog_url(self, box):
        if not self.public_boxes or not box:
            return ""
        return f"{self.public_boxes.rstrip('/')}/{box}.json"

    def registry_catalog_url(self, box):
        if not self.boxes_url or not box:
            return ""
        return f"{self.boxes_url}/{box}/catalog.json"

    def image_ref(self, spec):
        if self.image_source == "public":
            if not spec.ghcr:
                raise StratvmError(
                    f"Image {spec.name} needs a ghcr ref when registry.source is public."
                )
            image = spec.ghcr
            if image.endswith(":latest"):
                return image
            return f"{image}:latest"
        if not self.registry_host:
            raise StratvmError("registry.source is registry, so lab.registry_vm is required.")
        return f"{self.registry_host}/{self.image_namespace}/{spec.name}:latest"

    def token_path(self, root):
        return resolve_path(root, self.ghcr_token)

    def box_name(self, role):
        return f"{self.box_namespace}/{role}"

    def owns_box(self, name):
        return str(name).startswith(self.box_namespace + "/")

    def image_repo(self, name):
        return f"{self.image_namespace}/{name}"


@dataclass(frozen=True)
class Host:
    name: str
    platform: str
    ssh: str = ""
    repo: str = ""
    relay: str = ""
    hostname: str = ""


def _clone_sibling(relative, lab_name):
    for part in Path(relative).parts:
        if part not in {".", ".."}:
            return f"Clone {part} next to {lab_name}."
    return f"Clone the missing sibling next to {lab_name}."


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
    refresh: bool = False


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
    cpus: int = DEFAULT_CPUS
    memory: int = DEFAULT_MEMORY
    secrets_dir: str = ""
    release: bool = False
    name_prefix: str = DEFAULT_PREFIX
    derive_urls: bool = False

    @property
    def hostname(self):
        return f"{self.name_prefix}-{self.name}"

    @property
    def tag(self):
        return f"{self.name_prefix}-{self.role}"

    def secret_dir(self, root):
        relative = self.secrets_dir or f"secrets/vms/{self.name}"
        return resolve_path(root, relative)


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
        raise StratvmError(f"Unknown VM {name}.")

    def is_core(self, vm):
        name = vm.name if isinstance(vm, Vm) else vm
        return bool(self.lab.core_vm) and name == self.lab.core_vm

    def is_registry(self, vm):
        name = vm.name if isinstance(vm, Vm) else vm
        return bool(self.lab.registry_vm) and name == self.lab.registry_vm

    def require_core(self):
        if not self.lab.core_vm:
            raise StratvmError("This inventory has no core_vm.")
        return self.vm(self.lab.core_vm)

    def require_registry(self):
        if not self.lab.registry_vm:
            raise StratvmError("This inventory has no registry_vm.")
        return self.vm(self.lab.registry_vm)

    def host_for_platform(self, platform, hostname=""):
        matches = [
            host
            for host in self.hosts.values()
            if host.platform in {platform, schema.AUTO_PLATFORM}
        ]
        if hostname:
            named = [
                host for host in matches if host.hostname and _same_host(host.hostname, hostname)
            ]
            if len(named) == 1:
                return named[0]
        if len(matches) == 1:
            return matches[0]
        return None

    def box_pin(self, vm):
        """The box a VM boots and its pinned version. The version is empty when it floats."""
        box = vm.box or self.lab.box
        if vm.box_version:
            return box, vm.box_version
        if box == self.lab.box:
            return box, self.lab.box_version
        return box, ""

    def box_floats(self, vm):
        _box, version = self.box_pin(vm)
        return not version

    def floating_lab_box(self, vm):
        """The namespaced box this VM floats on, or empty."""
        box = vm.box or self.lab.box
        if self.box_floats(vm) and self.lab.owns_box(box):
            return box
        return ""

    def group(self, name):
        if name not in self.hosts:
            raise StratvmError(f"Unknown host group {name}.")
        return [item for item in self.vms if item.host == name]

    def package_dir(self, root, name):
        for item in self.python:
            if item.name == name:
                return _require_tree(root, item.path, package=True)
        raise StratvmError(f"Unknown python {name}.")

    def context_dir(self, root, relative):
        return _require_tree(root, relative, package=False)

    def guest_profiles(self, vm):
        names = []
        if self.is_core(vm):
            names.append("hub")
        if self.is_registry(vm):
            names.append("registry")
        if self.lab.core_vm:
            names.append("managed")
        return names

    def refresh_images(self):
        return tuple(item for item in self.images if item.refresh)


def _same_host(left, right):
    def short(value):
        return str(value).split(".", 1)[0].lower()

    return short(left) == short(right)


def load_inventory(path):
    """The inventory in a TOML file."""
    return build_inventory(_read_inventory(path))


def _read_inventory(path):
    """Parsed TOML from an inventory file."""
    path = Path(path)
    if not path.is_file():
        raise StratvmError(f"Missing {path}.")
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise StratvmError(f"{path} is not valid TOML: {exc}.") from exc


def parse_inventory(text):
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise StratvmError(f"The inventory is not valid TOML: {exc}.") from exc
    return build_inventory(raw)


def build_inventory(raw):
    """Build the inventory. schema.parse has already checked and filled every setting."""
    data = schema.parse(raw)
    lab = LabInfo(
        **data["lab"],
        guest=GuestLayout(**data["guest"]),
        provision_tag=data["tailscale"]["provision_tag"],
        schema_version=schema.SCHEMA_VERSION,
    )
    hosts = {}
    for name, entry in data["hosts"].items():
        ssh = entry.get("ssh", "")
        hosts[name] = Host(
            name=name,
            platform=entry["platform"],
            ssh=ssh,
            repo=entry.get("repo", ""),
            relay=entry.get("relay") or ssh,
            hostname=entry.get("hostname", ""),
        )
    vms = tuple(
        Vm(
            name=entry["name"],
            role=entry["role"],
            host=entry["host"],
            order=entry["order"],
            sync=entry["sync"],
            urls=tuple(entry.get("urls", ())),
            box=entry.get("box", ""),
            box_version=entry.get("box_version", ""),
            cpus=entry.get("cpus", DEFAULT_CPUS),
            memory=entry.get("memory", DEFAULT_MEMORY),
            secrets_dir=entry.get("secrets_dir") or f"secrets/vms/{entry['name']}",
            release=entry.get("release", False),
            name_prefix=lab.name_prefix,
            derive_urls="urls" not in entry,
        )
        for entry in data["vms"]
    )
    return Inventory(
        lab=lab,
        hosts=hosts,
        vms=vms,
        python=tuple(
            PythonPackage(name=entry["name"], path=entry.get("path") or entry["name"])
            for entry in data["python"]
        ),
        images=tuple(ImageBuild(**entry) for entry in data["images"]),
    )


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
        raise StratvmError(_clone_sibling(relative, Path(root).name))
    missing = path / "pyproject.toml" if package else path
    raise StratvmError(f"Missing {missing}.")


def machine_dir(root, name):
    return Path(root) / "vm" / "machines" / name


def find_root(start=None):
    current = Path(start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / "vm" / "inventory.toml").is_file():
            return candidate
    raise StratvmError("vm/inventory.toml was not found from the working directory.")


def locate_root(start=None):
    try:
        return find_root(start)
    except StratvmError:
        return None


def inventory_warnings(root, inventory):
    """Problems that do not stop the inventory from loading."""
    from stratvm.urls import stale_urls, vm_host

    found = []
    lab = inventory.lab
    key = "tailscale.tailnet"
    if lab.tailnet == schema.TAILNET_PLACEHOLDER:
        found.append(f"{key} is still {schema.TAILNET_PLACEHOLDER}. Set your tailnet name.")
    if lab.tailnet.lower().endswith(".ts.net"):
        found.append(f"{key} ends in .ts.net. Use {lab.tailnet[: -len('.ts.net')]} instead.")
    for vm in inventory.vms:
        for url in stale_urls(inventory, vm):
            found.append(f"{vm.name} URL {url} does not point at {vm_host(inventory, vm)}.")
        overlay = machine_dir(root, vm.name) / "overlay"
        if vm.sync == "mount" and overlay.is_dir():
            found.append(
                f'{vm.name} uses sync = "mount" and has {overlay.relative_to(root)}. '
                "Vagrant refuses that combination."
            )
    return found


def validate_lab(root):
    """Report inventory problems without writing files or using the network."""
    path = Path(root) / "vm" / "inventory.toml"
    inventory = load_inventory(path)
    for warning in inventory_warnings(root, inventory):
        print(f"Warning: {warning}")
    count = len(inventory.vms)
    noun = "VM" if count == 1 else "VMs"
    print(f"{path} is valid (schema version {inventory.lab.schema_version}, {count} {noun}).")
    return 0
