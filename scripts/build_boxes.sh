#!/bin/bash
# Build stratvm/base and stratvm/agent with the same path the lab uses offline.
# Usage: scripts/build_boxes.sh VERSION PARENT_BOX OUT_DIR
set -euo pipefail

VERSION="${1:?version}"
PARENT_BOX="${2:?parent box}"
OUT="${3:-boxes}"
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

cd "$ROOT/ci"
"$STRATVM" host box build base --version "$VERSION" \
  --parent "$PARENT_BOX" \
  --output "$OUT/stratvm-base-$VERSION.box"
"$STRATVM" host box build agent --version "$VERSION" \
  --parent "$OUT/stratvm-base-$VERSION.box" \
  --output "$OUT/stratvm-agent-$VERSION.box"
