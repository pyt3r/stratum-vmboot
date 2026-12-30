"""The lab inventory. Hostnames and tags are derived so the VMs cannot drift."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from stratvm import schema
from stratvm.errors import StratvmError

SYNCS = {"copy", "mount"}
IMAGE_SOURCES = {"ghcr", "registry"}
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
    stratvm_image: str
    stratvm_source: str
    stratvm_registry_image: str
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
    schema_version: int = 1

    def key(self, flat):
        """The inventory key for a setting, in the schema this lab uses."""
        return schema.key_name(flat, self.schema_version)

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

    def stratvm_for(self, vm):
        if self.stratvm_source == "registry" and vm.name == self.registry_vm:
            return "ghcr", self.stratvm_image
        if self.stratvm_source == "registry":
            return "registry", self.stratvm_registry_image
        return self.stratvm_source, self.stratvm_image

    def stratvm_fallback(self, vm):
        source, image = self.stratvm_for(vm)
        if source != "ghcr" or not self.stratvm_registry_image:
            return ""
        if self.stratvm_registry_image == image:
            return ""
        return self.stratvm_registry_image

    def public_catalog_url(self, box):
        if not self.public_boxes or not box:
            return ""
        return f"{self.public_boxes.rstrip('/')}/{box}.json"

    def registry_catalog_url(self, box):
        if not self.boxes_url or not box:
            return ""
        return f"{self.boxes_url}/{box}/catalog.json"

    def image_ref(self, spec):
        if self.image_source == "ghcr":
            if not spec.ghcr:
                raise StratvmError(f"Image {spec.name} needs a ghcr ref when image_source is ghcr.")
            image = spec.ghcr
            if image.endswith(":latest"):
                return image
            return f"{image}:latest"
        if not self.registry_host:
            raise StratvmError("image_source is registry, so registry_vm is required.")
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
        box, version = self.box_pin(vm)
        if version:
            return False
        # A legacy lab box with an empty version stays unpinned without update checks.
        return box != self.lab.box or self.lab.schema_version >= 2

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

    def stratvm_src(self, root):
        for item in self.python:
            if item.name == "stratvm":
                return resolve_path(root, item.path)
        return Path(root).parent / "stratvm" / "stratvm-package"


def _same_host(left, right):
    def short(value):
        return str(value).split(".", 1)[0].lower()

    return short(left) == short(right)


def load_inventory(path):
    return check_inventory(path)[0]


def read_inventory(path):
    """Parsed TOML from an inventory file."""
    path = Path(path)
    if not path.is_file():
        raise StratvmError(f"Missing {path}.")
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise StratvmError(f"{path} is not valid TOML: {exc}.") from exc


def check_inventory(path):
    """The inventory and the warnings found while reading it."""
    return build_inventory(read_inventory(path))


def parse_inventory(text):
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise StratvmError(f"The inventory is not valid TOML: {exc}.") from exc
    return build_inventory(raw)[0]


def build_inventory(raw):
    parsed = schema.parse(raw)
    return _build(parsed.data, parsed.version), parsed.warnings


def _build(data, version):
    raw_lab = data.get("lab") or {}
    raw_guest = data.get("guest") or {}
    raw_tailscale = data.get("tailscale") or {}
    try:
        guest = GuestLayout(
            slug=raw_guest.get("slug") or DEFAULT_GUEST_SLUG,
            work_dir=raw_guest.get("work_dir") or DEFAULT_WORK_DIR,
            compose_project=raw_guest.get("compose_project") or DEFAULT_COMPOSE_PROJECT,
        )
        lab = LabInfo(
            tailnet=raw_lab["tailnet"],
            stratvm_image=raw_lab["stratvm_image"],
            stratvm_source=raw_lab["stratvm_source"],
            stratvm_registry_image=raw_lab.get("stratvm_registry_image") or "",
            image_source=raw_lab.get("image_source") or "registry",
            box=raw_lab["box"],
            box_version=raw_lab["box_version"],
            box_url=raw_lab.get("box_url") or "",
            public_boxes=raw_lab.get("public_boxes") or "",
            ghcr_domain=raw_lab["ghcr_domain"],
            ghcr_user=raw_lab["ghcr_user"],
            core_vm=raw_lab.get("core_vm") or "",
            registry_vm=raw_lab.get("registry_vm") or "",
            name_prefix=raw_lab.get("name_prefix") or DEFAULT_PREFIX,
            ghcr_token=raw_lab.get("ghcr_token") or DEFAULT_GHCR_TOKEN,
            title=raw_lab.get("title") or DEFAULT_TITLE,
            box_namespace=raw_lab.get("box_namespace") or DEFAULT_BOX_NAMESPACE,
            image_namespace=raw_lab.get("image_namespace") or DEFAULT_IMAGE_NAMESPACE,
            guest=guest,
            provision_tag=raw_tailscale.get("provision_tag") or DEFAULT_PROVISION_TAG,
            schema_version=version,
        )
    except KeyError as exc:
        raise StratvmError(f"inventory lab is missing {exc.args[0]}.") from exc
    if lab.stratvm_source not in {"ghcr", "mount", "registry"}:
        raise StratvmError("stratvm_source must be ghcr, mount, or registry.")
    if lab.stratvm_source == "registry" and not lab.stratvm_registry_image:
        raise StratvmError("stratvm_registry_image is required when stratvm_source is registry.")
    if lab.image_source not in IMAGE_SOURCES:
        raise StratvmError("image_source must be ghcr or registry.")
    if not lab.guest.slug or "/" in lab.guest.slug:
        raise StratvmError("guest slug must be a single path segment.")
    if not lab.guest.work_dir.startswith("/"):
        raise StratvmError("guest work_dir must be an absolute path.")
    if not lab.guest.compose_project:
        raise StratvmError("guest compose_project is empty.")
    hosts = {}
    for name, raw in (data.get("hosts") or {}).items():
        ssh = raw.get("ssh", "")
        hosts[name] = Host(
            name=name,
            platform=raw["platform"],
            ssh=ssh,
            repo=raw.get("repo", ""),
            relay=raw.get("relay") or ssh,
            hostname=raw.get("hostname") or "",
        )
    vms = []
    for raw in data.get("vms") or []:
        try:
            vm = Vm(
                name=raw["name"],
                role=raw["role"],
                host=raw["host"],
                order=int(raw["order"]),
                sync=raw["sync"],
                urls=tuple(raw.get("urls") or ()),
                box=raw.get("box") or "",
                box_version=raw.get("box_version") or "",
                cpus=int(raw["cpus"]) if "cpus" in raw else DEFAULT_CPUS,
                memory=int(raw["memory"]) if "memory" in raw else DEFAULT_MEMORY,
                secrets_dir=raw.get("secrets_dir") or f"secrets/vms/{raw['name']}",
                release=bool(raw.get("release")),
                name_prefix=lab.name_prefix,
                derive_urls=version >= 2 and "urls" not in raw,
            )
        except KeyError as exc:
            raise StratvmError(f"inventory vms is missing {exc.args[0]}.") from exc
        if not vm.role:
            raise StratvmError(f"{vm.name} has an empty role.")
        if vm.sync not in SYNCS:
            raise StratvmError(f"{vm.name} has unknown sync {vm.sync}.")
        if vm.host not in hosts:
            raise StratvmError(f"{vm.name} is on unknown host {vm.host}.")
        if vm.cpus < 1:
            raise StratvmError(f"{vm.name} needs cpus of at least 1.")
        if vm.memory < 1:
            raise StratvmError(f"{vm.name} needs memory of at least 1.")
        vms.append(vm)
    names = [item.name for item in vms]
    if len(names) != len(set(names)):
        raise StratvmError("VM names must be unique.")
    if lab.core_vm and lab.core_vm not in names:
        raise StratvmError(f"core_vm {lab.core_vm} is not a VM.")
    if lab.registry_vm and lab.registry_vm not in names:
        raise StratvmError(f"registry_vm {lab.registry_vm} is not a VM.")
    _require_hostnames(hosts)
    _require_registry_setup(lab, vms)
    return Inventory(
        lab=lab,
        hosts=hosts,
        vms=tuple(vms),
        python=_load_python(data),
        images=_load_images(data),
    )


def _require_hostnames(hosts):
    by_platform = {}
    for host in hosts.values():
        by_platform.setdefault(host.platform, []).append(host)
    for platform, group in by_platform.items():
        if len(group) < 2:
            continue
        missing = [host.name for host in group if not host.hostname]
        if missing:
            names = ", ".join(missing)
            raise StratvmError(f"Hosts {names} share platform {platform}, so each needs hostname.")


def _require_registry_setup(lab, vms):
    boxes = [(vm.box or lab.box) for vm in vms]
    owned_without_public_catalog = not lab.public_boxes and any(lab.owns_box(box) for box in boxes)
    needs_registry = (
        lab.image_source == "registry"
        or lab.stratvm_source == "registry"
        or owned_without_public_catalog
        or any(vm.release for vm in vms)
    )
    if needs_registry and not lab.registry_vm:
        raise StratvmError("This inventory needs registry_vm.")
    if not lab.registry_vm:
        return
    registry_host = next(vm.host for vm in vms if vm.name == lab.registry_vm)
    for vm in vms:
        if vm.release and vm.host != registry_host:
            raise StratvmError(f"{vm.name} has release = true, so it must be on the registry host.")


def _load_named(data, key):
    rows = []
    seen = set()
    for raw in data.get(key) or []:
        try:
            name = raw["name"]
        except KeyError as exc:
            raise StratvmError(f"inventory {key} is missing name.") from exc
        if not name or name in seen:
            raise StratvmError(f"Invalid {key} entry {name}.")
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
        raise StratvmError(_clone_sibling(relative, Path(root).name))
    missing = path / "pyproject.toml" if package else path
    raise StratvmError(f"Missing {missing}.")


def _load_images(data):
    rows = []
    for raw in _load_named(data, "images"):
        try:
            context = raw["context"]
            package = raw["package"]
        except KeyError as exc:
            raise StratvmError(f"inventory images is missing {exc.args[0]}.") from exc
        if not context or not package:
            raise StratvmError(f"Image {raw['name']} needs a context and a package.")
        rows.append(
            ImageBuild(
                name=raw["name"],
                context=context,
                package=package,
                dockerfile=raw.get("dockerfile") or "",
                ghcr=raw.get("ghcr") or "",
                refresh=bool(raw.get("refresh")),
            )
        )
    images = tuple(rows)
    lab = data.get("lab") or {}
    if (lab.get("image_source") or "registry") == "ghcr":
        missing = [item.name for item in images if not item.ghcr]
        if missing:
            raise StratvmError(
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
    raise StratvmError("vm/inventory.toml was not found from the working directory.")


def locate_root(start=None):
    try:
        return find_root(start)
    except StratvmError:
        return None


def inventory_warnings(root, inventory, warnings=()):
    """Problems that do not stop the inventory from loading."""
    from stratvm.urls import stale_urls, vm_host

    found = list(warnings)
    lab = inventory.lab
    key = lab.key("tailnet")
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
    inventory, warnings = check_inventory(path)
    for warning in inventory_warnings(root, inventory, warnings):
        print(f"Warning: {warning}")
    count = len(inventory.vms)
    noun = "VM" if count == 1 else "VMs"
    print(f"{path} is valid (schema version {inventory.lab.schema_version}, {count} {noun}).")
    return 0
