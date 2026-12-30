"""Build lab wheels and images, then publish them on the registry."""

import re
import shlex
import shutil
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from stratvm.artifacts import STAMPED_TAG, split_channels, version_key
from stratvm.errors import StratvmError
from stratvm.host.registry_store import images_container

_VERSION_LINE = re.compile(r'^(version\s*=\s*)"[^"]*"', re.MULTILINE)
_DIST_VERSION = re.compile(r"^[^-]+-(\d+(?:\.\d+)*(?:\.dev)?)(?:-.*\.whl|\.tar\.gz)$")
_STAGE_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", "dist", ".venv"
)


KEEP_VERSIONS = 10
KEEP_IMAGE_TAGS = 10
REGISTRY_POLLS = 30


def utc_stamp(moment=None):
    moment = moment or datetime.now(UTC)
    return moment.strftime("%Y%m%d%H%M%S")


def release_version(base, stamp):
    stamp = str(stamp)
    if not re.fullmatch(r"\d{14}", stamp):
        raise StratvmError(f"Invalid version stamp {stamp}.")
    match = re.match(r"^(\d+)\.(\d+)(?:\.|$)", str(base))
    if not match:
        raise StratvmError(f"Invalid version base {base}.")
    return f"{match.group(1)}.{match.group(2)}.{stamp}"


def lab_version(base, stamp):
    """Local registry artifacts. Public catalogs keep MAJOR.MINOR.<stamp>."""
    return release_version(base, stamp) + ".dev"


def read_version(path):
    path = Path(path)
    if not path.is_file():
        raise StratvmError(f"Missing {path}.")
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    try:
        return data["project"]["version"]
    except KeyError as exc:
        raise StratvmError(f"{path} has no project version.") from exc


def rewrite_version(path, version):
    path = Path(path)
    text = path.read_text()
    updated, count = _VERSION_LINE.subn(rf'\1"{version}"', text, count=1)
    if count != 1:
        raise StratvmError(f"{path} has no project version.")
    path.write_text(updated)


def stage_package(root, package, source, stamp):
    root = Path(root)
    source = Path(source)
    project = source / "pyproject.toml"
    if not project.is_file():
        raise StratvmError(f"Missing {project}.")
    dest = root / "build" / "stage" / package
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest, ignore=_STAGE_IGNORE)
    version = lab_version(read_version(dest / "pyproject.toml"), stamp)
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
    public, dev = split_channels(versions)
    stale = set(sorted(public, key=version_key, reverse=True)[keep:])
    stale.update(sorted(dev, key=version_key, reverse=True)[keep:])
    ordered = sorted(stale, key=version_key, reverse=True)
    return [name for version in ordered for name in sorted(versions[version])]


def newest_dist_version(names):
    found = []
    seen = set()
    for name in names:
        match = _DIST_VERSION.match(str(name))
        if not match or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        found.append(match.group(1))
    if not found:
        return ""
    return max(found, key=version_key)


