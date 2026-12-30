import json
from pathlib import Path

import pytest
from stratvm.artifacts import (
    PACKAGE_VERSION_LABEL,
    VERSION_LABEL,
    behind_text,
    gather_report,
    render_json,
    render_table,
    report_rows,
    stamped_versions,
)
from stratvm.errors import StratvmError
from stratvm.guest.roles import GuestPaths, guest_artifacts
from stratvm.inventory import load_inventory

ROOT = Path(__file__).resolve().parent / "fixtures"
OLD = "0.1.20261129214510"
MID = "0.1.20261207120518"
NEW = "0.1.20261210141429"
WHEEL = "0.1.20261210141400"
PIN = "13.20260519.1"


def test_stamped_versions_ignore_latest_and_count_what_is_newer():
    assert stamped_versions(["latest", NEW, "nope", OLD, NEW, NEW + ".dev"]) == (
        OLD,
        NEW,
        NEW + ".dev",
    )
    assert behind_text(OLD, ["latest", OLD, NEW]) == ("1", NEW)
    assert behind_text(NEW, [OLD, NEW]) == ("0", NEW)
    assert behind_text("0.1.20200101000000", [OLD, NEW]) == (">2 (pruned)", NEW)
    assert behind_text("unknown", [NEW]) == ("unknown", NEW)


def test_table_aligns_columns_and_json_keeps_the_same_fields():
    inventory = load_inventory(ROOT / "inventory.toml")
    rows = report_rows(inventory, _registry(), _guests(), vm="dev")
    text = render_table(rows)
    header, first = text.splitlines()[:2]
    assert header.split() == ["VM", "KIND", "ARTIFACT", "CURRENT", "LATEST", "BEHIND", "ACTION"]
    assert "dev" in first
    payload = json.loads(render_json(rows))
    assert payload[0]["vm"] == "dev"
    assert set(payload[0]) == {"vm", "kind", "artifact", "current", "latest", "behind", "action"}


def test_action_rules_for_boxes_images_containers_and_wheels():
    inventory = load_inventory(ROOT / "inventory.toml")
    rows = {
        (row.vm, row.kind, row.artifact): row
        for row in report_rows(inventory, _registry(), _guests())
    }
    box = rows[("uat", "box", "lab/agent")]
    assert box.current == OLD
    assert box.latest == NEW
    assert box.behind == "1"
    assert box.action == "stratvm-create-and-wait-uat (rebuilds VM)"
    assert rows[("dev", "box", "lab/agent")].action == "-"
    assert rows[("admin", "box", "debian/trixie64")].action == "Create VM admin"
    assert rows[("dev", "image", "tool:latest")].action == "stratvm-pull-images-dev"
    container = rows[("uat", "container", "app-app-1")]
    assert container.behind == "1"
    assert container.action == "stratvm-update-containers-uat"
    assert rows[("admin", "container", "lab-komodo-1")].action == ("Update VM admin")
    assert rows[("uat-linux", "vm", "-")].current == "stopped"
    assert rows[("uat-linux", "vm", "-")].action == "stratvm-start-and-wait-uat-linux"
    assert rows[("uat-linux", "box", "lab/agent")].action == (
        "stratvm-create-sync-and-wait-uat-linux (rebuilds VM)"
    )
    refresh = rows[("uat", "package", "app-package")]
    assert refresh.current == MID
    assert refresh.latest == WHEEL
    assert refresh.action == "stratvm-refresh-and-wait-uat"
    assert all(row.vm != "-" for row in rows.values())
    scoped = report_rows(inventory, _registry(), _guests(), vm="dev")
    assert all(row.vm == "dev" for row in scoped)


