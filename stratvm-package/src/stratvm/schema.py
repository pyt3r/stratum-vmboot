"""Field rules declared on dataclasses, the checker that applies them, and the inventory rules."""

import difflib
import re
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from functools import cache
from typing import Literal, get_args, get_origin, get_type_hints

from stratvm.errors import StratvmError

SCHEMA_VERSION = 0
SCHEMA_URL = "https://pyt3r.com/stratvm/inventory.schema.json"
TAILNET_PLACEHOLDER = "replace-with-tailnet"
DEFAULT_NAME = "stratvm"
DEFAULT_GHCR_DOMAIN = "ghcr.io"
DEFAULT_GHCR_TOKEN = "secrets/ghcr-token"
DEFAULT_PROVISION_TAG = "tag:cli-provisioned"
DEFAULT_BOX = "debian/trixie64"
DEFAULT_BOX_VERSION = "13.20260519.1"
DEFAULT_CATALOG = "https://pyt3r.com/stratvm/boxes"
DEFAULT_HOST = "local"
AUTO_PLATFORM = "auto"

SECTIONS = ("lab", "guest", "tailscale", "registry", "boxes", "hosts", "vms", "python", "images")
_ROWS = ("vms", "python", "images")


@dataclass(frozen=True)
class Pattern:
    """A regex and what it describes, for messages such as "'x' is not a box version."."""

    regex: re.Pattern
    expected: str = ""
    message: str = "{where} {value!r} is not {expected}."

    def matches(self, value):
        return bool(self.regex.match(value))

    def error(self, where, value):
        return self.message.format(where=where, value=value, expected=self.expected)


def _pattern(body, expected="", flags=0, **kwargs):
    return Pattern(re.compile(f"^{body}$", flags), expected, **kwargs)


_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_DOMAIN = r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]+)?"
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_SLUG = r"[a-z0-9][a-z0-9_-]*"
_URL = r"https?://[^\s/]+\S*"

