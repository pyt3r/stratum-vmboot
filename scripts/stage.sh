#!/bin/sh
# Copy a workspace package to build/stage/<package>, stamp its version, and print it.
# Usage: scripts/stage.sh <package> <stamp>
set -eu

if [ "$#" -ne 2 ]; then
  echo "Usage: scripts/stage.sh <package> <stamp>" >&2
  exit 1
fi

package=$1
stamp=$2
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)

exec python3 - "$root" "$package" "$stamp" <<'PY'
import re
import shutil
import sys
from pathlib import Path

root, package, stamp = sys.argv[1:]
if not re.fullmatch(r"\d{14}", stamp):
    print(f"Invalid version stamp {stamp}.", file=sys.stderr)
    sys.exit(1)
source = Path(root) / package
project = source / "pyproject.toml"
if not project.is_file():
    print(f"Missing {project}.", file=sys.stderr)
    sys.exit(1)
dest = Path(root) / "build" / "stage" / package
if dest.exists():
    shutil.rmtree(dest)
dest.parent.mkdir(parents=True, exist_ok=True)
shutil.copytree(
    source,
    dest,
    ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", "dist", ".venv"
    ),
)
text = (dest / "pyproject.toml").read_text()
found = re.search(r'^version\s*=\s*"([^"]*)"', text, re.MULTILINE)
if not found:
    print(f"{dest / 'pyproject.toml'} has no project version.", file=sys.stderr)
    sys.exit(1)
base = found.group(1)
match = re.match(r"^(\d+)\.(\d+)(?:\.|$)", base)
if not match:
    print(f"Invalid version base {base}.", file=sys.stderr)
    sys.exit(1)
version = f"{match.group(1)}.{match.group(2)}.{stamp}"
updated, count = re.subn(
    r'^(version\s*=\s*)"[^"]*"',
    rf'\1"{version}"',
    text,
    count=1,
    flags=re.MULTILINE,
)
if count != 1:
    print(f"{dest / 'pyproject.toml'} has no project version.", file=sys.stderr)
    sys.exit(1)
(dest / "pyproject.toml").write_text(updated)
print(version)
PY
