import json

import pytest
from helpers import FIXTURES, INVENTORY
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
from stratvm.inventory import load_inventory, parse_inventory

OLD = "0.1.20261129214510"
MID = "0.1.20261207120518"
NEW = "0.1.20261210141429"
WHEEL = "0.1.20261210141400"
PIN = "13.20260519.1"


def rows_by_key(rows):
    return {(row.vm, row.kind, row.artifact): row for row in rows}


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
    rows = report_rows(INVENTORY, registry(), guests(), vm="dev")
    text = render_table(rows)
    header, first = text.splitlines()[:2]
    payload = json.loads(render_json(rows))

    assert header.split() == ["VM", "KIND", "ARTIFACT", "CURRENT", "LATEST", "BEHIND", "ACTION"]
    assert "dev" in first
    assert payload[0]["vm"] == "dev"
    assert set(payload[0]) == {"vm", "kind", "artifact", "current", "latest", "behind", "action"}


def test_stale_floating_box_asks_to_rebuild():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[("uat", "box", "lab/agent")]

    assert (row.current, row.latest, row.behind) == (OLD, NEW, "1")
    assert row.action == "stratvm-create-and-wait-uat (rebuilds VM)"


def test_current_floating_box_needs_no_action():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[("dev", "box", "lab/agent")]

    assert row.action == "-"


def test_pinned_box_behind_asks_to_create_the_core_vm():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[
        ("admin", "box", "debian/trixie64")
    ]

    assert row.action == "Create VM admin"


def test_stale_image_asks_to_pull():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[("dev", "image", "tool:latest")]

    assert row.action == "stratvm-pull-images-dev"


def test_stale_container_asks_to_update_containers():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[
        ("uat", "container", "app-app-1")
    ]

    assert row.behind == "1"
    assert row.action == "stratvm-update-containers-uat"


def test_held_back_container_asks_to_update_the_vm():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[
        ("admin", "container", "lab-komodo-1")
    ]

    assert row.action == "Update VM admin"


def test_stopped_vm_asks_to_start():
    rows = rows_by_key(report_rows(INVENTORY, registry(), guests()))

    assert rows[("uat-linux", "vm", "-")].current == "stopped"
    assert rows[("uat-linux", "vm", "-")].action == "stratvm-start-and-wait-uat-linux"
    assert rows[("uat-linux", "box", "lab/agent")].action == (
        "stratvm-create-sync-and-wait-uat-linux (rebuilds VM)"
    )


def test_stale_refresh_package_asks_to_refresh():
    row = rows_by_key(report_rows(INVENTORY, registry(), guests()))[
        ("uat", "package", "app-package")
    ]

    assert (row.current, row.latest) == (MID, WHEEL)
    assert row.action == "stratvm-refresh-and-wait-uat"


def test_lab_without_core_asks_to_create_a_stale_vm():
    inventory = parse_inventory(
        'schema_version = 0\n[tailscale]\ntailnet = "labnet-01"\n'
        '[boxes]\ndefault = "stratvm/agent"\ncatalog = "https://example.test/boxes"\n'
        '[[vms]]\nname = "dev"\n'
    )
    guests = {
        "dev": {
            "state": "running",
            "box": "stratvm/agent",
            "version": OLD,
            "inspected": False,
        }
    }
    registry = {"boxes": {"stratvm/agent": [OLD, NEW]}}

    row = report_rows(inventory, registry, guests)[0]

    assert row.action == "Create VM dev (rebuilds VM)"


def test_lab_without_core_asks_to_start_a_stopped_vm():
    inventory = parse_inventory(
        'schema_version = 0\n[tailscale]\ntailnet = "labnet-01"\n[[vms]]\nname = "dev"\n'
    )
    guests = {"dev": {"state": "poweroff", "box": "debian/trixie64", "version": PIN}}

    rows = report_rows(inventory, {"boxes": {}}, guests)

    assert rows[0].kind == "vm"
    assert rows[0].action == "Start VM dev"


def test_report_for_one_vm_omits_the_others():
    rows = report_rows(INVENTORY, registry(), guests())
    scoped = report_rows(INVENTORY, registry(), guests(), vm="dev")

    assert all(row.vm != "-" for row in rows)
    assert all(row.vm == "dev" for row in scoped)


def test_gather_matches_digests_and_reports_a_refused_host():
    rows = rows_by_key(gather_report(INVENTORY, fetch, read, box_status))
    image = rows[("dev", "image", "tool:latest")]
    same = rows[("admin", "package", "stratvm")]
    stale = rows[("dev", "package", "stratvm")]
    missing = rows[("registry", "package", "stratvm")]

    assert (image.current, image.behind, image.action) == (OLD, "1", "stratvm-pull-images-dev")
    assert rows[("dev", "container", "tool-tool-1")].current == OLD
    assert rows[("uat-linux", "box", "lab/agent")].current == "host refused box-status"
    assert rows[("uat", "vm", "-")].current == "stopped"
    assert (same.current, same.latest, same.behind, same.action) == (NEW, NEW, "0", "-")
    assert (stale.current, stale.latest, stale.behind) == (OLD, NEW, "1")
    assert stale.action == "stratvm-update-and-wait-dev"
    assert (missing.current, missing.action) == ("unknown", "stratvm-update-and-wait-registry")


