"""Read-only artifact report. Versions, drift, and the action that would fix each row."""

import json
import re
from dataclasses import dataclass

from stratvm.guest.stack import HELD_BACK
from stratvm.host.actions import release_names

STAMPED_TAG = re.compile(r"^\d+\.\d+\.\d{14}(?:\.dev)?$")
PUBLIC_TAG = re.compile(r"^\d+\.\d+\.\d{14}$")
DEV_TAG = re.compile(r"^\d+\.\d+\.\d{14}\.dev$")
_STAMPED_IN_TEXT = re.compile(r"\d+\.\d+\.\d{14}(?:\.dev)?")
VERSION_LABEL = "org.opencontainers.image.version"
PACKAGE_NAME_LABEL = "io.stratvm.package.name"
PACKAGE_VERSION_LABEL = "io.stratvm.package.version"
_MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.index.v1+json",
    )
)
_COLUMNS = ("vm", "kind", "artifact", "current", "latest", "behind", "action")
_HEADERS = ("VM", "KIND", "ARTIFACT", "CURRENT", "LATEST", "BEHIND", "ACTION")
_STOPPED = {"poweroff", "shutoff", "aborted"}


@dataclass(frozen=True)
class ReportRow:
    vm: str
    kind: str
    artifact: str
    current: str
    latest: str
    behind: str
    action: str

    def as_dict(self):
        return {column: getattr(self, column) for column in _COLUMNS}


def is_dev_version(version):
    return str(version).endswith(".dev")


def version_key(version):
    text = str(version)
    dev = 0
    if text.endswith(".dev"):
        text = text[: -len(".dev")]
        dev = 1
    parts = []
    for part in text.split("."):
        if part.isdigit():
            parts.append(int(part))
        else:
            parts.append(0)
    return (*parts, dev)


def split_channels(versions):
    public = []
    dev = []
    seen = set()
    for version in versions:
        version = str(version)
        if not version or version in seen:
            continue
        seen.add(version)
        if is_dev_version(version):
            dev.append(version)
        else:
            public.append(version)
    return public, dev


def stamped_versions(values):
    found = []
    seen = set()
    for value in values:
        value = str(value)
        if value in seen or not STAMPED_TAG.fullmatch(value):
            continue
        seen.add(value)
        found.append(value)
    return tuple(sorted(found, key=version_key))


def newest_stamped(values):
    ordered = stamped_versions(values)
    return ordered[-1] if ordered else ""


def behind_text(current, values):
    """How many stamped versions are newer than `current`.

    A current version missing from `values` is pruned. `unknown` is not a stamped version.
    """
    ordered = stamped_versions(values)
    latest = ordered[-1] if ordered else ""
    if not current or current == "unknown" or not STAMPED_TAG.fullmatch(str(current)):
        return "unknown", latest
    current = str(current)
    newer = [item for item in ordered if version_key(item) > version_key(current)]
    if current not in ordered:
        if not newer:
            return "0", latest
        return f">{len(newer)} (pruned)", latest
    return str(len(newer)), latest


def same_id(left, right):
    def norm(value):
        text = str(value or "").strip()
        if text.startswith("sha256:"):
            text = text[len("sha256:") :]
        return text

    return bool(norm(left) and norm(left) == norm(right))


def render_table(rows):
    records = [_HEADERS]
    records.extend(tuple(row.as_dict()[column] for column in _COLUMNS) for row in rows)
    widths = [max(len(cell) for cell in column) for column in zip(*records, strict=True)]
    lines = []
    for record in records:
        lines.append(
            "  ".join(
                cell.ljust(width) for cell, width in zip(record, widths, strict=True)
            ).rstrip()
        )
    return "\n".join(lines) + "\n"


def render_json(rows):
    return json.dumps([row.as_dict() for row in rows], indent=2) + "\n"


def report_rows(inventory, registry, guests, *, vm=""):
    rows = []
    for item in inventory.vms:
        if vm and item.name != vm:
            continue
        guest = guests.get(item.name) or {"state": "refused"}
        rows.extend(_vm_rows(inventory, registry, item, guest))
    if not vm:
        rows.extend(_publish_rows(inventory, registry))
    return rows