def test_gather_matches_digests_and_reports_a_refused_host():
    inventory = load_inventory(ROOT / "inventory.toml")
    rows = gather_report(inventory, _fetch, _read, _box_status)
    by_key = {(row.vm, row.kind, row.artifact): row for row in rows}
    image = by_key[("dev", "image", "tool:latest")]
    assert image.current == OLD
    assert image.behind == "1"
    assert image.action == "stratvm-pull-images-dev"
    assert by_key[("uat-linux", "box", "lab/agent")].current == "host refused box-status"
    assert by_key[("uat", "vm", "-")].current == "stopped"
    same = by_key[("admin", "package", "stratvm")]
    assert (same.current, same.latest, same.behind, same.action) == (NEW, NEW, "0", "-")
    stale = by_key[("dev", "package", "stratvm")]
    assert (stale.current, stale.latest, stale.behind) == (OLD, NEW, "1")
    assert stale.action == "stratvm-update-and-wait-dev"
    missing = by_key[("registry", "package", "stratvm")]
    assert (missing.current, missing.action) == ("unknown", "stratvm-update-and-wait-registry")


def test_cli_row_shows_digests_when_versions_match():
    inventory = load_inventory(ROOT / "inventory.toml")
    guests = _guests()
    guests["admin"]["cli"] = {"version": "0.0.0", "digest": "a" * 64}
    guests["admin"]["host_cli"] = {"version": "0.0.0", "digest": "b" * 64}
    rows = report_rows(inventory, _registry(), guests, vm="admin")
    row = next(row for row in rows if row.artifact == "stratvm")
    assert (row.current, row.latest) == ("0.0.0+aaaaaaaa", "0.0.0+bbbbbbbb")
    assert row.action == "Update VM admin"


def test_public_mode_skips_wheel_rows_and_does_not_compare_images(tmp_path):
    path = tmp_path / "inventory.toml"
    text = (ROOT / "inventory.toml").read_text()
    path.write_text(text.replace('source = "registry"', 'source = "public"'))
    inventory = load_inventory(path)
    guests = _guests()
    guests["uat"]["images"] = [
        {
            "name": "app",
            "reference": "ghcr.io/example/app:latest",
            "id": "sha256:hello",
            "version": NEW,
        }
    ]
    rows = {
        (row.vm, row.kind, row.artifact): row for row in report_rows(inventory, _registry(), guests)
    }
    assert rows[("uat", "image", "app:latest")].current == "public, not compared"
    assert ("uat", "package", "app-package") not in rows
    assert ("-", "package", "stratvm") not in rows
    container = rows[("uat", "container", "app-app-1")]
    assert container.current == "public, not compared"
    assert container.action == "stratvm-update-containers-uat"


def test_guest_artifacts_fails_when_the_registry_is_down(tmp_path):
    work = tmp_path / "work"
    (work / "vm").mkdir(parents=True)
    (work / "vm" / "inventory.toml").write_text((ROOT / "inventory.toml").read_text())
    paths = GuestPaths(work=work)

    def fetch(path, headers=None):
        return 503, {}, ""

    with pytest.raises(StratvmError, match="Run stratvm-check-all"):
        guest_artifacts(
            paths,
            None,
            fetch=fetch,
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, ""),
        )


def _registry():
    return {
        "boxes": {"lab/agent": [OLD, NEW], "debian/trixie64": [PIN]},
        "wheels": {
            "app-package": [MID, WHEEL],
            "tool": [MID, NEW],
        },
        "images": {
            "tool": {
                "tags": [OLD, NEW, "latest"],
                "version": NEW,
                "packages": {"tool": MID},
                "digests": {f"sha256:{OLD}": OLD, f"sha256:{NEW}": NEW},
            },
            "app": {
                "tags": [MID, NEW, "latest"],
                "version": NEW,
                "packages": {"app-package": MID},
                "digests": {},
            },
        },
    }


