"""Start stratvm from this bundle. python3 -I leaves the bundle off sys.path."""

import sys
from pathlib import Path

# Resolving pins this run to one installed copy, even if an update moves `current`.
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))

from stratvm.guest.launch import launch  # noqa: E402

raise SystemExit(launch(sys.argv[1:]))