DNS_LABEL = _pattern(_LABEL, "a DNS-safe name (lowercase letters, digits, and hyphens)")
TAILNET = _pattern(rf"{_LABEL}(?:\.{_LABEL})*", "a DNS-safe tailnet name", re.IGNORECASE)
TAG = _pattern(r"tag:[A-Za-z0-9][A-Za-z0-9-]*", "a Tailscale tag such as tag:name")
BOX = _pattern(rf"{_PART}(?:/{_PART})+", "a box name such as stratvm/agent")
BOX_NAMESPACE = _pattern(_PART, "a box namespace")
BOX_VERSION = _pattern(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", "a box version")
REGISTRY_DOMAIN = _pattern(_DOMAIN, "a domain")
IMAGE_NAMESPACE = _pattern(rf"{_COMPONENT}(?:/{_COMPONENT})*", "an image namespace")
IMAGE_NAME = _pattern(rf"{_COMPONENT}(?:/{_COMPONENT})*", "an image name")
IMAGE = _pattern(
    rf"(?:{_DOMAIN}/)?{_COMPONENT}(?:/{_COMPONENT})*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@[A-Za-z0-9_+.-]+:[A-Fa-f0-9]{32,})?",
    "an image reference such as owner/name:tag",
)
SLUG = _pattern(_SLUG, "a single path segment (lowercase letters, digits, - and _)")
COMPOSE_PROJECT = _pattern(_SLUG, "a Compose project name")
WORK_DIR = _pattern(r"/[A-Za-z0-9_./-]*", "an absolute path")
HTTP_URL = _pattern(_URL, "an http or https URL")
VM_URL = _pattern(
    rf"(?:/[\s\S]*|{_URL})",
    message="{where} entry {value!r} must start with /, http://, or https://.",
)

_TYPE_NAMES = {
    str: "a string",
    int: "an integer",
    bool: "true or false",
    list: "a list",
    dict: "an object",
}
_META = "stratvm.setting"


def setting(
    default=MISSING,
    *,
    pattern=None,
    minimum=None,
    required=None,
    nonempty=False,
    key="",
    keep_empty=False,
    fallback=MISSING,
    doc="",
):
    """A dataclass field that is read from a config file. Other fields are internal.

    A field with no default is required. required=False leaves an unset field out, so the
    parser can derive it. fallback is the value for an unset key when that differs from the
    constructor default, and it is accepted even when it is not one of the Literal choices.
    """
    rules = {
        "pattern": pattern,
        "minimum": minimum,
        "required": required,
        "nonempty": nonempty,
        "key": key,
        "keep_empty": keep_empty,
        "fallback": fallback,
        "doc": doc,
    }
    if isinstance(default, dict):
        return field(default_factory=lambda: dict(default), metadata={_META: rules})
    return field(default=default, metadata={_META: rules})


@dataclass(frozen=True)
class _Spec:
    attr: str
    section: str
    key: str
    kind: type
    choices: tuple
    default: object
    required: bool
    pattern: Pattern | None
    minimum: int | None
    nonempty: bool
    keep_empty: bool
    doc: str
    item: type | None = None

    @property
    def allows_empty(self):
        return not (self.required or self.nonempty)


@cache
def _specs(model, home=""):
    """The declared settings of one dataclass."""
    hints = get_type_hints(model)
    specs = []
    for item in fields(model):
        rules = item.metadata.get(_META)
        if rules is None:
            continue
        kind, choices, inner = _kind(hints[item.name])
        section, _, key = rules["key"].rpartition(".")
        default = item.default if rules["fallback"] is MISSING else rules["fallback"]
        if default is MISSING and item.default_factory is not MISSING:
            default = item.default_factory()
        required = rules["required"]
        if required is None:
            required = default is MISSING
        elif not required and rules["fallback"] is MISSING:
            default = MISSING
        specs.append(
            _Spec(
                attr=item.name,
                section=section or home,
                key=key or item.name,
                kind=kind,
                choices=choices,
                default=default,
                required=required,
                pattern=rules["pattern"],
                minimum=rules["minimum"],
                nonempty=rules["nonempty"],
                keep_empty=rules["keep_empty"],
                doc=rules["doc"],
                item=inner,
            )
        )
    return tuple(specs)


def _kind(hint):
    """(container or scalar type, choices, type held by a list or map)."""
    args = get_args(hint)
    if hint in (str, int, bool, dict):
        return hint, (), None
    if hint == dict[str, str]:
        return dict, (), str
    if get_origin(hint) is tuple and len(args) == 2 and args[1] is Ellipsis:
        if args[0] in (str, dict) or is_dataclass(args[0]):
            return list, (), args[0]
    if get_origin(hint) is Literal and all(isinstance(arg, str) for arg in args):
        return str, args, None
    raise TypeError(f"Unsupported setting type {hint!r}.")


def _sections(models):
    """TOML section -> {TOML key: spec}."""
    sections = {section: {} for section in SECTIONS}
    for home, model in models.items():
        for spec in _specs(model, home):
            sections[spec.section][spec.key] = spec
    return sections


def _table(specs):
    return {spec.key: spec for spec in specs}


def schema_version(data):
    supported = f"This stratvm supports schema_version = {SCHEMA_VERSION}."
    if "schema_version" not in data:
        raise StratvmError(f"schema_version is required. {supported}")
    version = data["schema_version"]
    if not _has_type(version, int) or version != SCHEMA_VERSION:
        raise StratvmError(f"Unsupported schema_version {version!r}. {supported}")
    return version


def parse(data, models):
    """Check parsed TOML against the dataclasses in models and return constructor arguments."""
    schema_version(data)
    return _Parser(data, _sections(models)).parse()


def check(model, data, where="settings"):
    """Check one table against one dataclass. Returns (values, errors)."""
    parser = _Parser({}, {})
    known = _table(_specs(model))
    values = parser.check(parser.table(data, where, known), data, where, known)
    return values, parser.errors


def check_json(model, data):
    """Check a parsed JSON object against one dataclass. Returns (instance or None, errors)."""
    parser = _Parser({}, {}, json=True)
    value = parser.load(model, data, "")
    return (None if parser.errors else value), parser.errors


def report(errors, subject):
    """Raise one error for every problem found."""
    if len(errors) == 1:
        raise StratvmError(errors[0])
    if errors:
        lines = "\n".join(f"  - {message}" for message in errors)
        raise StratvmError(f"{subject} has {len(errors)} problems:\n{lines}")


def _join(where, key):
    return f"{where}.{key}" if where else key


def _unknown(where, key, known):
    name = _join(where, key)
    close = difflib.get_close_matches(key, list(known), n=1)
    hint = f" Did you mean {close[0]}?" if close else ""
    return f"Unknown key {name}.{hint}"


def _has_type(value, kind):
    if kind is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, kind)


