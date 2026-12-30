"""The lab inventory. Hostnames and tags are derived so the VMs cannot drift."""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from stratvm import schema
from stratvm.errors import StratvmError
from stratvm.schema import DEFAULT_NAME, setting


def resolve_path(root, value):
    """Repo-relative, absolute, or ~ paths. Resolved on this host."""
    raw = Path(str(value)).expanduser()
    if raw.is_absolute():
        return raw
    return Path(root) / raw


@dataclass(frozen=True)
class GuestLayout:
    slug: str = setting(
        DEFAULT_NAME, pattern=schema.SLUG, doc="Name used in paths inside the guest"
    )
    work_dir: str = setting(
        f"/work/{DEFAULT_NAME}",
        pattern=schema.WORK_DIR,
        required=False,
        doc="Where guest files live inside the VM",
    )
    compose_project: str = setting(
        DEFAULT_NAME,
        pattern=schema.COMPOSE_PROJECT,
        required=False,
        doc="Compose project. Its network is `<compose_project>_default`",
    )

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
    tailnet: str = setting(
        key="tailscale.tailnet", pattern=schema.TAILNET, doc="Tailnet name without `.ts.net`"
    )
    image_source: Literal["public", "registry"] = setting(
        key="registry.source",
        fallback="public",
        doc="Where `[[images]]` come from: `public` or `registry`",
    )
    box: str = setting(
        key="boxes.default",
        pattern=schema.BOX,
        fallback=schema.DEFAULT_BOX,
        doc="Box for VMs that name none, and the parent for box builds",
    )
    box_version: str = setting(
        key="boxes.version",
        pattern=schema.BOX_VERSION,
        required=False,
        doc="Pinned version of the default box. Without one, the box floats to the latest "
        "catalog version",
    )
    ghcr_domain: str = setting(
        key="registry.ghcr_domain",
        pattern=schema.REGISTRY_DOMAIN,
        fallback=schema.DEFAULT_GHCR_DOMAIN,
        doc="Registry for the authenticated login",
    )
    ghcr_user: str = setting(
        key="registry.ghcr_user",
        fallback="",
        doc="Username for that login. Required when a token exists",
    )
    core_vm: str = setting(fallback="", doc="VM that runs Komodo and Dozzle")
    registry_vm: str = setting(fallback="", doc="VM that runs the private registry")
    name_prefix: str = setting(
        DEFAULT_NAME,
        key="tailscale.name_prefix",
        pattern=schema.DNS_LABEL,
        doc="Prefix for hostnames and tags",
    )
    ghcr_token: str = setting(
        schema.DEFAULT_GHCR_TOKEN, key="registry.ghcr_token", doc="Path to the token file"
    )
    title: str = setting(DEFAULT_NAME, doc="Name shown by `stratvm status` and Komodo")
    box_namespace: str = setting(
        DEFAULT_NAME,
        key="boxes.namespace",
        pattern=schema.BOX_NAMESPACE,
        doc="Namespace of the boxes this lab builds and tracks",
    )
    image_namespace: str = setting(
        DEFAULT_NAME,
        key="registry.namespace",
        pattern=schema.IMAGE_NAMESPACE,
        doc="Path for images on the private registry",
    )
    guest: GuestLayout = GuestLayout()
    provision_tag: str = setting(
        schema.DEFAULT_PROVISION_TAG,
        key="tailscale.provision_tag",
        pattern=schema.TAG,
        doc="Tag that owns the guest tags created by `stratvm tailscale-client`",
    )
    box_url: str = setting(
        "", key="boxes.url", pattern=schema.HTTP_URL, doc="Fallback catalog URL for the default box"
    )
    public_boxes: str = setting(
        "",
        key="boxes.catalog",
        pattern=schema.HTTP_URL,
        fallback=schema.DEFAULT_CATALOG,
        keep_empty=True,
        doc='Public catalog base URL. `""` turns it off',
    )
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
    platform: Literal["darwin", "linux"] = setting(
        fallback=schema.AUTO_PLATFORM,
        doc="`darwin` or `linux`. Required when there are several hosts",
    )
    ssh: str = setting("", doc="SSH destination for commands sent to that host")
    repo: str = setting("", doc="Path of the lab checkout on that host")
    relay: str = setting(
        "", required=False, doc="SSH destination the core VM uses to reach that host"
    )
    hostname: str = setting("", doc="Machine hostname. Required when two hosts share a platform")


