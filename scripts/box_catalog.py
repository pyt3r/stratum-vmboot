#!/usr/bin/env python3
"""Write the Vagrant catalogs for the public boxes from GitHub release JSON.

Usage: gh api --paginate --slurp repos/OWNER/REPO/releases | python3 scripts/box_catalog.py OUT

Writes OUT/boxes/stratvm/base.json, OUT/boxes/stratvm/agent.json, and
OUT/boxes/debian/trixie64.json.
"""

import json
import re
import sys
from pathlib import Path

NAMESPACE = "stratvm"
ROLES = {
    "base": "Debian 13 with Docker and Python, ready for stratvm.",
    "agent": "stratvm/base with the stratvm guest images already pulled.",
}
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d{14})$")
STAMPED = re.compile(rf"^{NAMESPACE}-(base|agent)-(\d+\.\d+\.\d{{14}})\.box$")
PARENT_TAG = "debian-trixie64-13.20260519.1"
PARENT_BOX = "debian-trixie64-13.20260519.1-libvirt-amd64.box"
PARENT_SHA256 = "69ece6e82bed2511b053c305d256cba6772abecbd424de59675630d44bc8b022"


def asset_name(role, version):
    return f"{NAMESPACE}-{role}-{version}.box"


def _provider(asset, checksum):
    return {
        "name": "libvirt",
        "url": asset["browser_download_url"],
        "checksum_type": "sha256",
        "checksum": checksum,
        "architecture": "amd64",
        "default_architecture": True,
    }


def _digest(asset):
    kind, _, checksum = (asset.get("digest") or "").partition(":")
    if kind != "sha256" or not checksum:
        raise ValueError(f"{asset['name']} has no SHA-256 digest.")
    return checksum


def catalog(role, releases):
    versions = []
    for release in releases:
        if not TAG.match(release["tag_name"]) or release["draft"] or release["prerelease"]:
            continue
        found = []
        has_stratvm_box = False
        for asset in release["assets"]:
            match = STAMPED.match(asset["name"])
            if match:
                has_stratvm_box = True
                if match.group(1) == role:
                    found.append((match.group(2), asset))
        if not has_stratvm_box:
            continue
        if len(found) != 1:
            raise ValueError(
                f"Release {release['tag_name']} needs exactly one {NAMESPACE}/{role} box."
            )
        version, asset = found[0]
        if version != release["tag_name"][1:]:
            raise ValueError(
                f"Release {release['tag_name']} box version {version} does not match the tag."
            )
        key = tuple(int(part) for part in version.split("."))
        versions.append(
            (key, {"version": version, "providers": [_provider(asset, _digest(asset))]})
        )
    versions.sort(key=lambda item: item[0], reverse=True)
    return {
        "name": f"{NAMESPACE}/{role}",
        "description": ROLES[role],
        "versions": [entry for _key, entry in versions],
    }


def parent_catalog(releases):
    release = next((item for item in releases if item["tag_name"] == PARENT_TAG), None)
    if release is None or release["draft"]:
        raise ValueError(f"Missing release {PARENT_TAG}.")
    asset = next((item for item in release["assets"] if item["name"] == PARENT_BOX), None)
    if asset is None:
        raise ValueError(f"Release {PARENT_TAG} has no {PARENT_BOX}.")
    checksum = _digest(asset)
    if checksum != PARENT_SHA256:
        raise ValueError(f"{PARENT_BOX} checksum {checksum} does not match {PARENT_SHA256}.")
    return {
        "name": "debian/trixie64",
        "description": "Debian 13 parent box, mirrored from the closed Vagrant registry.",
        "versions": [
            {
                "version": "13.20260519.1",
                "providers": [_provider(asset, checksum)],
            }
        ],
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    releases = [item for page in json.load(sys.stdin) for item in page]
    dest = Path(args[0]) / "boxes"
    try:
        built = {dest / NAMESPACE / f"{role}.json": catalog(role, releases) for role in ROLES}
        built[dest / "debian" / "trixie64.json"] = parent_catalog(releases)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    for path, data in built.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n")
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
