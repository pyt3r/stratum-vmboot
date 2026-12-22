import json
from pathlib import Path

import pytest
from vmboot.artifacts import (
    PACKAGE_VERSION_LABEL,
    VERSION_LABEL,
    behind_text,
    gather_report,
    render_json,
    render_table,
    report_rows,
    stamped_versions,
)
from vmboot.errors import VmbootError
from vmboot.guest.roles import GuestPaths, guest_artifacts
from vmboot.inventory import load_inventory

ROOT = Path(__file__).resolve().parent / "fixtures"
OLD = "0.1.20261129214510"
MID = "0.1.20261207120518"
NEW = "0.1.20261210141429"
WHEEL = "0.1.20261210141400"
PIN = "13.20260519.1"


def test_stamped_versions_ignore_latest_and_count_what_is_newer():
    assert stamped_versions(["latest", NEW, "nope", OLD, NEW]) == (OLD, NEW)
    assert behind_text(OLD, ["latest", OLD, NEW]) == ("1", NEW)
    assert behind_text(NEW, [OLD, NEW]) == ("0", NEW)
    assert behind_text("0.1.20200101000000", [OLD, NEW]) == (">2 (pruned)", NEW)
    assert behind_text("unknown", [NEW]) == ("unknown", NEW)


def test_table_aligns_columns_and_json_keeps_the_same_fields():
    inventory = load_inventory(ROOT / "inventory.toml")
    rows = report_rows(inventory, _registry(), _guests(), vm="dev-macbook")
    text = render_table(rows)
    header, first = text.splitlines()[:2]
    assert header.split() == ["VM", "KIND", "ARTIFACT", "CURRENT", "LATEST", "BEHIND", "ACTION"]
    assert "dev-macbook" in first
    payload = json.loads(render_json(rows))
    assert payload[0]["vm"] == "dev-macbook"
    assert set(payload[0]) == {"vm", "kind", "artifact", "current", "latest", "behind", "action"}


def test_action_rules_for_boxes_images_containers_and_wheels():
    inventory = load_inventory(ROOT / "inventory.toml")
    rows = {
        (row.vm, row.kind, row.artifact): row
        for row in report_rows(inventory, _registry(), _guests())
    }
    box = rows[("uat-macbook", "box", "stratum/agent")]
    assert box.current == OLD
    assert box.latest == NEW
    assert box.behind == "1"
    assert box.action == "vmboot-create-and-wait-uat-macbook (rebuilds VM)"
    assert rows[("dev-macbook", "box", "stratum/agent")].action == "-"
    assert rows[("admin-macbook", "box", "debian/trixie64")].action == "Create VM admin-macbook"
    assert rows[("registry-macbook", "package", "vmboot")].current == "ghcr, not compared"
    assert (
        rows[("dev-macbook", "image", "vmboot:latest")].action == "vmboot-pull-images-dev-macbook"
    )
    container = rows[("uat-macbook", "container", "hello-hello-1")]
    assert container.behind == "1"
    assert container.action == "vmboot-update-containers-uat-macbook"
    assert rows[("admin-macbook", "container", "stratum-vps-komodo-1")].action == (
        "Update VM admin-macbook"
    )
    assert rows[("uat-desktop", "vm", "-")].current == "stopped"
    assert rows[("uat-desktop", "vm", "-")].action == "vmboot-start-and-wait-uat-desktop"
    assert rows[("uat-desktop", "box", "stratum/agent")].action == (
        "vmboot-create-sync-and-wait-uat-desktop (rebuilds VM)"
    )
    refresh = rows[("uat-macbook", "package", "stratum-package")]
    assert refresh.current == MID
    assert refresh.latest == WHEEL
    assert refresh.action == "vmboot-refresh-and-wait-uat-macbook"
    publish = rows[("-", "package", "vmboot-package")]
    assert publish.action == "Package & Push Images (all)"
    scoped = report_rows(inventory, _registry(), _guests(), vm="dev-macbook")
    assert all(row.vm == "dev-macbook" for row in scoped)


