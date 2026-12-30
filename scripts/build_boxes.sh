#!/bin/bash
# Build stratvm/base and stratvm/agent with the same path the lab uses offline.
# Usage: scripts/build_boxes.sh VERSION IMAGE PARENT_BOX OUT_DIR
set -euo pipefail

VERSION="${1:?version}"
IMAGE="${2:?image}"
PARENT_BOX="${3:?parent box}"
OUT="${4:-boxes}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STRATVM="${STRATVM:-$ROOT/.venv/bin/stratvm}"
case "$PARENT_BOX" in
  /*) ;;
  *) PARENT_BOX="$ROOT/$PARENT_BOX" ;;
esac
case "$OUT" in
  /*) ;;
  *) OUT="$ROOT/$OUT" ;;
esac

mkdir -p "$OUT"
install -d -m 700 "$ROOT/ci/secrets"
if [[ -n "${GHCR_TOKEN:-}" ]]; then
  (umask 077 && printf '%s' "$GHCR_TOKEN" > "$ROOT/ci/secrets/ghcr-token")
fi

cd "$ROOT/ci"
"$STRATVM" host box build base --version "$VERSION" \
  --parent "$PARENT_BOX" --image "$IMAGE" \
  --output "$OUT/stratvm-base-$VERSION.box"
"$STRATVM" host box build agent --version "$VERSION" \
  --parent "$OUT/stratvm-base-$VERSION.box" --image "$IMAGE" \
  --output "$OUT/stratvm-agent-$VERSION.box"
rm -rf "$ROOT/ci/secrets"
