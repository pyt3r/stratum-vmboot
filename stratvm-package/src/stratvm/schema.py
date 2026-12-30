"""The inventory schema. It flattens the sections into the settings inventory.py reads."""

import difflib
import re

from stratvm.errors import StratvmError

SCHEMA_VERSION = 0
TAILNET_PLACEHOLDER = "replace-with-tailnet"
DEFAULT_NAME = "stratvm"
DEFAULT_GHCR_DOMAIN = "ghcr.io"
DEFAULT_GHCR_TOKEN = "secrets/ghcr-token"
DEFAULT_PROVISION_TAG = "tag:cli-provisioned"
DEFAULT_BOX = "debian/trixie64"
DEFAULT_BOX_VERSION = "13.20260519.1"
DEFAULT_CATALOG = "https://pyt3r.github.io/stratvm/boxes"
DEFAULT_HOST = "local"
AUTO_PLATFORM = "auto"
PLATFORMS = ("darwin", "linux")
SYNCS = ("copy", "mount")

# (section, key) -> the flat lab key.
SETTINGS = {
    ("tailscale", "tailnet"): "tailnet",
    ("tailscale", "name_prefix"): "name_prefix",
    ("registry", "source"): "image_source",
    ("registry", "namespace"): "image_namespace",
    ("registry", "ghcr_domain"): "ghcr_domain",
    ("registry", "ghcr_user"): "ghcr_user",
    ("registry", "ghcr_token"): "ghcr_token",
    ("boxes", "default"): "box",
    ("boxes", "version"): "box_version",
    ("boxes", "url"): "box_url",
    ("boxes", "catalog"): "public_boxes",
    ("boxes", "namespace"): "box_namespace",
}
SOURCES = ("public", "registry")
LAB_KEYS = ("title", "core_vm", "registry_vm")
GUEST_KEYS = ("slug", "work_dir", "compose_project")
HOST_KEYS = ("platform", "ssh", "repo", "relay", "hostname")
PYTHON_KEYS = ("name", "path")
VM_KEYS = {
    "name": str,
    "role": str,
    "host": str,
    "order": int,
    "sync": str,
    "urls": list,
    "box": str,
    "box_version": str,
    "cpus": int,
    "memory": int,
    "secrets_dir": str,
    "release": bool,
}
IMAGE_KEYS = {
    "name": str,
    "context": str,
    "package": str,
    "dockerfile": str,
    "ghcr": str,
    "refresh": bool,
}
SECTIONS = ("lab", "guest", "tailscale", "registry", "boxes", "hosts", "vms", "python", "images")

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DNS_LABEL = re.compile(rf"^{_LABEL}$")
_DNS_NAME = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*$", re.IGNORECASE)
_TAG = re.compile(r"^tag:[A-Za-z0-9][A-Za-z0-9-]*$")
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_BOX = re.compile(rf"^{_PART}(?:/{_PART})+$")
_BOX_NAMESPACE = re.compile(rf"^{_PART}$")
_BOX_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
_DOMAIN = r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]+)?"
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_REGISTRY_DOMAIN = re.compile(rf"^{_DOMAIN}$")
_IMAGE_PATH = re.compile(rf"^{_COMPONENT}(?:/{_COMPONENT})*$")
_IMAGE = re.compile(
    rf"^(?:{_DOMAIN}/)?{_COMPONENT}(?:/{_COMPONENT})*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@[A-Za-z0-9_+.-]+:[A-Fa-f0-9]{32,})?$"
)
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_WORK_DIR = re.compile(r"^/[A-Za-z0-9_./-]*$")
_HTTP_URL = re.compile(r"^https?://[^\s/]+\S*$")

_TYPE_NAMES = {str: "a string", int: "an integer", bool: "true or false", list: "a list"}


def schema_version(data):
    supported = f"This stratvm supports schema_version = {SCHEMA_VERSION}."
    if "schema_version" not in data:
        raise StratvmError(f"schema_version is required. {supported}")
    version = data["schema_version"]
    if not _has_type(version, int) or version != SCHEMA_VERSION:
        raise StratvmError(f"Unsupported schema_version {version!r}. {supported}")
    return version