def test_gather_matches_digests_and_reports_a_refused_host():
    inventory = load_inventory(ROOT / "inventory.toml")
    rows = gather_report(inventory, _fetch, _read, _box_status)
    by_key = {(row.vm, row.kind, row.artifact): row for row in rows}
    image = by_key[("dev-macbook", "image", "vmboot:latest")]
    assert image.current == OLD
    assert image.behind == "1"
    assert image.action == "vmboot-pull-images-dev-macbook"
    assert by_key[("uat-desktop", "box", "stratum/agent")].current == "host refused box-status"
    assert by_key[("uat-macbook", "vm", "-")].current == "stopped"
    assert by_key[("registry-macbook", "package", "vmboot")].current == "ghcr, not compared"


def test_ghcr_mode_skips_wheel_rows_and_does_not_compare_images(tmp_path):
    path = tmp_path / "inventory.toml"
    text = (ROOT / "inventory.toml").read_text()
    path.write_text(
        text.replace('vmboot_source = "registry"', 'vmboot_source = "ghcr"').replace(
            'image_source = "registry"', 'image_source = "ghcr"'
        )
    )
    inventory = load_inventory(path)
    guests = _guests()
    guests["uat-macbook"]["images"] = [
        {
            "name": "hello",
            "reference": "ghcr.io/pyt3r/stratum-apps/hello:latest",
            "id": "sha256:hello",
            "version": NEW,
        }
    ]
    rows = {
        (row.vm, row.kind, row.artifact): row for row in report_rows(inventory, _registry(), guests)
    }
    assert rows[("dev-macbook", "package", "vmboot")].current == "ghcr, not compared"
    assert rows[("uat-macbook", "image", "hello:latest")].current == "ghcr, not compared"
    assert ("uat-macbook", "package", "stratum-package") not in rows
    assert ("-", "package", "vmboot-package") not in rows
    container = rows[("uat-macbook", "container", "hello-hello-1")]
    assert container.current == "ghcr, not compared"
    assert container.action == "vmboot-update-containers-uat-macbook"


def test_guest_artifacts_fails_when_the_registry_is_down(tmp_path):
    work = tmp_path / "work"
    (work / "vm").mkdir(parents=True)
    (work / "vm" / "inventory.toml").write_text((ROOT / "inventory.toml").read_text())
    paths = GuestPaths(work=work)

    def fetch(path, headers=None):
        return 503, {}, ""

    with pytest.raises(VmbootError, match="Run vmboot-check-all"):
        guest_artifacts(
            paths,
            None,
            fetch=fetch,
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, ""),
        )


def _registry():
    return {
        "boxes": {"stratum/agent": [OLD, NEW], "debian/trixie64": [PIN]},
        "wheels": {
            "stratum-package": [MID, WHEEL],
            "vmboot-package": [MID, NEW],
        },
        "images": {
            "vmboot": {
                "tags": [OLD, NEW, "latest"],
                "version": NEW,
                "packages": {"vmboot-package": MID},
                "digests": {f"sha256:{OLD}": OLD, f"sha256:{NEW}": NEW},
            },
            "hello": {
                "tags": [MID, NEW, "latest"],
                "version": NEW,
                "packages": {"stratum-package": MID},
                "digests": {},
            },
        },
    }


def _guests():
    vmboot = {
        "name": "vmboot",
        "reference": "registry.example/stratum-platform/vmboot:latest",
        "id": "sha256:local",
        "version": OLD,
    }
    hello = {
        "name": "hello",
        "reference": "registry.example/stratum-platform/hello:latest",
        "id": "sha256:hello",
        "version": NEW,
    }
    return {
        "admin-macbook": {
            "state": "running",
            "box": "debian/trixie64",
            "version": "13.20260519.0",
            "inspected": True,
            "images": [vmboot],
            "containers": [
                {
                    "name": "stratum-vps-komodo-1",
                    "image": "vmboot",
                    "version": OLD,
                    "image_id": "sha256:local",
                    "local_id": "sha256:local",
                    "service": "komodo",
                }
            ],
        },
        "registry-macbook": {
            "state": "running",
            "box": "debian/trixie64",
            "version": PIN,
            "inspected": True,
            "images": [],
            "containers": [],
        },
        "dev-macbook": {
            "state": "running",
            "box": "stratum/agent",
            "version": NEW,
            "inspected": True,
            "images": [vmboot],
            "containers": [],
        },
        "uat-macbook": {
            "state": "running",
            "box": "stratum/agent",
            "version": OLD,
            "inspected": True,
            "images": [vmboot, hello],
            "containers": [
                {
                    "name": "hello-hello-1",
                    "image": "hello",
                    "version": MID,
                    "image_id": "sha256:old-hello",
                    "local_id": "sha256:hello",
                    "service": "hello",
                }
            ],
        },
        "uat-desktop": {
            "state": "stopped",
            "box": "stratum/agent",
            "version": OLD,
            "images": [],
            "containers": [],
        },
    }