def _clone_sibling(relative, lab_name):
    for part in Path(relative).parts:
        if part not in {".", ".."}:
            return f"Clone {part} next to {lab_name}."
    return f"Clone the missing sibling next to {lab_name}."


@dataclass(frozen=True)
class PythonPackage:
    name: str = setting(doc="Name of a Python package to publish")
    path: str = setting(required=False, doc="Directory of that package")


@dataclass(frozen=True)
class ImageBuild:
    name: str = setting(
        pattern=schema.IMAGE_NAME,
        doc="Image name. Guests read its reference from `STRATVM_IMAGE_<NAME>`",
    )
    context: str = setting(doc="Docker build context")
    package: str = setting(doc="The `[[python]]` entry this image installs")
    dockerfile: str = setting("", doc="Dockerfile inside the context")
    ghcr: str = setting(
        "",
        pattern=schema.IMAGE,
        doc="Public image repository. Required when `registry.source` is `public`",
    )
    refresh: bool = setting(False, doc="Include this image in `host refresh`")


@dataclass(frozen=True)
class Vm:
    name: str = setting(pattern=schema.DNS_LABEL, doc="Unique VM name")
    role: str = setting(
        pattern=schema.DNS_LABEL,
        required=False,
        nonempty=True,
        doc="Label used in the Tailscale tag",
    )
    host: str = setting(
        required=False, doc="Host that runs the VM. Required when there are several hosts"
    )
    order: int = setting(required=False, doc="Start order. Lower numbers start first")
    sync: Literal["copy", "mount"] = setting(
        fallback="copy", doc="`copy` rsyncs files. `mount` shares them with the guest"
    )
    urls: tuple[str, ...] = setting(
        (),
        pattern=schema.VM_URL,
        required=False,
        doc='Browser URLs. An entry such as `"/notes/"` is expanded to this VM\'s address, '
        "and `[]` turns URLs off",
    )
    box: str = setting("", pattern=schema.BOX, doc="Box for this VM")
    box_version: str = setting(
        "",
        pattern=schema.BOX_VERSION,
        doc="Pinned version. Without one, the default box uses `boxes.version` and any other "
        "box floats",
    )
    cpus: int = setting(2, minimum=1, doc="Virtual CPUs")
    memory: int = setting(2048, minimum=1, doc="Memory in MiB")
    secrets_dir: str = setting("", required=False, doc="Directory of this VM's secrets")
    release: bool = setting(
        False, doc="Allows `host release` and `host refresh`. Needs a registry VM on the same host"
    )
    name_prefix: str = DEFAULT_NAME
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


# The dataclass behind each TOML section. LabInfo keys can name another section.
_MODELS = {
    "lab": LabInfo,
    "guest": GuestLayout,
    "hosts": Host,
    "vms": Vm,
    "python": PythonPackage,
    "images": ImageBuild,
}


def build_inventory(raw):
    """Build the inventory. schema.parse has already checked and filled every setting."""
    data = schema.parse(raw, _MODELS)
    return Inventory(
        lab=LabInfo(**data["lab"], guest=GuestLayout(**data["guest"])),
        hosts={name: Host(**entry) for name, entry in data["hosts"].items()},
        vms=tuple(Vm(**entry) for entry in data["vms"]),
        python=tuple(PythonPackage(**entry) for entry in data["python"]),
        images=tuple(ImageBuild(**entry) for entry in data["images"]),
    )


def inventory_schema():
    """The JSON Schema of the inventory file."""
    return schema.json_schema(_MODELS)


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
