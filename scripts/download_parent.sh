#!/bin/bash
# Download the pinned Debian parent box and check its SHA-256.
set -euo pipefail

PARENT_TAG="${PARENT_TAG:-debian-trixie64-13.20260519.1}"
PARENT_BOX="${PARENT_BOX:-debian-trixie64-13.20260519.1-libvirt-amd64.box}"
PARENT_SHA256="${PARENT_SHA256:-69ece6e82bed2511b053c305d256cba6772abecbd424de59675630d44bc8b022}"
DEST="${1:-boxes}"

mkdir -p "$DEST"
gh release download "$PARENT_TAG" --pattern "$PARENT_BOX" --dir "$DEST"
echo "$PARENT_SHA256  $DEST/$PARENT_BOX" | sha256sum -c -
