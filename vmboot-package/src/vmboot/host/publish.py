"""Build lab wheels and images, then publish them on the registry."""

import re
import shlex
import shutil
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from vmboot.errors import VmbootError

_VERSION_LINE = re.compile(r'^(version\s*=\s*)"[^"]*"', re.MULTILINE)
_DIST_VERSION = re.compile(r"^[^-]+-(\d+(?:\.\d+)*)(?:-.*\.whl|\.tar\.gz)$")
_STAGE_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", "dist", ".venv"
)


KEEP_VERSIONS = 10


def utc_stamp(moment=None):
    moment = moment or datetime.now(UTC)
    return moment.strftime("%Y%m%d%H%M%S")


def release_version(base, stamp):
    stamp = str(stamp)
    if not re.fullmatch(r"\d{14}", stamp):
        raise VmbootError(f"Invalid version stamp {stamp}.")
    match = re.match(r"^(\d+)\.(\d+)(?:\.|$)", str(base))
    if not match:
        raise VmbootError(f"Invalid version base {base}.")
    return f"{match.group(1)}.{match.group(2)}.{stamp}"


def read_version(path):
    path = Path(path)
    if not path.is_file():
        raise VmbootError(f"Missing {path}.")
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    try:
        return data["project"]["version"]
    except KeyError as exc:
        raise VmbootError(f"{path} has no project version.") from exc


def rewrite_version(path, version):
    path = Path(path)
    text = path.read_text()
    updated, count = _VERSION_LINE.subn(rf'\1"{version}"', text, count=1)
    if count != 1:
        raise VmbootError(f"{path} has no project version.")
    path.write_text(updated)


def stage_package(root, package, stamp):
    root = Path(root)
    source = root / package
    project = source / "pyproject.toml"
    if not project.is_file():
        raise VmbootError(f"Missing {project}.")
    dest = root / "build" / "stage" / package
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest, ignore=_STAGE_IGNORE)
    version = release_version(read_version(dest / "pyproject.toml"), stamp)
    rewrite_version(dest / "pyproject.toml", version)
    return dest, version


def _matches_version(name, version):
    return f"-{version}-" in name or name.endswith(f"-{version}.tar.gz")


def stale_files(names, keep=KEEP_VERSIONS):
    versions = {}
    for name in names:
        match = _DIST_VERSION.match(name)
        if match:
            versions.setdefault(match.group(1), []).append(name)
    ordered = sorted(
        versions,
        key=lambda version: tuple(int(part) for part in version.split(".")),
        reverse=True,
    )
    return [name for version in ordered[keep:] for name in sorted(versions[version])]


class Publisher:
    def __init__(self, lab):
        self.lab = lab

    def python(self, name="", stamp=""):
        entries = self._selected(self.lab.inventory.python, name, "python")
        stamp = stamp or utc_stamp()
        for entry in entries:
            self._python_one(entry.name, stamp)
        return 0

    def image(self, name="", stamp=""):
        self._require_docker()
        entries = self._selected(self.lab.inventory.images, name, "image")
        stamp = stamp or utc_stamp()
        for entry in entries:
            self._image_one(entry, stamp)
        return 0

    def dependents(self, package):
        return tuple(item for item in self.lab.inventory.images if item.package == package)

    def _python_one(self, package, stamp):
        _stage, version = stage_package(self.lab.root, package, stamp)
        out_dir = self.lab.root / "build" / package / version
        self.lab.runner.run(
            ["uv", "build", "--out-dir", str(out_dir)],
            cwd=_stage,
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
        remote_dir = f"/srv/stratum-packages/{package}"
        vg = self.lab.registry()
        quoted = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted} && sudo chown vagrant:vagrant {quoted}",
            check=False,
        )
        if made.code != 0:
            raise VmbootError(made.detail(f"Could not create {remote_dir}."))
        for path in built:
            vg.upload(path, f"{remote_dir}/{path.name}")
        listed = vg.ssh(f"ls -1 {quoted}", check=False)
        if listed.code != 0:
            raise VmbootError(listed.detail(f"Could not list {remote_dir}."))
        stale = stale_files(line.strip() for line in listed.out.splitlines() if line.strip())
        if stale:
            targets = " ".join(shlex.quote(f"{remote_dir}/{name}") for name in stale)
            removed = vg.ssh(f"rm -f -- {targets}", check=False)
            if removed.code != 0:
                raise VmbootError(removed.detail(f"Could not prune {package}."))
            dropped = {_DIST_VERSION.match(name).group(1) for name in stale}
            print(f"Pruned {package}: removed {len(dropped)} old versions.")
        opened = vg.ssh(f"sudo chmod -R a+rX {quoted}", check=False)
        if opened.code != 0:
            raise VmbootError(opened.detail(f"Could not publish {package}."))
        print(f"Published {package} {version}.")

    def _image_one(self, spec, stamp):
        base = read_version(self.lab.root / spec.package / "pyproject.toml")
        version = release_version(base, stamp)
        if spec.context == spec.package:
            context, version = stage_package(self.lab.root, spec.package, stamp)
            build_args = []
        else:
            context = self.lab.root / spec.context
            index = self.lab.inventory.lab.pypi_url
            build_args = [
                "--build-arg",
                f"PACKAGE_VERSION={version}",
                "--build-arg",
                f"AZURE_INDEX_URL={index}",
            ]
        host = self.lab.inventory.lab.registry_host
        tag = f"{host}/stratum-platform/{spec.name}:{version}"
        latest = f"{host}/stratum-platform/{spec.name}:latest"
        self.lab.runner.run(
            [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                *build_args,
                "-t",
                tag,
                "-t",
                latest,
                str(context),
            ],
            check=True,
            stream=True,
        )
        self.lab.runner.run(["docker", "push", tag], check=True, stream=True)
        self.lab.runner.run(["docker", "push", latest], check=True, stream=True)
        print(f"Published {tag}.")
        print(f"Published {latest}.")

    def _selected(self, entries, name, kind):
        if not name:
            if not entries:
                raise VmbootError(f"inventory has no {kind} entries.")
            return entries
        found = tuple(item for item in entries if item.name == name)
        if not found:
            raise VmbootError(f"Unknown {kind} {name}.")
        return found

    def _require_docker(self):
        info = self.lab.runner.run(["docker", "info"], check=False)
        if info.code != 0:
            raise VmbootError("Start OrbStack.")
