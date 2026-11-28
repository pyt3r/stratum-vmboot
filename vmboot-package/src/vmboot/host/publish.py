"""Build the vmboot wheel and image, then publish them on the registry."""

import shlex
import tomllib
from pathlib import Path

from vmboot.errors import VmbootError

PACKAGE = "vmboot-package"
IMAGE_REPO = "stratum-platform/vmboot"
MANIFEST_ACCEPT = (
    "application/vnd.docker.distribution.manifest.v2+json, "
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.oci.image.index.v1+json"
)


def package_version(root):
    path = Path(root) / PACKAGE / "pyproject.toml"
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    return data["project"]["version"]


def _matches_version(name, version):
    return f"-{version}-" in name or name.endswith(f"-{version}.tar.gz")


class Publisher:
    def __init__(self, lab):
        self.lab = lab

    def python(self):
        version = package_version(self.lab.root)
        remote_dir = f"/srv/stratum-packages/{PACKAGE}"
        vg = self.lab.registry()
        if self._remote_has_version(vg, remote_dir, version):
            raise VmbootError(f"{PACKAGE} {version} is already on the registry.")
        out_dir = self.lab.root / "build" / PACKAGE / version
        self.lab.runner.run(
            ["uv", "build", "--package", PACKAGE, "--out-dir", str(out_dir)],
            cwd=self.lab.root,
            check=True,
        )
        if not out_dir.is_dir():
            raise VmbootError(f"uv build did not write {out_dir}.")
        built = sorted(
            (
                path
                for path in out_dir.iterdir()
                if path.is_file() and _matches_version(path.name, version)
            ),
            key=lambda path: path.name,
        )
        wheels = [path for path in built if path.suffix == ".whl"]
        if not wheels:
            raise VmbootError(f"uv build did not write a wheel for {version}.")
        quoted = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted} && sudo chown vagrant:vagrant {quoted}",
            check=False,
        )
        if made.code != 0:
            raise VmbootError(made.detail(f"Could not create {remote_dir}."))
        for path in built:
            vg.upload(path, f"{remote_dir}/{path.name}")
        opened = vg.ssh(f"sudo chmod -R a+rX {quoted}", check=False)
        if opened.code != 0:
            raise VmbootError(opened.detail(f"Could not publish {PACKAGE}."))
        print(f"Published {PACKAGE} {version}.")
        return 0

    def image(self):
        info = self.lab.runner.run(["docker", "info"], check=False)
        if info.code != 0:
            raise VmbootError("Start OrbStack.")
        version = package_version(self.lab.root)
        host = self.lab.inventory.lab.registry_host
        tag = f"{host}/{IMAGE_REPO}:{version}"
        url = f"{self.lab.inventory.lab.registry_url}/v2/{IMAGE_REPO}/manifests/{version}"
        if self._manifest_exists(url):
            raise VmbootError(f"{tag} is already on the registry.")
        self.lab.runner.run(
            [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                "-t",
                tag,
                str(self.lab.root / PACKAGE),
            ],
            check=True,
            stream=True,
        )
        self.lab.runner.run(["docker", "push", tag], check=True, stream=True)
        print(f"Published {tag}.")
        print(f'vmboot_registry_image = "{tag}"')
        return 0

    def _remote_has_version(self, vg, remote_dir, version):
        directory = shlex.quote(remote_dir)
        wheel = shlex.quote(f"*-{version}-*")
        sdist = shlex.quote(f"*-{version}.tar.gz")
        script = (
            f"if [ -d {directory} ]; then "
            f"find {directory} -type f \\( -name {wheel} -o -name {sdist} \\) -print -quit; "
            f"fi"
        )
        result = vg.ssh(script, check=False)
        if result.code != 0:
            raise VmbootError(result.detail(f"Could not read {remote_dir}."))
        return bool(result.out.strip())

    def _manifest_exists(self, url):
        result = self.lab.runner.run(
            [
                "curl",
                "-fsI",
                "-o",
                "/dev/null",
                "-H",
                f"Accept: {MANIFEST_ACCEPT}",
                url,
            ],
            check=False,
        )
        return result.code == 0
