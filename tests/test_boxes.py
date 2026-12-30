import importlib.util
import io
import json
from pathlib import Path

import pytest
from stratvm.inventory import load_inventory

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


box_catalog = load("box_catalog")
boot_test = load("boot_test")


def release(version, *, draft=False, prerelease=False, digest="sha256:abc"):
    tag = f"v{version}"
    assets = [
        {
            "name": f"stratvm-{role}-{version}.box",
            "digest": digest,
            "browser_download_url": f"https://example.test/{tag}/{role}.box",
        }
        for role in ("base", "agent")
    ]
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease, "assets": assets}


def parent(*, digest=None):
    checksum = digest or f"sha256:{box_catalog.PARENT_SHA256}"
    return {
        "tag_name": box_catalog.PARENT_TAG,
        "draft": False,
        "prerelease": True,
        "assets": [
            {
                "name": box_catalog.PARENT_BOX,
                "digest": checksum,
                "browser_download_url": "https://example.test/parent.box",
            }
        ],
    }


def test_catalog_lists_stamped_releases_newest_first():
    found = box_catalog.catalog(
        "agent",
        [
            release("0.0.20261223080000"),
            release("0.10.20261223120000"),
            release("0.11.20261223130000", draft=True),
            release("0.12.20261223140000", prerelease=True),
            parent(),
        ],
    )

    assert found["name"] == "stratvm/agent"
    assert [item["version"] for item in found["versions"]] == [
        "0.10.20261223120000",
        "0.0.20261223080000",
    ]
    provider = found["versions"][0]["providers"][0]
    assert provider["url"] == "https://example.test/v0.10.20261223120000/agent.box"
    assert provider["checksum"] == "abc"


def test_catalog_needs_a_digest():
    with pytest.raises(ValueError, match="digest"):
        box_catalog.catalog("base", [release("0.0.20261223080000", digest=None)])


def test_catalog_skips_a_release_with_no_assets():
    empty = release("0.0.20261223080000")
    empty["assets"] = []

    found = box_catalog.catalog("base", [empty])

    assert found["versions"] == []


def test_catalog_needs_exactly_one_role_asset():
    missing_role = release("0.0.20261223080000")
    missing_role["assets"] = [missing_role["assets"][0]]

    with pytest.raises(ValueError, match="exactly one stratvm/agent"):
        box_catalog.catalog("agent", [missing_role])


def test_catalog_skips_releases_from_before_the_rename():
    legacy = release("0.0.20261223080000")
    legacy["assets"] = [
        {
            "name": "stratum-base-0.0.20261223080000.box",
            "digest": "sha256:abc",
            "browser_download_url": "https://example.test/legacy-base.box",
        },
        {
            "name": "stratum-agent-0.0.20261223080000.box",
            "digest": "sha256:abc",
            "browser_download_url": "https://example.test/legacy-agent.box",
        },
    ]

    found = box_catalog.catalog("base", [legacy, release("0.0.20261230033950")])

    assert [item["version"] for item in found["versions"]] == ["0.0.20261230033950"]


def test_parent_catalog_uses_the_saved_box():
    found = box_catalog.parent_catalog([parent()])

    assert found["name"] == "debian/trixie64"
    assert found["versions"][0]["version"] == "13.20260519.1"
    assert found["versions"][0]["providers"][0]["checksum"] == box_catalog.PARENT_SHA256


def test_parent_catalog_rejects_a_changed_checksum():
    with pytest.raises(ValueError, match="does not match"):
        box_catalog.parent_catalog([parent(digest="sha256:deadbeef")])


def test_catalog_main_writes_both_files(tmp_path, monkeypatch):
    pages = [
        [release("0.0.20261223080000")],
        [release("0.0.20261223100000"), parent()],
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(pages)))

    assert box_catalog.main([str(tmp_path)]) == 0

    for role in ("base", "agent"):
        data = json.loads((tmp_path / "boxes" / "stratvm" / f"{role}.json").read_text())
        assert len(data["versions"]) == 2
    parent_data = json.loads((tmp_path / "boxes" / "debian" / "trixie64.json").read_text())
    assert parent_data["name"] == "debian/trixie64"


def facts(suffix, *images, python="3.13", docker="29.10.0"):
    text = f"machine m{suffix}\nhost h{suffix}\nuser u{suffix}\n"
    text += f"python {python}\ndocker {docker}\n"
    return boot_test.parse_facts(text + "".join(f"image {name}\n" for name in images))


GOOD = ("ghcr.io/moghtech/komodo-periphery",)


def test_boot_test_accepts_distinct_vms():
    assert boot_test.problems("agent", facts(1, *GOOD), facts(2, *GOOD)) == []


def test_boot_test_accepts_docker_and_a_recent_python():
    assert boot_test.problems("base", facts(1), facts(2)) == []


def test_boot_test_requires_docker_and_a_recent_python():
    old = facts(1, python="3.11", docker="")

    problems = boot_test.problems("base", old, facts(2))

    assert problems == [
        "The box has no running Docker.",
        "The box has Python 3.11. stratvm needs 3.12 or newer.",
    ]


def test_boot_test_requires_python():
    missing = facts(1, python="")

    problems = boot_test.problems("base", missing, facts(2))

    assert problems == ["The box has no Python."]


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

    assert inventory.lab.box_name("agent") == "stratvm/agent"
    assert inventory.lab.registry_vm == ""
    assert inventory.vms == ()