def _vm_rows(inventory, registry, vm, guest):
    state = guest.get("state") or "refused"
    if state == "refused":
        box = vm.box or inventory.lab.box
        return [
            ReportRow(vm.name, "box", box, "host refused box-status", "-", "-", "-"),
        ]
    rows = []
    if state != "running":
        rows.append(_power_row(inventory, vm, state))
    rows.extend(_box_rows(inventory, registry, vm, guest))
    rows.extend(_refresh_rows(inventory, registry, vm.name))
    if state != "running":
        return rows
    source, _image = inventory.lab.stratvm_for(vm)
    if guest.get("inspected") or source == "ghcr":
        rows.extend(_cli_rows(inventory, registry, vm, guest))
    if guest.get("inspected"):
        rows.extend(_image_rows(inventory, registry, vm, guest))
        rows.extend(_container_rows(inventory, registry, vm, guest))
    return rows


def _power_row(inventory, vm, state):
    if state == "not_created":
        action = _create_action(inventory, vm.name, rebuild=False)
        current = "not_created"
    else:
        action = _start_action(inventory, vm.name)
        current = "stopped" if state in _STOPPED or state == "stopped" else state
    return ReportRow(vm.name, "vm", "-", current, "-", "-", action)


def _box_rows(inventory, registry, vm, guest):
    expected = vm.box or inventory.lab.box
    current_box = guest.get("box") or ""
    current = guest.get("version") or ""
    if not current and not current_box:
        return []
    floating = (
        inventory.lab.owns_box(expected) and not vm.box_version and expected != inventory.lab.box
    )
    pinned = vm.box_version or (inventory.lab.box_version if expected == inventory.lab.box else "")
    catalogs = (registry.get("boxes") or {}).get(expected) or []
    mismatch = bool(current_box and current_box != expected)
    if floating:
        behind, latest = behind_text(current, catalogs)
        latest = latest or "-"
        shown = current or "unknown"
        if not current:
            behind = "unknown"
        stale = behind not in {"0", "unknown"} or mismatch
        action = _create_action(inventory, vm.name, rebuild=True) if stale else "-"
        return [ReportRow(vm.name, "box", expected, shown, latest, behind, action)]
    latest = pinned or "-"
    shown = current or "-"
    differs = mismatch or (bool(pinned) and shown != pinned)
    action = _create_action(inventory, vm.name, rebuild=True) if differs else "-"
    behind = "0" if pinned and shown == pinned and not mismatch else "-"
    return [ReportRow(vm.name, "box", expected, shown, latest, behind, action)]


def _cli_rows(inventory, registry, vm, guest):
    source, _image = inventory.lab.stratvm_for(vm)
    if source == "ghcr":
        return [ReportRow(vm.name, "package", "stratvm", "ghcr, not compared", "-", "-", "-")]
    return [_tracked_row(inventory, registry, vm, guest, "stratvm", "package", "stratvm")]


def _image_rows(inventory, registry, vm, guest):
    source, _image = inventory.lab.stratvm_for(vm)
    rows = []
    seen = set()
    for image in guest.get("images") or []:
        name = image.get("name") or ""
        if not name or name in seen:
            continue
        if name == "stratvm" and source == "ghcr":
            continue
        seen.add(name)
        if inventory.lab.image_source == "ghcr":
            rows.append(
                ReportRow(vm.name, "image", f"{name}:latest", "ghcr, not compared", "-", "-", "-")
            )
            continue
        rows.append(_tracked_row(inventory, registry, vm, guest, name, "image", f"{name}:latest"))
    return rows