def _given(raw, key):
    return isinstance(raw, dict) and key in raw


class _Parser:
    def __init__(self, data, sections, json=False):
        self.json = json
        self.raw = data
        self.sections = sections
        self.errors = []

    def error(self, message):
        self.errors.append(message)

    # Generic field checks

    def table(self, value, where, known):
        """Known, well-typed entries of one table."""
        if not isinstance(value, dict):
            if self.json:
                self.error(f"{where or 'The file'} must be an object.")
            else:
                self.error(f"{where} must be a table, written [{where}].")
            return {}
        kept = {}
        for key, item in value.items():
            spec = known.get(key)
            name = _join(where, key)
            if spec is None:
                self.error(_unknown(where, key, known))
            elif not _has_type(item, spec.kind):
                self.error(f"{name} must be {_TYPE_NAMES[spec.kind]}.")
            elif spec.item is str and spec.kind is list:
                if all(isinstance(entry, str) for entry in item):
                    kept[key] = item
                else:
                    self.error(f"{name} must be a list of strings.")
            elif spec.item is dict and not all(isinstance(entry, dict) for entry in item):
                self.error(f"{name} must be a list of objects.")
            elif spec.item is str and not all(isinstance(v, str) for v in item.values()):
                self.error(f"{name} must map names to strings.")
            else:
                kept[key] = item
        return kept

    def load(self, model, data, where):
        known = _table(_specs(model))
        if not isinstance(data, dict):
            self.table(data, where, known)
            return None
        values = self.check(self.table(data, where, known), data, where, known)
        for spec in known.values():
            if is_dataclass(spec.item):
                name = _join(where, spec.key)
                values[spec.attr] = tuple(
                    self.load(spec.item, entry, f"{name}[{index}]")
                    for index, entry in enumerate(values.get(spec.attr, ()))
                )
        return None if self.errors else model(**values)

    def rows(self, section):
        rows = self.raw.get(section, [])
        if not isinstance(rows, list):
            self.error(f"{section} must be a list of tables, written [[{section}]].")
            return []
        found = []
        for index, row in enumerate(rows):
            name = row.get("name") if isinstance(row, dict) else None
            where = f"{section}.{name}" if isinstance(name, str) and name else f"{section}[{index}]"
            found.append((where, self.table(row, where, self.sections[section]), row))
        return found

    def require(self, table, raw, where, key):
        if table.get(key):
            return True
        if key in table:
            self.error(f"{where}.{key} is empty.")
        elif not _given(raw, key):
            self.error(f"{where}.{key} is required.")
        return False

    def match(self, value, pattern, where):
        if value and not pattern.matches(value):
            self.error(pattern.error(where, value))
            return False
        return True

    def check(self, table, raw, where, known):
        """Apply each field's rules. Invalid values stay, so cross-field rules still see them."""
        values = {}
        for key, spec in known.items():
            name = _join(where, key)
            if spec.required and not self.require(table, raw, where, key):
                if spec.kind is str:
                    values[spec.attr] = ""
                continue
            if key in table:
                value = table[key]
                if spec.nonempty and not self.require(table, raw, where, key):
                    continue
                if value != "" or spec.keep_empty:
                    self.validate(spec, value, name)
                    values[spec.attr] = tuple(value) if spec.kind is list else value
                    continue
            if spec.default is not MISSING:
                values[spec.attr] = spec.default
        return values

    def validate(self, spec, value, where):
        if spec.choices and value not in spec.choices and value != spec.default:
            self.error(f"{where} {value!r} must be {' or '.join(spec.choices)}.")
        if spec.minimum is not None and value < spec.minimum:
            self.error(f"{where} must be at least {spec.minimum}.")
        if spec.pattern is None:
            return
        if spec.kind is list:
            for entry in value:
                if not spec.pattern.matches(entry):
                    self.error(spec.pattern.error(where, entry))
        else:
            self.match(value, spec.pattern, where)

    def section(self, name):
        known = self.sections[name]
        raw = self.raw.get(name, {})
        return self.check(self.table(raw, name, known), raw, name, known)

    # Cross-field rules and derived defaults

    def parse(self):
        for key in self.raw:
            if key != "schema_version" and key not in SECTIONS:
                self.error(_unknown("", key, ("schema_version", *SECTIONS)))
        lab = self.settings()
        guest = self.guest()
        hosts = self.hosts()
        vms, names = self.vms(hosts, lab)
        for key in ("core_vm", "registry_vm"):
            if lab[key] and lab[key] not in names:
                self.error(f"lab.{key} {lab[key]} is not a VM.")
        self.registry_setup(lab, vms)
        python = self.python()
        images = self.images(lab, {row["name"] for row in python})
        report(self.errors, "The inventory")
        return {
            "lab": lab,
            "guest": guest,
            "hosts": hosts,
            "vms": vms,
            "python": python,
            "images": images,
        }

    def settings(self):
        lab = {}
        for section in ("lab", "tailscale", "registry", "boxes"):
            lab.update(self.section(section))
        pinned = DEFAULT_BOX_VERSION if lab["box"] == DEFAULT_BOX else ""
        lab.setdefault("box_version", pinned)
        return lab

    def guest(self):
        guest = self.section("guest")
        guest.setdefault("work_dir", f"/work/{guest['slug']}")
        guest.setdefault("compose_project", guest["slug"])
        return guest

    def hosts(self):
        known = self.sections["hosts"]
        raw = self.raw.get("hosts", {})
        if not isinstance(raw, dict):
            self.error("hosts must be a table, written [hosts.<name>].")
            raw = {}
        if not raw:
            return {DEFAULT_HOST: {"name": DEFAULT_HOST, **self.check({}, {}, "", known)}}
        hosts = {}
        by_platform = {}
        for name, entry in raw.items():
            where = f"hosts.{name}"
            self.match(name, DNS_LABEL, "Host name")
            table = self.table(entry, where, known)
            host = self.check(table, entry, where, known)
            platform = host["platform"]
            if len(raw) > 1 and platform == AUTO_PLATFORM:
                if not (_given(entry, "platform") and "platform" not in table):
                    self.error(
                        f"{where}.platform must be darwin or linux when the lab has several hosts."
                    )
            elif platform in (*known["platform"].choices, AUTO_PLATFORM):
                by_platform.setdefault(platform, []).append(name)
            host.setdefault("relay", host["ssh"])
            hosts[name] = {"name": name, **host}
        for platform, group in by_platform.items():
            missing = [name for name in group if not hosts[name].get("hostname")]
            if len(group) > 1 and missing:
                self.error(
                    f"Hosts {', '.join(missing)} share platform {platform}, so each needs hostname."
                )
        return hosts

    def vms(self, hosts, lab):
        known = self.sections["vms"]
        vms = []
        names = set()
        only = next(iter(hosts)) if len(hosts) == 1 else ""
        prefix = lab["name_prefix"]
        for index, (where, table, raw) in enumerate(self.rows("vms")):
            if not self.require(table, raw, where, "name"):
                continue
            vm = self.check(table, raw, where, known)
            name = vm["name"]
            if name in names:
                self.error(f"VM name {name} is used more than once.")
            names.add(name)
            if DNS_LABEL.matches(name) and len(f"{prefix}-{name}") > 63:
                self.error(f"{where}: hostname {prefix}-{name} is longer than 63 characters.")
            host = vm.get("host") or only
            if not host:
                if "host" not in raw:
                    self.error(f"{where}.host is required when the lab has several hosts.")
            elif host not in hosts:
                self.error(f"{where}.host {host} is not a host.")
            vm.setdefault("role", name)
            vm.setdefault("order", (index + 1) * 10)
            vm.setdefault("secrets_dir", f"secrets/vms/{name}")
            vm["derive_urls"] = "urls" not in vm
            vm.setdefault("urls", ())
            vms.append({**vm, "host": host, "name_prefix": prefix})
        return vms, names

    def registry_setup(self, lab, vms):
        registry = lab["registry_vm"]
        if not registry:
            reasons = []
            if lab["image_source"] == "registry":
                reasons.append('registry.source = "registry"')
            owned = lab["box_namespace"] + "/"
            if not lab["public_boxes"] and any(
                (vm["box"] or lab["box"]).startswith(owned) for vm in vms
            ):
                reasons.append(f'a {owned}* box with boxes.catalog = ""')
            if any(vm["release"] for vm in vms):
                reasons.append("release = true")
            if reasons:
                self.error(f"lab.registry_vm is required for {', '.join(reasons)}.")
            return
        registry_host = next((vm["host"] for vm in vms if vm["name"] == registry), None)
        for vm in vms:
            if registry_host and vm["release"] and vm["host"] != registry_host:
                self.error(f"{vm['name']} has release = true, so it must be on the registry host.")

    def named(self, section):
        seen = set()
        for where, table, raw in self.rows(section):
            if not self.require(table, raw, where, "name"):
                continue
            if table["name"] in seen:
                self.error(f"{section} name {table['name']} is used more than once.")
                continue
            seen.add(table["name"])
            yield where, self.check(table, raw, where, self.sections[section])

    def python(self):
        return [{"path": row["name"], **row} for _where, row in self.named("python")]

    def images(self, lab, packages):
        images = []
        for where, row in self.named("images"):
            if row["package"] and row["package"] not in packages:
                self.error(f"{where}.package {row['package']} is not in [[python]].")
            if lab["image_source"] == "public" and not row["ghcr"]:
                self.error(f'{where}.ghcr is required when registry.source is "public".')
            images.append(row)
        return images


