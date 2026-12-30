"""Copy the last public stratvm releases onto the lab registry."""

import json
import shlex
import urllib.error
import urllib.request

from stratvm.artifacts import PUBLIC_TAG, stamped_versions
from stratvm.errors import StratvmError
from stratvm.host.boxes import KEEP_BOX_VERSIONS, Boxes
from stratvm.host.publish import _DIST_VERSION

PUBLIC_IMAGE = "pyt3r/stratvm"
PUBLIC_PACKAGE = "stratvm"


class Backup:
    def __init__(self, lab, *, fetch=None, keep=KEEP_BOX_VERSIONS):
        self.lab = lab
        self.fetch = fetch or _fetch
        self.keep = keep
        self.boxes = Boxes(lab)

    def run(self):
        inventory = self.lab.inventory
        inventory.require_registry()
        lab = inventory.lab
        if not lab.public_boxes:
            raise StratvmError("public_boxes is empty, so there is no public catalog to copy.")
        self.lab.registry()
        self._boxes()
        self._images()
        self._wheels()
        print("Backed up the public stratvm releases.")
        return 0

    def _boxes(self):
        lab = self.lab.inventory.lab
        names = [lab.box, lab.box_name("base"), lab.box_name("agent")]
        for name in names:
            catalog = self._catalog(name)
            versions = [
                str(item.get("version"))
                for item in catalog.get("versions") or []
                if item.get("version")
            ]
            if name == lab.box:
                wanted = [lab.box_version] if lab.box_version in versions else versions[:1]
            else:
                wanted = list(stamped_versions(versions)[-self.keep :])
            if not wanted:
                raise StratvmError(f"The public catalog for {name} has no versions to copy.")
            for version in wanted:
                url = _provider_url(catalog, version)
                if not url:
                    raise StratvmError(f"The public catalog for {name} {version} has no box URL.")
                dest = self.boxes.box_path(name, version)
                print(f"Copying {name} {version}.")
                self.boxes._download(url, dest)
                self.boxes.push(name, version, dest, _parent_text(lab, name, version))

    def _images(self):
        lab = self.lab.inventory.lab
        versions = self._hub_versions()
        if not versions:
            raise StratvmError(f"Docker Hub has no stamped {PUBLIC_IMAGE} tags.")
        host = lab.registry_host
        repo = lab.image_repo("stratvm")
        for version in versions:
            source = f"{PUBLIC_IMAGE}:{version}"
            tag = f"{host}/{repo}:{version}"
            print(f"Copying {source}.")
            self._docker(["pull", source])
            self._docker(["tag", source, tag])
            self._docker(["push", tag])
        newest = f"{host}/{repo}:latest"
        self._docker(["tag", f"{PUBLIC_IMAGE}:{versions[-1]}", newest])
        self._docker(["push", newest])
        self._prune_public_image_tags()

    def _wheels(self):
        versions = self._pypi_versions()
        if not versions:
            raise StratvmError(f"PyPI has no stamped {PUBLIC_PACKAGE} releases.")
        remote_dir = f"{self.lab.inventory.lab.guest.packages}/{PUBLIC_PACKAGE}"
        vg = self.lab.registry()
        quoted = shlex.quote(remote_dir)
        made = vg.ssh(
            f"sudo mkdir -p {quoted} && sudo chown vagrant:vagrant {quoted}",
            check=False,
        )
        if made.code != 0:
            raise StratvmError(made.detail(f"Could not create {remote_dir}."))
        dest_dir = self.lab.root / "build" / "backup" / PUBLIC_PACKAGE
        dest_dir.mkdir(parents=True, exist_ok=True)
        for version in versions:
            for url, name in self._pypi_files(version):
                dest = dest_dir / name
                print(f"Copying {name}.")
                self.boxes._download(url, dest)
                vg.upload(dest, f"{remote_dir}/{name}")
        listed = vg.ssh(f"ls -1 {quoted}", check=False)
        if listed.code != 0:
            raise StratvmError(listed.detail(f"Could not list {remote_dir}."))
        names = [line.strip() for line in listed.out.splitlines() if line.strip()]
        stale = _stale_public_wheels(names, self.keep)
        if stale:
            targets = " ".join(shlex.quote(f"{remote_dir}/{name}") for name in stale)
            removed = vg.ssh(f"rm -f -- {targets}", check=False)
            if removed.code != 0:
                raise StratvmError(removed.detail(f"Could not prune {PUBLIC_PACKAGE}."))
            print(f"Pruned {PUBLIC_PACKAGE}: removed {len(stale)} old public files.")
        opened = vg.ssh(f"sudo chmod -R a+rX {quoted}", check=False)
        if opened.code != 0:
            raise StratvmError(opened.detail(f"Could not publish {PUBLIC_PACKAGE}."))

    def _catalog(self, name):
        url = self.lab.inventory.lab.public_catalog_url(name)
        status, body = self.fetch(url)
        if status != 200:
            raise StratvmError(f"Could not read {url}.")
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise StratvmError(f"{url} is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise StratvmError(f"{url} is not valid JSON.")
        return data

    def _hub_versions(self):
        url = f"https://hub.docker.com/v2/repositories/{PUBLIC_IMAGE}/tags?page_size=100"
        status, body = self.fetch(url)
        if status != 200:
            raise StratvmError(f"Could not read {url}.")
        payload = _json(body, "Docker Hub")
        tags = [
            str(item.get("name") or "")
            for item in payload.get("results") or []
            if PUBLIC_TAG.fullmatch(str(item.get("name") or ""))
        ]
        return list(stamped_versions(tags)[-self.keep :])

    def _pypi_versions(self):
        url = f"https://pypi.org/pypi/{PUBLIC_PACKAGE}/json"
        status, body = self.fetch(url)
        if status != 200:
            raise StratvmError(f"Could not read {url}.")
        payload = _json(body, "PyPI")
        return list(stamped_versions(payload.get("releases") or {})[-self.keep :])

    def _pypi_files(self, version):
        url = f"https://pypi.org/pypi/{PUBLIC_PACKAGE}/{version}/json"
        status, body = self.fetch(url)
        if status != 200:
            raise StratvmError(f"Could not read {url}.")
        payload = _json(body, "PyPI")
        files = []
        for item in payload.get("urls") or []:
            name = str(item.get("filename") or "")
            href = str(item.get("url") or "")
            if name and href:
                files.append((href, name))
        if not files:
            raise StratvmError(f"PyPI has no files for {PUBLIC_PACKAGE} {version}.")
        return files

    def _prune_public_image_tags(self):
        vg = self.lab.registry()
        guest = self.lab.inventory.lab.guest
        namespace = self.lab.inventory.lab.image_namespace
        tags_dir = (
            f"{guest.images}/docker/registry/v2/repositories/{namespace}/stratvm/_manifests/tags"
        )
        listed = vg.ssh(f"ls -1 {shlex.quote(tags_dir)}", check=False)
        if listed.code != 0:
            raise StratvmError(listed.detail("Could not list tags for stratvm."))
        public = [
            line.strip() for line in listed.out.splitlines() if PUBLIC_TAG.fullmatch(line.strip())
        ]
        ordered = stamped_versions(public)
        stale = list(ordered[: -self.keep]) if len(ordered) > self.keep else []
        if not stale:
            return
        targets = " ".join(shlex.quote(f"{tags_dir}/{tag}") for tag in stale)
        removed = vg.ssh(f"sudo rm -rf -- {targets}", check=False)
        if removed.code != 0:
            raise StratvmError(removed.detail("Could not prune stratvm."))
        print(f"Pruned stratvm: removed {len(stale)} old public tags.")

    def _docker(self, args):
        result = self.lab.runner.run(["docker", *args], check=False, stream=True)
        if result.code != 0:
            raise StratvmError(result.detail(f"docker {args[0]} failed."))


def _parent_text(lab, name, version):
    if name == lab.box_name("base"):
        return f"{lab.box} {lab.box_version}"
    if name == lab.box_name("agent"):
        return f"{lab.box_name('base')} {version}"
    return ""


def _provider_url(catalog, version):
    for item in catalog.get("versions") or []:
        if str(item.get("version")) != str(version):
            continue
        for provider in item.get("providers") or []:
            url = str(provider.get("url") or "")
            if url:
                return url
    return ""


def _stale_public_wheels(names, keep):
    found = []
    seen = set()
    by_version = {}
    for name in names:
        match = _DIST_VERSION.match(name)
        if not match:
            continue
        version = match.group(1)
        by_version.setdefault(version, []).append(name)
        if version.endswith(".dev") or version in seen:
            continue
        seen.add(version)
        found.append(version)
    ordered = stamped_versions(found)
    stale_versions = set(ordered[:-keep] if len(ordered) > keep else ())
    return [
        name for version in sorted(stale_versions) for name in sorted(by_version.get(version) or [])
    ]


def _json(body, source):
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise StratvmError(f"{source} did not return JSON.") from exc
    if not isinstance(payload, dict):
        raise StratvmError(f"{source} did not return JSON.")
    return payload


def _fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except OSError:
        return 0, ""
