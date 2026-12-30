"""Prepare the guest environment, then run the CLI."""

import os
import sys
from pathlib import Path

from stratvm.envfile import load
from stratvm.run import Runner

INSTALL_ROOT = Path("/usr/local/lib/stratvm")
LAUNCHER = "/usr/local/bin/stratvm"
ENV_LINK = INSTALL_ROOT / "bootstrap.env"


def self_command(*args):
    """Argv that runs this same copy of stratvm in a new process."""
    root = str(Path(__file__).resolve().parents[2])
    code = (
        f"import sys; sys.path.insert(0, {root!r}); "
        "from stratvm.cli import main; raise SystemExit(main())"
    )
    return [sys.executable, "-I", "-u", "-c", code, *args]


def launch(argv, env_file=ENV_LINK, runner=None, main=None):
    values = load(env_file)
    if not values.get("STRATVM_WORK"):
        print(f"{env_file} is missing or has no STRATVM_WORK.", file=sys.stderr)
        return 1
    os.environ.update(values)
    work = values["STRATVM_WORK"]
    overlay = Path(values.get("STRATVM_OVERLAY") or "/nonexistent")
    if overlay.is_dir() and any(overlay.iterdir()):
        result = (runner or Runner()).run(["cp", "-a", f"{overlay}/.", f"{work}/"])
        if result.code != 0:
            print(result.detail(f"Could not apply {overlay}."), file=sys.stderr)
            return 1
    os.chdir(work)
    if main is None:
        from stratvm.cli import main
    return main(argv)
