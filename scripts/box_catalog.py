#!/usr/bin/env python3
"""Write the Vagrant catalogs for the public boxes from GitHub release JSON.

Usage: gh api --paginate --slurp repos/OWNER/REPO/releases | python3 scripts/box_catalog.py OUT

Writes OUT/boxes/stratum/base.json and OUT/boxes/stratum/agent.json.
"""

import json
import re
import sys
from pathlib import Path

NAMESPACE = "stratum"
ROLES = {
    "base": "Debian 13 with Docker and vmboot.",
    "agent": "stratum/base with the vmboot guest images already pulled.",
}
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def asset_name(role, version):
    return f"{NAMESPACE}-{role}-{version}.box"


def catalog(role, releases):
    versions = []
    for release in releases:
        match = TAG.match(release["tag_name"])
        if not match or release["draft"] or release["prerelease"]:
            continue
        version = release["tag_name"][1:]
        wanted = asset_name(role, version)
        asset = next((item for item in release["assets"] if item["name"] == wanted), None)
        if asset is None:
            raise ValueError(f"Release {release['tag_name']} has no {wanted}.")
        kind, _, checksum = (asset.get("digest") or "").partition(":")
        if kind != "sha256" or not checksum:
            raise ValueError(f"{wanted} has no SHA-256 digest.")
        provider = {
            "name": "libvirt",
            "url": asset["browser_download_url"],
            "checksum_type": "sha256",
            "checksum": checksum,
            "architecture": "amd64",
            "default_architecture": True,
        }
        key = tuple(int(part) for part in match.groups())
        versions.append((key, {"version": version, "providers": [provider]}))
    if not versions:
        raise ValueError(f"No release has a {NAMESPACE}/{role} box.")
    versions.sort(key=lambda item: item[0], reverse=True)
    return {
        "name": f"{NAMESPACE}/{role}",
        "description": ROLES[role],
        "versions": [entry for _key, entry in versions],
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    releases = [item for page in json.load(sys.stdin) for item in page]
    dest = Path(args[0]) / "boxes" / NAMESPACE
    try:
        built = {role: catalog(role, releases) for role in ROLES}
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    dest.mkdir(parents=True, exist_ok=True)
    for role, data in built.items():
        path = dest / f"{role}.json"
        path.write_text(json.dumps(data, indent=2) + "\n")
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