def parse(data):
    """Check parsed TOML and return flat settings."""
    schema_version(data)
    return _Parser(data).parse()


def _strings(keys):
    return dict.fromkeys(keys, str)


def _unknown(where, key, known):
    name = f"{where}.{key}" if where else key
    close = difflib.get_close_matches(key, list(known), n=1)
    hint = f" Did you mean {close[0]}?" if close else ""
    return f"Unknown key {name}.{hint}"


def _has_type(value, kind):
    if kind is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, kind)


class _Parser:
    def __init__(self, data):
        self.raw = data
        self.errors = []

    def error(self, message):
        self.errors.append(message)

    def table(self, value, where, known):
        """Known, well-typed entries of one table."""
        if not isinstance(value, dict):
            self.error(f"{where} must be a table, written [{where}].")
            return {}
        kept = {}
        for key, item in value.items():
            kind = known.get(key)
            if kind is None:
                self.error(_unknown(where, key, known))
            elif not _has_type(item, kind):
                self.error(f"{where}.{key} must be {_TYPE_NAMES[kind]}.")
            elif kind is list and not all(isinstance(entry, str) for entry in item):
                self.error(f"{where}.{key} must be a list of strings.")
            else:
                kept[key] = item
        return kept

    def rows(self, section, known):
        rows = self.raw.get(section, [])
        if not isinstance(rows, list):
            self.error(f"{section} must be a list of tables, written [[{section}]].")
            return []
        found = []
        for index, row in enumerate(rows):
            name = row.get("name") if isinstance(row, dict) else None
            where = f"{section}.{name}" if isinstance(name, str) and name else f"{section}[{index}]"
            found.append((where, self.table(row, where, known), row))
        return found

    def require(self, table, raw, where, key):
        if table.get(key):
            return True
        if key in table:
            self.error(f"{where}.{key} is empty.")
        elif not (isinstance(raw, dict) and key in raw):
            self.error(f"{where}.{key} is required.")
        return False

    def match(self, value, pattern, where, expected):
        if value and not pattern.match(value):
            self.error(f"{where} {value!r} is not {expected}.")
            return False
        return True

    def dns(self, value, where):
        return self.match(
            value, _DNS_LABEL, where, "a DNS-safe name (lowercase letters, digits, and hyphens)"
        )

    def box(self, value, where):
        self.match(value, _BOX, where, "a box name such as stratvm/agent")

    def box_version(self, value, where):
        self.match(value, _BOX_VERSION, where, "a box version")

    def image(self, value, where):
        self.match(value, _IMAGE, where, "an image reference such as owner/name:tag")

    def parse(self):
        for key in self.raw:
            if key != "schema_version" and key not in SECTIONS:
                self.error(_unknown("", key, ("schema_version", *SECTIONS)))
        lab, tailscale = self.settings()
        guest = self.guest()
        hosts = self.hosts()
        vms, names = self.vms(hosts, lab)
        for key in ("core_vm", "registry_vm"):
            if lab[key] and lab[key] not in names:
                self.error(f"lab.{key} {lab[key]} is not a VM.")
        self.registry_setup(lab, vms)
        python = self.python()
        images = self.images(lab, {row["name"] for row in python})
        if self.errors:
            if len(self.errors) == 1:
                raise StratvmError(self.errors[0])
            lines = "\n".join(f"  - {message}" for message in self.errors)
            raise StratvmError(f"The inventory has {len(self.errors)} problems:\n{lines}")
        data = {
            "lab": lab,
            "tailscale": tailscale,
            "guest": guest,
            "hosts": hosts,
            "vms": vms,
            "python": python,
            "images": images,
        }
        return data

    def settings(self):
        raw_lab = self.table(self.raw.get("lab", {}), "lab", _strings(LAB_KEYS))
        sections = {}
        for section in ("tailscale", "registry", "boxes"):
            keys = [key for (owner, key) in SETTINGS if owner == section]
            if section == "tailscale":
                keys.append("provision_tag")
            sections[section] = self.table(self.raw.get(section, {}), section, _strings(keys))
        given = {
            flat: sections[section][key]
            for (section, key), flat in SETTINGS.items()
            if key in sections[section]
        }

        def get(flat, default=""):
            return given.get(flat) or default

        self.require(sections["tailscale"], self.raw.get("tailscale", {}), "tailscale", "tailnet")
        tailnet = get("tailnet")
        self.match(tailnet, _DNS_NAME, "tailscale.tailnet", "a DNS-safe tailnet name")
        self.dns(get("name_prefix"), "tailscale.name_prefix")

        source = get("image_source", "public")
        if source not in SOURCES:
            self.error(f"registry.source {source!r} must be public or registry.")
        self.match(get("image_namespace"), _IMAGE_PATH, "registry.namespace", "an image namespace")
        self.match(get("ghcr_domain"), _REGISTRY_DOMAIN, "registry.ghcr_domain", "a domain")

        box = get("box", DEFAULT_BOX)
        self.box(box, "boxes.default")
        self.box_version(get("box_version"), "boxes.version")
        self.match(get("box_namespace"), _BOX_NAMESPACE, "boxes.namespace", "a box namespace")
        self.match(get("box_url"), _HTTP_URL, "boxes.url", "an http or https URL")
        self.match(get("public_boxes"), _HTTP_URL, "boxes.catalog", "an http or https URL")
        default_version = DEFAULT_BOX_VERSION if box == DEFAULT_BOX else ""

        tag = sections["tailscale"].get("provision_tag") or DEFAULT_PROVISION_TAG
        self.match(tag, _TAG, "tailscale.provision_tag", "a Tailscale tag such as tag:name")

        lab = {
            "title": raw_lab.get("title") or DEFAULT_NAME,
            "core_vm": raw_lab.get("core_vm", ""),
            "registry_vm": raw_lab.get("registry_vm", ""),
            "tailnet": tailnet,
            "name_prefix": get("name_prefix", DEFAULT_NAME),
            "image_source": source,
            "image_namespace": get("image_namespace", DEFAULT_NAME),
            "ghcr_domain": get("ghcr_domain", DEFAULT_GHCR_DOMAIN),
            "ghcr_user": get("ghcr_user"),
            "ghcr_token": get("ghcr_token", DEFAULT_GHCR_TOKEN),
            "box": box,
            "box_version": get("box_version", default_version),
            "box_url": get("box_url"),
            "public_boxes": given.get("public_boxes", DEFAULT_CATALOG),
            "box_namespace": get("box_namespace", DEFAULT_NAME),
        }
        return lab, {"provision_tag": tag}

    def guest(self):
        raw = self.table(self.raw.get("guest", {}), "guest", _strings(GUEST_KEYS))
        slug = raw.get("slug") or DEFAULT_NAME
        work_dir = raw.get("work_dir") or f"/work/{slug}"
        project = raw.get("compose_project") or slug
        expected = "a single path segment (lowercase letters, digits, - and _)"
        self.match(slug, _SLUG, "guest.slug", expected)
        if raw.get("compose_project"):
            self.match(project, _SLUG, "guest.compose_project", "a Compose project name")
        if raw.get("work_dir"):
            self.match(work_dir, _WORK_DIR, "guest.work_dir", "an absolute path")
        return {"slug": slug, "work_dir": work_dir, "compose_project": project}

    def hosts(self):
        raw = self.raw.get("hosts", {})
        if not isinstance(raw, dict):
            self.error("hosts must be a table, written [hosts.<name>].")
            return {DEFAULT_HOST: {"platform": AUTO_PLATFORM}}
        if not raw:
            return {DEFAULT_HOST: {"platform": AUTO_PLATFORM}}
        hosts = {}
        by_platform = {}
        for name, entry in raw.items():
            where = f"hosts.{name}"
            self.dns(name, "Host name")
            host = self.table(entry, where, _strings(HOST_KEYS))
            platform = host.get("platform") or AUTO_PLATFORM
            mistyped = isinstance(entry, dict) and "platform" in entry and "platform" not in host
            if len(raw) > 1 and platform == AUTO_PLATFORM:
                if not mistyped:
                    self.error(
                        f"{where}.platform must be darwin or linux when the lab has several hosts."
                    )
            elif platform not in (*PLATFORMS, AUTO_PLATFORM):
                self.error(f"{where}.platform {platform!r} must be darwin or linux.")
            else:
                by_platform.setdefault(platform, []).append(name)
            hosts[name] = {**host, "platform": platform}
        for platform, group in by_platform.items():
            missing = [name for name in group if not hosts[name].get("hostname")]
            if len(group) > 1 and missing:
                self.error(
                    f"Hosts {', '.join(missing)} share platform {platform}, so each needs hostname."
                )
        return hosts

    def vms(self, hosts, lab):
        vms = []
        names = set()
        only = next(iter(hosts)) if len(hosts) == 1 else ""
        prefix = lab["name_prefix"]
        for index, (where, vm, raw) in enumerate(self.rows("vms", VM_KEYS)):
            if not self.require(vm, raw, where, "name"):
                continue
            name = vm["name"]
            if name in names:
                self.error(f"VM name {name} is used more than once.")
            names.add(name)
            if self.dns(name, f"{where}.name") and len(f"{prefix}-{name}") > 63:
                self.error(f"{where}: hostname {prefix}-{name} is longer than 63 characters.")
            if "role" in vm and self.require(vm, raw, where, "role"):
                self.dns(vm["role"], f"{where}.role")
            host = vm.get("host") or only
            if not host:
                if "host" not in raw:
                    self.error(f"{where}.host is required when the lab has several hosts.")
            elif host not in hosts:
                self.error(f"{where}.host {host} is not a host.")
            sync = vm.get("sync") or "copy"
            if sync not in SYNCS:
                self.error(f"{where}.sync {sync!r} must be copy or mount.")
            for key in ("cpus", "memory"):
                if key in vm and vm[key] < 1:
                    self.error(f"{where}.{key} must be at least 1.")
            self.box(vm.get("box"), f"{where}.box")
            self.box_version(vm.get("box_version"), f"{where}.box_version")
            for url in vm.get("urls", []):
                if not (url.startswith("/") or _HTTP_URL.match(url)):
                    self.error(
                        f"{where}.urls entry {url!r} must start with /, http://, or https://."
                    )
            vms.append(
                {
                    **vm,
                    "role": vm.get("role") or name,
                    "host": host,
                    "order": vm.get("order", (index + 1) * 10),
                    "sync": sync,
                }
            )
        return vms, names

    def registry_setup(self, lab, vms):
        registry = lab["registry_vm"]
        if not registry:
            reasons = []
            if lab["image_source"] == "registry":
                reasons.append('registry.source = "registry"')
            owned = lab["box_namespace"] + "/"
            if not lab["public_boxes"] and any(
                (vm.get("box") or lab["box"]).startswith(owned) for vm in vms
            ):
                reasons.append(f'a {owned}* box with boxes.catalog = ""')
            if any(vm.get("release") for vm in vms):
                reasons.append("release = true")
            if reasons:
                self.error(f"lab.registry_vm is required for {', '.join(reasons)}.")
            return
        registry_host = next((vm["host"] for vm in vms if vm["name"] == registry), None)
        for vm in vms:
            if registry_host and vm.get("release") and vm["host"] != registry_host:
                self.error(f"{vm['name']} has release = true, so it must be on the registry host.")

    def named(self, section, known):
        seen = set()
        for where, row, raw in self.rows(section, known):
            if not self.require(row, raw, where, "name"):
                continue
            if row["name"] in seen:
                self.error(f"{section} name {row['name']} is used more than once.")
                continue
            seen.add(row["name"])
            yield where, row, raw

    def python(self):
        return [row for _where, row, _raw in self.named("python", _strings(PYTHON_KEYS))]

    def images(self, lab, packages):
        images = []
        for where, row, raw in self.named("images", IMAGE_KEYS):
            self.match(row["name"], _IMAGE_PATH, f"{where}.name", "an image name")
            self.require(row, raw, where, "context")
            if self.require(row, raw, where, "package") and row["package"] not in packages:
                self.error(f"{where}.package {row['package']} is not in [[python]].")
            self.image(row.get("ghcr"), f"{where}.ghcr")
            if lab["image_source"] == "public" and not row.get("ghcr"):
                self.error(f'{where}.ghcr is required when registry.source is "public".')
            images.append(row)
        return images