def _fetch(path, headers=None):
    if path == "/boxes/stratum/agent/catalog.json":
        return 200, {}, json.dumps({"versions": [{"version": OLD}, {"version": NEW}]})
    if path == "/boxes/debian/trixie64/catalog.json":
        return 200, {}, json.dumps({"versions": [{"version": PIN}]})
    if path == "/pypi/simple/vmboot-package/":
        return 200, {}, f'<a href="vmboot_package-{MID}-py3-none-any.whl">x</a>'
    if path == "/pypi/simple/stratum-package/":
        return 200, {}, f'<a href="stratum_package-{WHEEL}-py3-none-any.whl">x</a>'
    if path == "/v2/stratum-platform/vmboot/tags/list":
        return 200, {}, json.dumps({"tags": ["latest", OLD, NEW]})
    if path == "/v2/stratum-platform/hello/tags/list":
        return 200, {}, json.dumps({"tags": ["latest", NEW]})
    if path.startswith("/v2/stratum-platform/vmboot/manifests/"):
        tag = path.rsplit("/", 1)[-1]
        digest = f"sha256:{OLD}" if tag == OLD else f"sha256:{NEW}"
        body = json.dumps({"config": {"digest": "sha256:config"}})
        return 200, {"Docker-Content-Digest": digest}, body
    if path.startswith("/v2/stratum-platform/") and "/manifests/" in path:
        body = json.dumps({"config": {"digest": "sha256:config"}})
        return 200, {"docker-content-digest": f"sha256:{NEW}"}, body
    if "/blobs/" in path:
        labels = {VERSION_LABEL: NEW, PACKAGE_VERSION_LABEL: MID}
        return 200, {}, json.dumps({"config": {"Labels": labels}})
    return 404, {}, ""


def _read(method, params):
    server = params.get("server")
    if method == "ListServers":
        return [{"name": "stratum-dev-macbook", "id": "s1"}]
    if method == "GetServerState":
        return {"status": "Ok" if server == "stratum-dev-macbook" else "NotOk"}
    if method == "ListDockerImages" and server == "stratum-dev-macbook":
        return [
            {
                "id": "sha256:local",
                "name": "vmboot:latest",
                "tags": ["registry.example/stratum-platform/vmboot:latest"],
                "digests": [f"registry.example/stratum-platform/vmboot@sha256:{OLD}"],
            }
        ]
    if method == "InspectDockerImage":
        return {"Id": "sha256:local", "Config": {"Labels": {}}, "RepoDigests": []}
    if method == "ListDockerContainers":
        return []
    return []


def _box_status(host):
    if host != "macbook":
        return 1, "Refused relay command 'box-status'."
    return (
        0,
        json.dumps(
            {
                "vms": [
                    {
                        "name": "admin-macbook",
                        "state": "running",
                        "box": "debian/trixie64",
                        "version": PIN,
                    },
                    {
                        "name": "registry-macbook",
                        "state": "running",
                        "box": "debian/trixie64",
                        "version": PIN,
                    },
                    {
                        "name": "dev-macbook",
                        "state": "running",
                        "box": "stratum/agent",
                        "version": NEW,
                    },
                    {
                        "name": "uat-macbook",
                        "state": "poweroff",
                        "box": "stratum/agent",
                        "version": OLD,
                    },
                ]
            }
        ),
    )