def stale_tags(tags, keep=KEEP_IMAGE_TAGS):
    """Stamped image tags past the newest `keep` in each channel.

    `latest` and any tag that is not `X.Y.<14 digits>` or that stamp plus `.dev` stay.
    Public tags and `.dev` tags are kept separately.
    """
    stamped = []
    seen = set()
    for tag in tags:
        tag = str(tag)
        if not tag or tag in seen or not STAMPED_TAG.fullmatch(tag):
            continue
        seen.add(tag)
        stamped.append(tag)
    public, dev = split_channels(stamped)
    stale = sorted(public, key=version_key, reverse=True)[keep:]
    stale.extend(sorted(dev, key=version_key, reverse=True)[keep:])
    return stale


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
        self._prune_images(entry.name for entry in entries)
        return 0

    def dependents(self, package):
        return tuple(item for item in self.lab.inventory.images if item.package == package)

    def _python_one(self, package, stamp):
        source = self.lab.inventory.package_dir(self.lab.root, package)
        _stage, version = stage_package(self.lab.root, package, source, stamp)
        out_dir = self.lab.root / "build" / package / version
        self.lab.runner.run(
            ["uv", "build", "--out-dir", str(out_dir)],
            cwd=_stage,
            check=True,
        )
        if not out_dir.is_dir():
            raise StratvmError(f"uv build did not write {out_dir}.")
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
            raise StratvmError(f"uv build did not write a wheel for {version}.")
        remote_dir = f"{self.lab.inventory.lab.guest.packages}/{package}"
        vg = self.lab.registry()
        quoted = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted} && sudo chown vagrant:vagrant {quoted}",
            check=False,
        )
        if made.code != 0:
            raise StratvmError(made.detail(f"Could not create {remote_dir}."))
        for path in built:
            vg.upload(path, f"{remote_dir}/{path.name}")
        listed = vg.ssh(f"ls -1 {quoted}", check=False)
        if listed.code != 0:
            raise StratvmError(listed.detail(f"Could not list {remote_dir}."))
        stale = stale_files(line.strip() for line in listed.out.splitlines() if line.strip())
        if stale:
            targets = " ".join(shlex.quote(f"{remote_dir}/{name}") for name in stale)
            removed = vg.ssh(f"rm -f -- {targets}", check=False)
            if removed.code != 0:
                raise StratvmError(removed.detail(f"Could not prune {package}."))
            dropped = {_DIST_VERSION.match(name).group(1) for name in stale}
            print(f"Pruned {package}: removed {len(dropped)} old versions.")
        opened = vg.ssh(f"sudo chmod -R a+rX {quoted}", check=False)
        if opened.code != 0:
            raise StratvmError(opened.detail(f"Could not publish {package}."))
        print(f"Published {package} {version}.")

    def _image_one(self, spec, stamp):
        source = self.lab.inventory.package_dir(self.lab.root, spec.package)
        context = self.lab.inventory.context_dir(self.lab.root, spec.context)
        base = read_version(source / "pyproject.toml")
        version = lab_version(base, stamp)
        package_version = self._published_version(spec.package)
        index = self.lab.inventory.lab.pypi_url
        build_args = [
            "--build-arg",
            f"PACKAGE_VERSION={package_version}",
            "--build-arg",
            f"IMAGE_VERSION={version}",
            "--build-arg",
            f"PACKAGE_INDEX_URL={index}",
        ]
        file_args = ["-f", str(context / spec.dockerfile)] if spec.dockerfile else []
        host = self.lab.inventory.lab.registry_host
        repo = self.lab.inventory.lab.image_repo(spec.name)
        tag = f"{host}/{repo}:{version}"
        latest = f"{host}/{repo}:latest"
        self.lab.runner.run(
            [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                *build_args,
                *file_args,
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

    def _published_version(self, package):
        remote = f"{self.lab.inventory.lab.guest.packages}/{package}"
        listed = self.lab.registry().ssh(f"ls -1 {shlex.quote(remote)}", check=False)
        names = []
        if listed.code == 0:
            names = [line.strip() for line in listed.out.splitlines() if line.strip()]
        version = newest_dist_version(names)
        if not version:
            raise StratvmError(
                f"{package} is not on the registry. "
                f"Run stratvm host publish python {package} first."
            )
        print(f"Using {package} {version}.")
        return version

    def _prune_images(self, names):
        vg = self.lab.registry()
        removed_any = False
        guest = self.lab.inventory.lab.guest
        namespace = self.lab.inventory.lab.image_namespace
        for name in names:
            tags_dir = (
                f"{guest.images}/docker/registry/v2/repositories/{namespace}/{name}/_manifests/tags"
            )
            listed = vg.ssh(f"ls -1 {shlex.quote(tags_dir)}", check=False)
            if listed.code != 0:
                raise StratvmError(listed.detail(f"Could not list tags for {name}."))
            stale = stale_tags(line.strip() for line in listed.out.splitlines() if line.strip())
            if not stale:
                continue
            targets = " ".join(shlex.quote(f"{tags_dir}/{tag}") for tag in stale)
            removed = vg.ssh(f"sudo rm -rf -- {targets}", check=False)
            if removed.code != 0:
                raise StratvmError(removed.detail(f"Could not prune {name}."))
            removed_any = True
            print(f"Pruned {name}: removed {len(stale)} old tags.")
        if not removed_any:
            return
        container = images_container(self.lab)
        collected = vg.ssh(
            f"sudo docker exec {container} registry garbage-collect "
            "--delete-untagged /etc/distribution/config.yml",
            check=False,
        )
        if collected.code != 0:
            raise StratvmError(collected.detail("Could not garbage-collect the image registry."))
        restarted = vg.ssh(f"sudo docker restart {container}", check=False)
        if restarted.code != 0:
            raise StratvmError(restarted.detail("Could not restart the image registry."))
        self._wait_for_registry(vg)

    def _wait_for_registry(self, vg):
        command = (
            f"sudo docker exec {images_container(self.lab)} wget -q -O- http://127.0.0.1:5000/v2/"
        )
        for _ in range(REGISTRY_POLLS):
            result = vg.ssh(command, check=False)
            if result.code == 0:
                return
            self.lab.sleep(2)
        raise StratvmError("The image registry did not answer.")

    def _selected(self, entries, name, kind):
        if not name:
            if not entries:
                raise StratvmError(f"inventory has no {kind} entries.")
            return entries
        found = tuple(item for item in entries if item.name == name)
        if not found:
            raise StratvmError(f"Unknown {kind} {name}.")
        return found

    def _require_docker(self):
        info = self.lab.runner.run(["docker", "info"], check=False)
        if info.code != 0:
            raise StratvmError("Start OrbStack.")
