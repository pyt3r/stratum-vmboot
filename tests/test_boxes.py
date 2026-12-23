import importlib.util
import io
import json
from pathlib import Path

import pytest
from vmboot.inventory import load_inventory

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


box_catalog = load("box_catalog")
boot_test = load("boot_test")


def release(tag, *, draft=False, prerelease=False, digest="sha256:abc"):
    version = tag.removeprefix("v")
    assets = [
        {
            "name": f"stratum-{role}-{version}.box",
            "digest": digest,
            "browser_download_url": f"https://example.test/{tag}/{role}.box",
        }
        for role in ("base", "agent")
    ]
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": assets}


def test_catalog_lists_stable_releases_newest_first():
    parent = {"tag_name": "debian-trixie64-13", "draft": False, "prerelease": True, "assets": []}
    found = box_catalog.catalog(
        "agent",
        [
            release("v0.2.0"),
            release("v0.10.0"),
            release("v0.11.0", draft=True),
            release("v0.12.0", prerelease=True),
            parent,
        ],
    )
    assert found["name"] == "stratum/agent"
    assert [item["version"] for item in found["versions"]] == ["0.10.0", "0.2.0"]
    provider = found["versions"][0]["providers"][0]
    assert provider["url"] == "https://example.test/v0.10.0/agent.box"
    assert provider["checksum"] == "abc"


def test_catalog_needs_a_digest_and_an_asset():
    with pytest.raises(ValueError, match="digest"):
        box_catalog.catalog("base", [release("v0.2.0", digest=None)])
    empty = release("v0.2.0")
    empty["assets"] = []
    with pytest.raises(ValueError, match="has no stratum-base"):
        box_catalog.catalog("base", [empty])


def test_catalog_main_writes_both_files(tmp_path, monkeypatch):
    pages = [[release("v0.2.0")], [release("v0.2.1")]]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(pages)))
    assert box_catalog.main([str(tmp_path)]) == 0
    for role in ("base", "agent"):
        data = json.loads((tmp_path / "boxes" / "stratum" / f"{role}.json").read_text())
        assert len(data["versions"]) == 2


def facts(suffix, *images):
    text = f"machine m{suffix}\nhost h{suffix}\nuser u{suffix}\n"
    return boot_test.parse_facts(text + "".join(f"image {name}\n" for name in images))


GOOD = ("ghcr.io/x/vmboot", "ghcr.io/moghtech/komodo-periphery")


def test_boot_test_accepts_distinct_vms():
    assert boot_test.problems("agent", facts(1, *GOOD), facts(2, *GOOD)) == []


def test_boot_test_reports_shared_identity_and_extra_images():
    same = boot_test.problems("agent", facts(1, *GOOD, "mongo"), facts(1, *GOOD))
    assert same == [
        "The VMs share the same machine ID.",
        "The VMs share the same SSH host key.",
        "The VMs share the same authorized key.",
        "The agent box ships mongo.",
    ]


def test_ci_inventory_builds_the_public_boxes_without_a_registry():
    inventory = load_inventory(ROOT / "ci" / "vm" / "inventory.toml")
    assert inventory.lab.box_name("agent") == "stratum/agent"
    assert inventory.lab.registry_vm == ""
    assert inventory.vms == ()