def _tracked_row(inventory, registry, vm, guest, name, kind, artifact):
    info = (registry.get("images") or {}).get(name) or {}
    tags = info.get("tags") or []
    found = _guest_image(guest, name)
    pull = f"stratvm-pull-images-{vm.name}"
    latest = newest_stamped(tags) or "-"
    if not found or not found.get("version"):
        current = "missing" if not found else "unknown"
        behind = "-" if not found else "unknown"
        action = pull if not found else "-"
        return ReportRow(vm.name, kind, artifact, current, latest, behind, action)
    behind, stamped = behind_text(found["version"], tags)
    action = "-" if behind in {"0", "unknown"} else pull
    return ReportRow(
        vm.name,
        kind,
        artifact,
        found["version"],
        stamped or latest,
        behind,
        action,
    )


def _container_rows(inventory, registry, vm, guest):
    rows = []
    ghcr_images = inventory.lab.image_source == "ghcr"
    for container in guest.get("containers") or []:
        name = container.get("image") or ""
        info = (registry.get("images") or {}).get(name) or {}
        version = container.get("version") or ""
        if ghcr_images and name:
            current = "ghcr, not compared"
            latest = "-"
            behind = "-"
        elif version:
            behind, latest = behind_text(version, info.get("tags") or [])
            current = version
            latest = latest or "-"
        else:
            current, latest, behind = (
                "unknown",
                newest_stamped(info.get("tags") or []) or "-",
                "unknown",
            )
        service = container.get("service") or ""
        if service in HELD_BACK:
            action = _update_action(inventory, vm.name)
        elif container.get("local_id") and not same_id(
            container.get("image_id"), container.get("local_id")
        ):
            action = f"stratvm-update-containers-{vm.name}"
        else:
            action = "-"
        rows.append(
            ReportRow(
                vm.name,
                "container",
                container.get("name") or "-",
                current,
                latest,
                behind,
                action,
            )
        )
    return rows


def _refresh_rows(inventory, registry, vm_name):
    if inventory.lab.image_source == "ghcr":
        return []
    if vm_name not in release_names(inventory):
        return []
    rows = []
    seen = set()
    for image in inventory.refresh_images():
        if image.package in seen:
            continue
        seen.add(image.package)
        rows.append(
            _wheel_row(
                registry,
                vm_name,
                image.name,
                image.package,
                _wait_procedure(inventory, "refresh", vm_name),
            )
        )
    return rows


def _publish_rows(inventory, registry):
    if inventory.lab.image_source == "ghcr":
        return []
    return [
        _wheel_row(registry, "-", "stratvm", "stratvm", "Package & Push Images (all)"),
    ]


def _wheel_row(registry, vm, image, package, action_if_behind):
    info = (registry.get("images") or {}).get(image) or {}
    current = (info.get("packages") or {}).get(package) or ""
    wheels = (registry.get("wheels") or {}).get(package) or []
    latest = newest_stamped(wheels) or "-"
    if not current:
        return ReportRow(vm, "package", package, "unknown", latest, "unknown", "-")
    behind, stamped = behind_text(current, wheels)
    action = "-" if behind in {"0", "unknown"} else action_if_behind
    return ReportRow(vm, "package", package, current, stamped or latest, behind, action)


def _wait_procedure(inventory, verb, name):
    if not inventory.lab.core_vm:
        verb_label = {"create": "Create", "start": "Start", "update": "Update"}[verb]
        return f"{verb_label} VM {name}"
    admin = inventory.require_core()
    vm = inventory.vm(name)
    if vm.host != admin.host and verb in {"create", "update"}:
        return f"stratvm-{verb}-sync-and-wait-{name}"
    return f"stratvm-{verb}-and-wait-{name}"


def _create_action(inventory, name, *, rebuild):
    if inventory.is_core(name):
        return f"Create VM {name}"
    action = _wait_procedure(inventory, "create", name)
    if rebuild:
        return f"{action} (rebuilds VM)"
    return action


def _start_action(inventory, name):
    if inventory.is_core(name) or not inventory.lab.core_vm:
        return f"Start VM {name}"
    return _wait_procedure(inventory, "start", name)


def _update_action(inventory, name):
    if inventory.is_core(name) or not inventory.lab.core_vm:
        return f"Update VM {name}"
    return _wait_procedure(inventory, "update", name)