def test_gather_report_reads_container_rows_and_digest_versions():
    rows = rows_by_key(gather_report(INVENTORY, fetch, read_containers, box_status, vm="dev"))
    current = rows[("dev", "container", "tool-tool-1")]
    stale = rows[("dev", "container", "tool-old-1")]
    held = rows[("dev", "container", "lab-komodo-1")]

    assert rows[("dev", "image", "tool:latest")].current == OLD
    assert (current.current, current.behind, current.action) == (OLD, "1", "-")
    assert (stale.current, stale.behind, stale.action) == (
        OLD,
        "1",
        "stratvm-update-containers-dev",
    )
    assert held.action == "stratvm-update-and-wait-dev"
    assert all(row.vm == "dev" for row in rows.values())


def test_cli_row_shows_digests_when_versions_match():
    found = guests()
    found["admin"]["cli"] = {"version": "0.0.0", "digest": "a" * 64}
    found["admin"]["host_cli"] = {"version": "0.0.0", "digest": "b" * 64}
    rows = report_rows(INVENTORY, registry(), found, vm="admin")
    row = next(item for item in rows if item.artifact == "stratvm")

    assert (row.current, row.latest) == ("0.0.0+aaaaaaaa", "0.0.0+bbbbbbbb")
    assert row.action == "Update VM admin"


def test_public_mode_skips_wheel_rows_and_does_not_compare_images(tmp_path):
    path = tmp_path / "inventory.toml"
    text = (FIXTURES / "inventory.toml").read_text()
    path.write_text(text.replace('source = "registry"', 'source = "public"'))
    inventory = load_inventory(path)
    found = guests()
    found["uat"]["images"] = [
        {
            "name": "app",
            "reference": "ghcr.io/example/app:latest",
            "id": "sha256:hello",
            "version": NEW,
        }
    ]
    rows = rows_by_key(report_rows(inventory, registry(), found))
    container = rows[("uat", "container", "app-app-1")]

    assert rows[("uat", "image", "app:latest")].current == "public, not compared"
    assert ("uat", "package", "app-package") not in rows
    assert ("-", "package", "stratvm") not in rows
    assert container.current == "public, not compared"
    assert container.action == "stratvm-update-containers-uat"


def test_guest_artifacts_fails_when_the_registry_is_down(tmp_path):
    work = tmp_path / "work"
    (work / "vm").mkdir(parents=True)
    (work / "vm" / "inventory.toml").write_text((FIXTURES / "inventory.toml").read_text())
    paths = GuestPaths(work=work)

    def down(path, headers=None):
        return 503, {}, ""

    with pytest.raises(StratvmError, match="Run stratvm-check-all"):
        guest_artifacts(
            paths,
            None,
            fetch=down,
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, ""),
        )


def registry():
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


def guests():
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


def fetch(path, headers=None):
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


def read(method, params):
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
    if method == "ListDockerContainers" and server == "lab-dev":
        return [
            {
                "name": "tool-tool-1",
                "image": "registry.example/lab/tool:latest",
                "image_id": "sha256:local",
            }
        ]
    if method == "InspectDockerContainer":
        return {
            "Image": "sha256:local",
            "Config": {"Labels": {"com.docker.compose.service": "tool"}},
        }
    return []


def read_containers(method, params):
    server = params.get("server")
    image = params.get("image")
    container = params.get("container")
    if method == "ListDockerContainers" and server == "lab-dev":
        return {
            "data": [
                {
                    "name": "tool-tool-1",
                    "image": "registry.example/lab/tool:latest",
                    "image_id": "sha256:local",
                },
                {
                    "name": "tool-old-1",
                    "image": "registry.example/lab/tool:latest",
                    "image_id": "sha256:stale",
                },
                {
                    "name": "lab-komodo-1",
                    "image": "registry.example/lab/tool:latest",
                    "image_id": "sha256:local",
                },
            ]
        }
    if method == "InspectDockerContainer":
        service = "komodo" if container == "lab-komodo-1" else "tool"
        image_id = "sha256:stale" if container == "tool-old-1" else "sha256:local"
        return {
            "Image": image_id,
            "Config": {"Labels": {"com.docker.compose.service": service}},
        }
    if method == "InspectDockerImage" and image == "sha256:stale":
        return {
            "Id": "sha256:stale",
            "Config": {"Labels": {}},
            "RepoDigests": [f"registry.example/lab/tool@sha256:{OLD}"],
        }
    if method == "InspectDockerImage":
        return {
            "Id": "sha256:local",
            "Config": {"Labels": {VERSION_LABEL: OLD}},
            "RepoDigests": [],
        }
    return read(method, params)


def box_status(host):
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