# JSON Schema

_JSON_TYPES = {str: "string", int: "integer", bool: "boolean", list: "array", dict: "object"}


def json_schema(models):
    """A draft-07 JSON Schema of the declared fields. Cross-field rules stay in parse."""
    properties = {
        "schema_version": {
            "type": "integer",
            "enum": [SCHEMA_VERSION],
            "description": f"Must be `{SCHEMA_VERSION}`",
        }
    }
    required = ["schema_version"]
    for section, known in _sections(models).items():
        table = _object_schema(known)
        if section == "hosts":
            properties[section] = {
                "type": "object",
                "propertyNames": {"pattern": _json_pattern(DNS_LABEL)},
                "additionalProperties": table,
            }
        elif section in _ROWS:
            properties[section] = {"type": "array", "items": table}
        else:
            properties[section] = table
            if "required" in table:
                required.append(section)
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": SCHEMA_URL,
        "title": "stratvm inventory",
        "description": "vm/inventory.toml. `stratvm validate` also checks rules across keys.",
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def document_schema(model, url, title, description):
    """A draft-07 JSON Schema of one JSON document."""
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": url,
        "title": title,
        "description": description,
        **_object_schema(_table(_specs(model))),
    }


def _object_schema(known):
    table = {
        "type": "object",
        "properties": {key: _field_schema(spec) for key, spec in known.items()},
        "additionalProperties": False,
    }
    required = [key for key, spec in known.items() if spec.required]
    if required:
        table["required"] = required
    return table