def _guest_image(guest, name):
    for image in guest.get("images") or []:
        if image.get("name") == name:
            return image
    return None


def _load_registry(inventory, fetch):
    boxes = {}
    names = []
    for vm in inventory.vms:
        box = vm.box or inventory.lab.box
        if box not in names:
            names.append(box)
    for name in names:
        status, _headers, body = fetch(f"/boxes/{name}/catalog.json")
        boxes[name] = _catalog_versions(body) if status == 200 else []
    wheels = {}
    for package in inventory.python:
        status, _headers, body = fetch(f"/pypi/simple/{package.name}/")
        wheels[package.name] = list(stamped_versions(_stamped_in(body))) if status == 200 else []
    images = {}
    for image in inventory.images:
        images[image.name] = _load_image(fetch, inventory, image.name, image.package)
    return {"boxes": boxes, "wheels": wheels, "images": images}


def _load_image(fetch, inventory, name, package):
    repo = inventory.lab.image_repo(name)
    status, _headers, body = fetch(f"/v2/{repo}/tags/list")
    tags = _tag_list(body) if status == 200 else []
    digests = {}
    labels = {}
    for tag in tags:
        if tag != "latest" and not STAMPED_TAG.fullmatch(tag):
            continue
        found, tag_labels = _manifest(fetch, inventory, name, tag)
        if tag == "latest":
            labels = tag_labels
        version = tag if STAMPED_TAG.fullmatch(tag) else ""
        if not version:
            version = tag_labels.get(VERSION_LABEL) or ""
            if not STAMPED_TAG.fullmatch(version):
                version = ""
        if version:
            for digest in found:
                digests[digest] = version
    packages = {}
    package_version = labels.get(PACKAGE_VERSION_LABEL) or ""
    if STAMPED_TAG.fullmatch(package_version):
        packages[package] = package_version
    version = labels.get(VERSION_LABEL) or ""
    if not STAMPED_TAG.fullmatch(version):
        version = newest_stamped(tags)
    return {
        "tags": tags,
        "version": version,
        "packages": packages,
        "digests": digests,
    }


def _manifest(fetch, inventory, name, tag):
    repo = inventory.lab.image_repo(name)
    status, headers, body = fetch(
        f"/v2/{repo}/manifests/{tag}",
        {"Accept": _MANIFEST_ACCEPT},
    )
    if status != 200:
        return [], {}
    payload = _json_object(body) or {}
    digests = []
    top = _digest_of(_header(headers, "docker-content-digest"))
    if top:
        digests.append(top)
    config, child = _manifest_target(payload)
    if child:
        status, headers, body = fetch(
            f"/v2/{repo}/manifests/{child}",
            {"Accept": _MANIFEST_ACCEPT},
        )
        if status != 200:
            return digests, {}
        payload = _json_object(body) or {}
        child_digest = _digest_of(_header(headers, "docker-content-digest"))
        if child_digest and child_digest not in digests:
            digests.append(child_digest)
        config, _nested = _manifest_target(payload)
    return digests, _blob_labels(fetch, inventory, name, config)


def _blob_labels(fetch, inventory, name, digest):
    if not digest:
        return {}
    repo = inventory.lab.image_repo(name)
    status, _headers, body = fetch(f"/v2/{repo}/blobs/{digest}")
    if status != 200:
        return {}
    payload = _json_object(body) or {}
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    labels = config.get("Labels") or config.get("labels") or {}
    return labels if isinstance(labels, dict) else {}


def _manifest_target(payload):
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    if config.get("digest"):
        return config["digest"], ""
    for item in payload.get("manifests") or []:
        if not isinstance(item, dict):
            continue
        platform = item.get("platform") or {}
        if platform.get("os") == "linux" and platform.get("architecture") == "amd64":
            return "", item.get("digest") or ""
    return "", ""


