#!/usr/bin/env bash
# Push image tags, retrying each one. Usage: scripts/push_image.sh <tag>...
set -euo pipefail

for tag in "$@"; do
  for attempt in 1 2 3; do
    if docker push "$tag"; then
      break
    fi
    if [ "$attempt" -eq 3 ]; then
      exit 1
    fi
    echo "Push of $tag failed (attempt $attempt). Retrying."
    sleep $((attempt * 20))
  done
done
