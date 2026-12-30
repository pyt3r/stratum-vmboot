#!/usr/bin/env python3
"""Build the guest bundle, install it, and run its launcher on system Python.

Run as root in a throwaway Debian container: /usr/bin/python3 scripts/bundle_smoke.py
"""

import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "stratvm-package"


def main():
    version = tomllib.loads((PACKAGE / "pyproject.toml").read_text())["project"]["version"]
    with tempfile.TemporaryDirectory() as tmp:
        # The source tree has no metadata, so lend it some to build the bundle.
        info = Path(tmp) / f"stratvm-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: stratvm\nVersion: {version}\n"
        )
        sys.path[:0] = [tmp, str(PACKAGE / "src")]
        from stratvm.host.bundle import build_bundle, install_script
        from stratvm.inventory import GuestLayout

        bundle = build_bundle(version=version)
        guest = GuestLayout()
        os.makedirs(guest.work_dir, exist_ok=True)
        os.makedirs(guest.generated, exist_ok=True)
        Path(guest.generated, "bootstrap.env").write_text(f"STRATVM_WORK={guest.work_dir}\n")
        upload = Path(tmp) / "bundle.tar"
        upload.write_bytes(bundle.data)
        script = install_script(str(upload), bundle.digest, guest.generated, socket=False)
        subprocess.run(["sh", "-s"], input=script, text=True, check=True)
    subprocess.run(["/usr/local/bin/stratvm", "--help"], check=True)
    print(f"Bundle {bundle.version} {bundle.digest[:12]} runs on Python {sys.version.split()[0]}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