def _load_guests(inventory, read, box_status, vm):
    selected = [item for item in inventory.vms if not vm or item.name == vm]
    reported = {}
    for host in _hosts(selected):
        code, text = box_status(host)
        parsed = _json_object(text) if code == 0 else None
        rows = parsed.get("vms") if isinstance(parsed, dict) else None
        if not isinstance(rows, list):
            for item in selected:
                if item.host == host:
                    reported[item.name] = {"state": "refused"}
            continue
        by_name = {row.get("name"): row for row in rows if isinstance(row, dict)}
        for item in selected:
            if item.host != host:
                continue
            row = by_name.get(item.name)
            if not isinstance(row, dict):
                reported[item.name] = {"state": "refused"}
                continue
            reported[item.name] = {
                "state": _vm_state(row.get("state") or ""),
                "box": row.get("box") or "",
                "version": row.get("version") or "",
                "images": [],
                "containers": [],
            }
    servers = {
        item.get("name"): item for item in _items(read("ListServers", {})) if isinstance(item, dict)
    }
    for item in selected:
        guest = reported.get(item.name)
        if not guest or guest.get("state") != "running":
            continue
        if item.hostname not in servers:
            continue
        state = _object(read("GetServerState", {"server": item.hostname}))
        if state.get("status") != "Ok":
            continue
        images = _server_images(read, inventory, item.hostname)
        guest["images"] = images
        guest["containers"] = _server_containers(read, inventory, item.hostname, images)
        guest["inspected"] = True
    return reported


def _server_images(read, inventory, server):
    found = []
    seen = set()
    for item in _items(read("ListDockerImages", {"server": server})):
        if not isinstance(item, dict):
            continue
        tags = item.get("tags") or []
        name = ""
        reference = ""
        for tag in tags:
            name = _image_name(tag, inventory)
            if name:
                reference = tag
                break
        if not name and item.get("name"):
            name = _image_name(item["name"], inventory)
            reference = item["name"]
        if not name or name in seen:
            continue
        seen.add(name)
        inspected = _object(read("InspectDockerImage", {"server": server, "image": reference}))
        labels = _inspect_labels(inspected)
        digests = list(item.get("digests") or [])
        digests.extend(inspected.get("RepoDigests") or [])
        version = labels.get(VERSION_LABEL) or ""
        if not STAMPED_TAG.fullmatch(version):
            version = ""
        found.append(
            {
                "name": name,
                "reference": reference,
                "id": item.get("id") or inspected.get("Id") or "",
                "version": version,
                "labels": labels,
                "digests": digests,
            }
        )
    return found


def _server_containers(read, inventory, server, images):
    by_key = {}
    for image in images:
        by_key[_ref_key(image.get("reference") or "")] = image
    rows = []
    for item in _items(read("ListDockerContainers", {"server": server})):
        if not isinstance(item, dict):
            continue
        reference = item.get("image") or ""
        name = _image_name(reference, inventory)
        if not name:
            continue
        inspected = _object(
            read(
                "InspectDockerContainer",
                {"server": server, "container": item.get("name") or ""},
            )
        )
        labels = _inspect_labels(inspected)
        image_id = item.get("image_id") or inspected.get("Image") or ""
        local = by_key.get(_ref_key(reference))
        digests = []
        version = ""
        if local and same_id(image_id, local.get("id")) and local.get("version"):
            version = local["version"]
        else:
            image_inspect = _object(
                read("InspectDockerImage", {"server": server, "image": image_id or reference})
            )
            version = _inspect_labels(image_inspect).get(VERSION_LABEL) or ""
            if not STAMPED_TAG.fullmatch(version):
                version = ""
            digests = list(image_inspect.get("RepoDigests") or [])
        rows.append(
            {
                "name": item.get("name") or "",
                "image": name,
                "reference": reference,
                "image_id": image_id,
                "local_id": (local or {}).get("id") or "",
                "service": labels.get("com.docker.compose.service") or "",
                "version": version,
                "digests": digests,
            }
        )
    return rows


