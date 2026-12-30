import json
import re
import tomllib
from pathlib import Path

import pytest
from stratvm import schema
from stratvm.errors import StratvmError
from stratvm.host.actions import ACTIONS_SCHEMA_URL, actions_schema
from stratvm.inventory import build_inventory, inventory_schema

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "stratvm-package" / "tests" / "fixtures"
READMES = [ROOT / "README.md", ROOT / "stratvm-package" / "README.md"]
SCHEMA = inventory_schema()
TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}


def accepts(node, value):
    """The subset of JSON Schema that the generator writes."""
    if "type" in node and type(value) is not TYPES[node["type"]]:
        return False
    if "enum" in node and value not in node["enum"]:
        return False
    if isinstance(value, str):
        if len(value) < node.get("minLength", 0):
            return False
        if "pattern" in node and not re.search(node["pattern"], value):
            return False
    if "minimum" in node and value < node["minimum"]:
        return False
    if isinstance(value, list):
        return all(accepts(node["items"], item) for item in value)
    if isinstance(value, dict):
        if any(key not in value for key in node.get("required", [])):
            return False
        for key, item in value.items():
            if not accepts(node.get("propertyNames", {}), key):
                return False
            child = node.get("properties", {}).get(key, node.get("additionalProperties", {}))
            if child is False or not accepts(child, item):
                return False
    return True


def tables():
    for section in schema.SECTIONS:
        node = SCHEMA["properties"][section]
        if section == "hosts":
            yield "hosts.<name>", node["additionalProperties"]
        else:
            yield section, node.get("items", node)


def declared():
    found = {"schema_version": SCHEMA["properties"]["schema_version"]}
    for prefix, table in tables():
        found.update({f"{prefix}.{key}": node for key, node in table["properties"].items()})
    return found


@pytest.mark.parametrize(
    ("name", "generate"),
    [("inventory.schema.json", inventory_schema), ("actions.schema.json", actions_schema)],
)
def test_committed_schema_is_current(name, generate):
    text = (ROOT / name).read_text()
    assert text == json.dumps(generate(), indent=2) + "\n", "Run make schema."


@pytest.mark.parametrize("workflow", ["ci.yml", "release.yml"])
def test_pages_publish_the_schema(workflow):
    text = (ROOT / ".github" / "workflows" / workflow).read_text()
    assert "cp inventory.schema.json actions.schema.json site/" in text


@pytest.mark.parametrize("readme", READMES)
def test_readme_reference_matches_declared_keys(readme):
    text = readme.read_text()
    assert f"#:schema {schema.SCHEMA_URL}" in text
    reference = text.split("### Inventory reference", 1)[1].split("\n#", 1)[0]
    rows = re.findall(r"^\| `([^`]+)` \| (.*?) \| (.*) \|$", reference, re.MULTILINE)
    keys = declared()
    assert sorted(key for key, _, _ in rows) == sorted(keys)
    for key, _default, meaning in rows:
        assert keys[key]["description"]
        if not meaning.endswith("See below"):
            assert keys[key]["description"] == meaning


def test_schema_shape():
    assert SCHEMA["required"] == ["schema_version", "tailscale"]
    assert SCHEMA["additionalProperties"] is False
    for _prefix, table in tables():
        assert table["additionalProperties"] is False
    keys = declared()
    assert keys["vms.cpus"]["minimum"] == 1 and keys["vms.cpus"]["default"] == 2
    assert keys["vms.sync"]["enum"] == ["copy", "mount", ""]
    assert "default" not in keys["guest.work_dir"]
    assert accepts(keys["tailscale.tailnet"], "LabNet-01")
    assert accepts(keys["boxes.catalog"], "")
    assert not accepts(keys["vms.role"], "")
    assert not accepts(keys["python.name"], "")


@pytest.mark.parametrize(
    "path", [*sorted(FIXTURES.glob("*.toml")), ROOT / "ci" / "vm" / "inventory.toml"]
)
def test_schema_accepts_valid_inventories(path):
    data = tomllib.loads(path.read_text())
    build_inventory(data)
    assert accepts(SCHEMA, data)


def with_value(key, value):
    data = {
        "schema_version": 0,
        "lab": {"registry_vm": "dev"},
        "tailscale": {"tailnet": "labnet"},
        "registry": {"source": "registry"},
        "hosts": {"desk": {}},
        "vms": [{"name": "dev"}],
        "python": [{"name": "p"}],
        "images": [{"name": "a", "context": ".", "package": "p", "ghcr": "o/a"}],
    }
    section, _, name = key.rpartition(".")
    table = data.setdefault(section.removesuffix(".<name>"), {})
    if isinstance(table, list):
        table = table[0]
    elif section.startswith("hosts"):
        table = table["desk"]
    table[name] = value
    return data


SAMPLES = [
    "",
    "dev",
    "p",
    "auto",
    "linux",
    "mount",
    "public",
    "UPPER",
    "a b",
    "o/a",
    "tag:x",
    "/x",
    "https://example.com/x",
    0,
    4,
    True,
    [],
    ["/x y", "http://example.com"],
    ["nope"],
]


@pytest.mark.parametrize("key", [key for key in declared() if key != "schema_version"])
def test_schema_never_rejects_what_validate_accepts(key):
    node = declared()[key]
    for value in SAMPLES:
        data = with_value(key, value)
        try:
            build_inventory(data)
        except StratvmError:
            continue
        assert accepts(node, value), value
        assert accepts(SCHEMA, data), value


def test_actions_schema():
    doc = actions_schema()
    assert ACTIONS_SCHEMA_URL in READMES[1].read_text()
    good = {
        "$schema": ACTIONS_SCHEMA_URL,
        "scripts": {"hello": "console.log(1)"},
        "actions": [{"name": "a", "script": "hello", "arguments": {"n": 1}}],
        "procedures": [{"name": "p", "stages": [{"name": "s"}]}],
    }
    assert accepts(doc, good) and accepts(doc, {})
    assert not accepts(doc, {"action": []})
    assert not accepts(doc, {"scripts": {"hello": 1}})
    assert not accepts(doc, {"actions": [{"name": "a"}]})
    assert not accepts(doc, {"procedures": [{"name": "p", "stages": ["s"]}]})