def _guests():
    tool = {
        "name": "tool",
        "reference": "registry.example/lab/tool:latest",
        "id": "sha256:local",
        "version": OLD,
    }
    hello = {
        "name": "app",
        "reference": "registry.example/lab/app:latest",
        "id": "sha256:hello",
        "version": NEW,
    }
    return {
        "admin": {
            "state": "running",
            "box": "debian/trixie64",
            "version": "13.20260519.0",
            "inspected": True,
            "images": [tool],
            "containers": [
                {
                    "name": "lab-komodo-1",
                    "image": "tool",
                    "version": OLD,
                    "image_id": "sha256:local",
                    "local_id": "sha256:local",
                    "service": "komodo",
                }
            ],
        },
        "registry": {
            "state": "running",
            "box": "debian/trixie64",
            "version": PIN,
            "inspected": True,
            "images": [],
            "containers": [],
        },
        "dev": {
            "state": "running",
            "box": "lab/agent",
            "version": NEW,
            "inspected": True,
            "images": [tool],
            "containers": [],
        },
        "uat": {
            "state": "running",
            "box": "lab/agent",
            "version": OLD,
            "inspected": True,
            "images": [tool, hello],
            "containers": [
                {
                    "name": "app-app-1",
                    "image": "app",
                    "version": MID,
                    "image_id": "sha256:old-hello",
                    "local_id": "sha256:hello",
                    "service": "app",
                }
            ],
        },
        "uat-linux": {
            "state": "stopped",
            "box": "lab/agent",
            "version": OLD,
            "images": [],
            "containers": [],
        },
    }


def _fetch(path, headers=None):
    if path == "/boxes/lab/agent/catalog.json":
        return 200, {}, json.dumps({"versions": [{"version": OLD}, {"version": NEW}]})
    if path == "/boxes/debian/trixie64/catalog.json":
        return 200, {}, json.dumps({"versions": [{"version": PIN}]})
    if path == "/pypi/simple/tool/":
        return 200, {}, f'<a href="tool-{MID}-py3-none-any.whl">x</a>'
    if path == "/pypi/simple/app-package/":
        return 200, {}, f'<a href="app_package-{WHEEL}-py3-none-any.whl">x</a>'
    if path == "/v2/lab/tool/tags/list":
        return 200, {}, json.dumps({"tags": ["latest", OLD, NEW]})
    if path == "/v2/lab/app/tags/list":
        return 200, {}, json.dumps({"tags": ["latest", NEW]})
    if path.startswith("/v2/lab/tool/manifests/"):
        tag = path.rsplit("/", 1)[-1]
        digest = f"sha256:{OLD}" if tag == OLD else f"sha256:{NEW}"
        body = json.dumps({"config": {"digest": "sha256:config"}})
        return 200, {"Docker-Content-Digest": digest}, body
    if path.startswith("/v2/lab/") and "/manifests/" in path:
        body = json.dumps({"config": {"digest": "sha256:config"}})
        return 200, {"docker-content-digest": f"sha256:{NEW}"}, body
    if "/blobs/" in path:
        labels = {VERSION_LABEL: NEW, PACKAGE_VERSION_LABEL: MID}
        return 200, {}, json.dumps({"config": {"Labels": labels}})
    return 404, {}, ""


def _read(method, params):
    server = params.get("server")
    if method == "ListServers":
        return [{"name": "lab-dev", "id": "s1"}]
    if method == "GetServerState":
        return {"status": "Ok" if server == "lab-dev" else "NotOk"}
    if method == "ListDockerImages" and server == "lab-dev":
        return [
            {
                "id": "sha256:local",
                "name": "tool:latest",
                "tags": ["registry.example/lab/tool:latest"],
                "digests": [f"registry.example/lab/tool@sha256:{OLD}"],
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
                "cli": {"version": NEW, "digest": "b" * 64},
                "vms": [
                    {
                        "name": "admin",
                        "cli": {"version": NEW, "digest": "b" * 64},
                        "state": "running",
                        "box": "debian/trixie64",
                        "version": PIN,
                    },
                    {
                        "name": "registry",
                        "state": "running",
                        "box": "debian/trixie64",
                        "version": PIN,
                    },
                    {
                        "name": "dev",
                        "cli": {"version": OLD, "digest": "a" * 64},
                        "state": "running",
                        "box": "lab/agent",
                        "version": NEW,
                    },
                    {
                        "name": "uat",
                        "state": "poweroff",
                        "box": "lab/agent",
                        "version": OLD,
                    },
                ],
            }
        ),
    )