def _field_schema(spec):
    found = {"type": _JSON_TYPES[spec.kind]}
    if spec.doc:
        found["description"] = spec.doc
    static = spec.default is not MISSING and spec.default not in ("", (), {})
    if spec.choices:
        choices = list(spec.choices)
        if static and spec.default not in choices:
            choices.append(spec.default)
        if spec.allows_empty:
            choices.append("")
        found["enum"] = choices
    elif spec.kind is list:
        if is_dataclass(spec.item):
            found["items"] = _object_schema(_table(_specs(spec.item)))
        else:
            found["items"] = {"type": _JSON_TYPES[spec.item]}
            if spec.pattern:
                found["items"]["pattern"] = _json_pattern(spec.pattern)
    elif spec.kind is dict and spec.item is str:
        found["additionalProperties"] = {"type": "string"}
    elif spec.pattern:
        found["pattern"] = _json_pattern(spec.pattern, empty=spec.allows_empty)
    elif spec.kind is str and not spec.allows_empty:
        found["minLength"] = 1
    if spec.minimum is not None:
        found["minimum"] = spec.minimum
    if static:
        found["default"] = spec.default
    return found


def _json_pattern(pattern, empty=False):
    body = pattern.regex.pattern.removeprefix("^").removesuffix("$")
    if pattern.regex.flags & re.IGNORECASE:
        body = body.replace("a-z", "a-zA-Z")
    return f"^(?:{body})?$" if empty else f"^{body}$"