def _apply_digest_versions(registry, guests):
    for guest in guests.values():
        for image in guest.get("images") or []:
            if image.get("version"):
                continue
            info = (registry.get("images") or {}).get(image.get("name") or "") or {}
            image["version"] = _version_from_digests(image.get("digests") or [], info)
        for container in guest.get("containers") or []:
            if container.get("version"):
                continue
            info = (registry.get("images") or {}).get(container.get("image") or "") or {}
            if container.get("digests"):
                container["version"] = _version_from_digests(container["digests"], info)
                continue
            matched = _guest_image(guest, container.get("image") or "")
            if (
                matched
                and matched.get("version")
                and same_id(container.get("image_id"), matched.get("id"))
            ):
                container["version"] = matched["version"]


def _version_from_digests(digests, info):
    known = (info or {}).get("digests") or {}
    for digest in digests:
        key = _digest_of(digest)
        if key and key in known:
            return known[key]
    return ""


def gather_report(inventory, fetch, read, box_status, *, vm=""):
    """Build the report from registry HTTP, Komodo reads, and one box-status call per host."""
    if vm:
        inventory.vm(vm)
    registry = _load_registry(inventory, fetch)
    guests = _load_guests(inventory, read, box_status, vm)
    _apply_digest_versions(registry, guests)
    return report_rows(inventory, registry, guests, vm=vm)


def _catalog_versions(body):
    payload = _json_object(body) or {}
    versions = []
    for item in payload.get("versions") or []:
        if isinstance(item, dict) and item.get("version"):
            versions.append(str(item["version"]))
    return versions


def _stamped_in(body):
    return _STAMPED_IN_TEXT.findall(body or "")


def _tag_list(body):
    payload = _json_object(body) or {}
    tags = payload.get("tags") if isinstance(payload, dict) else None
    if not isinstance(tags, list):
        return []
    return [str(tag) for tag in tags if tag]


def _json_object(text):
    if not text:
        return None
    start = str(text).find("{")
    if start < 0:
        return None
    try:
        data, _end = json.JSONDecoder().raw_decode(str(text)[start:])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _header(headers, name):
    for key, value in (headers or {}).items():
        if str(key).lower() == name:
            return value or ""
    return ""


def _digest_of(value):
    text = str(value or "").strip().strip('"')
    if "@" in text:
        text = text.split("@", 1)[1]
    if text.startswith("sha256:") and len(text) > len("sha256:"):
        return text
    return ""


def _hosts(vms):
    found = []
    for vm in vms:
        if vm.host not in found:
            found.append(vm.host)
    return found


def _items(obj):
    if isinstance(obj, dict) and "data" in obj:
        obj = obj["data"]
    if isinstance(obj, dict):
        if obj.get("error"):
            return []
        obj = [obj]
    if not isinstance(obj, list):
        return []
    return obj


def _object(obj):
    if isinstance(obj, dict) and isinstance(obj.get("data"), dict) and "status" not in obj:
        return obj["data"]
    return obj if isinstance(obj, dict) else {}


def _vm_state(raw):
    if raw == "running":
        return "running"
    if raw == "not_created":
        return "not_created"
    if raw in _STOPPED:
        return "stopped"
    return raw or "unknown"


def _image_name(reference, inventory):
    key = _ref_key(reference)
    for image in inventory.images:
        markers = [f"{inventory.lab.image_namespace}/{image.name}"]
        if image.ghcr:
            markers.append(_ref_key(image.ghcr))
        if key == image.name or key.startswith(image.name + ":"):
            return image.name
        for marker in markers:
            if not marker:
                continue
            index = key.find(marker)
            if index < 0:
                continue
            end = index + len(marker)
            if end == len(key) or key[end] in ":/":
                return image.name
    return ""


def _ref_key(reference):
    text = str(reference or "").split("@", 1)[0]
    parts = text.split("/")
    if parts and ("." in parts[0] or ":" in parts[0]):
        text = "/".join(parts[1:])
    return text


def _inspect_labels(inspected):
    config = inspected.get("Config") if isinstance(inspected.get("Config"), dict) else {}
    labels = config.get("Labels") or config.get("labels") or {}
    return labels if isinstance(labels, dict) else {}
