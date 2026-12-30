import json
import tomllib
from pathlib import Path

import pytest
from helpers import (
    INVENTORY,
    OK,
    STAMP,
    FakeVagrant,
    edit_inventory,
    fail,
    ok,
    switch_to_public,
    write_projects,
)
from stratvm.errors import StratvmError
from stratvm.host.pipeline import Pipeline

REGISTRY_URL = INVENTORY.lab.registry_url
LAB_VERSION = f"0.1.{STAMP}.dev"
PUBLISHED_BASE = {
    "/srv/lab-boxes/debian/trixie64/catalog.json": json.dumps(
        {"name": "debian/trixie64", "versions": [{"version": "13.20260519.1"}]}
    ),
    "/srv/lab-boxes/lab/base/catalog.json": json.dumps(
        {"name": "lab/base", "versions": [{"version": "0.1.20260101000000"}]}
    ),
}


class PipelineHost(FakeVagrant):
    """A registry host that can publish wheels, images, and boxes."""

    def __init__(self, states=None, *, boxes="", catalogs=None):
        super().__init__(states, boxes=boxes)
        self.catalogs = dict(catalogs or {})
        self.on("uv build", self._build_python)
        self.on("box repackage", self._repackage)
        self.on("vagrant package", self._package_box)
        self.on("curl ", self._curl)
        self.on("ssh -c cat ", self._read_catalog)
        self.on("tee ", self._write_catalog)
        self.on("ls -1 ", self._list_remote)

    def _build_python(self, args, _input, cwd):
        project = tomllib.loads((Path(cwd) / "pyproject.toml").read_text())["project"]
        version = project["version"]
        dist = project["name"].replace("-", "_")
        out = Path(args[args.index("--out-dir") + 1])
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{dist}-{version}-py3-none-any.whl").write_bytes(b"wheel")
        (out / f"{dist}-{version}.tar.gz").write_bytes(b"sdist")
        return OK

    def _repackage(self, _args, _input, cwd):
        (Path(cwd) / "package.box").write_bytes(b"mirrored")
        return OK

    def _package_box(self, args, _input, _cwd):
        output = Path(args[args.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"boxed")
        return OK

    def _curl(self, args, _input, _cwd):
        if "-o" in args:
            dest = Path(args[args.index("-o") + 1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"parent")
            return OK
        return ok("{}")

    def _read_catalog(self, args, _input, _cwd):
        raw = args[3].removeprefix("cat ").strip().strip("'")
        body = self.catalogs.get(raw, "")
        return ok(body) if body else fail("missing")

    def _write_catalog(self, args, input, _cwd):
        if "/srv/lab-boxes/" in args[3]:
            path = args[3].split("tee ", 1)[1].split()[0].strip("'")
            self.catalogs[path] = input
        return OK

    def _list_remote(self, args, _input, _cwd):
        if "/srv/lab-packages/" in args[3]:
            dist = f"pkg-{LAB_VERSION}"
            return ok(f"{dist}-py3-none-any.whl\n{dist}.tar.gz\n")
        return OK


def pipeline_lab(make_lab, lab_root, states, *, boxes="", catalogs=None):
    write_projects(lab_root)
    runner = PipelineHost(states, boxes=boxes, catalogs=catalogs)
    return make_lab(runner=runner), runner


def install_agent_box(tmp_path, monkeypatch, metadata):
    box_dir = tmp_path / "vagrant-home" / "boxes" / "lab-VAGRANTSLASH-agent"
    box_dir.mkdir(parents=True)
    (box_dir / "metadata_url").write_text(metadata)
    monkeypatch.setenv("VAGRANT_HOME", str(tmp_path / "vagrant-home"))
    return box_dir


def is_up(call, name):
    return call["args"][:2] == ["vagrant", "up"] and Path(call["cwd"]).name == name


def is_build(call, name):
    return call["args"][:2] == ["uv", "build"] and Path(call["cwd"]).name == name


def image_context(call, suffix):
    return call["args"][:2] == ["docker", "build"] and str(call["args"][-1]).endswith(suffix)


def build_layer(call, name):
    env = call["env"] or {}
    return is_up(call, "builder") and env.get("STRATVM_BUILD_LAYER") == name


def test_release_starts_foundations_then_publishes_then_packages_then_creates(
    lab_root, make_lab, tmp_path, monkeypatch
):
    install_agent_box(tmp_path, monkeypatch, f"{REGISTRY_URL}/lab/agent/catalog.json")
    lab, runner = pipeline_lab(
        make_lab,
        lab_root,
        {"admin": "poweroff", "registry": "poweroff"},
        boxes="lab/agent (libvirt, 2026.1128.1)\n",
    )

    assert Pipeline(lab, stamp=STAMP).release("uat") == 0

    calls = runner.calls
    admin = runner.index("vagrant up")
    registry = next(i for i, call in enumerate(calls) if is_up(call, "registry"))
    package = next(i for i, call in enumerate(calls) if is_build(call, "app-package"))
    cli = next(i for i, call in enumerate(calls) if is_build(call, "tool"))
    tool_image = next(i for i, call in enumerate(calls) if image_context(call, "tool-package"))
    hello = next(i for i, call in enumerate(calls) if image_context(call, "web/app"))
    mirror = runner.index("box repackage")
    base = next(i for i, call in enumerate(calls) if build_layer(call, "base"))
    packaged = next(i for i, call in enumerate(calls) if build_layer(call, "vm"))
    update = runner.index("box update")
    create = next(i for i, call in enumerate(calls) if is_up(call, "uat"))
    assert Path(calls[admin]["cwd"]).name == "admin"
    assert admin < registry < package < cli < tool_image < hello
    assert hello < mirror < base < packaged < update < create


def test_release_updates_the_installed_agent_box(lab_root, make_lab, tmp_path, monkeypatch):
    box_dir = install_agent_box(tmp_path, monkeypatch, f"{REGISTRY_URL}/lab/agent/catalog.json")
    lab, runner = pipeline_lab(
        make_lab,
        lab_root,
        {"admin": "poweroff", "registry": "poweroff"},
        boxes="lab/agent (libvirt, 2026.1128.1)\n",
    )

    assert Pipeline(lab, stamp=STAMP).release("uat") == 0

    update = runner.find("box update")[0]
    assert update["args"] == [
        "vagrant",
        "box",
        "update",
        "--box",
        "lab/agent",
        "--provider",
        "libvirt",
    ]
    assert Path(update["cwd"]) == lab_root / "vm" / "machines" / "uat"
    assert (box_dir / "metadata_url").read_text() == f"{REGISTRY_URL}/boxes/lab/agent/catalog.json"
    outputs = [
        call["args"][call["args"].index("--output") + 1] for call in runner.find("vagrant package")
    ]
    assert str(lab_root / "build" / "boxes" / f"lab-base-{LAB_VERSION}.box") in outputs
    assert str(lab_root / "build" / "boxes" / f"lab-agent-{LAB_VERSION}.box") in outputs


def test_release_builds_images_from_the_just_published_wheels(
    lab_root, make_lab, tmp_path, monkeypatch
):
    install_agent_box(tmp_path, monkeypatch, f"{REGISTRY_URL}/lab/agent/catalog.json")
    lab, runner = pipeline_lab(
        make_lab,
        lab_root,
        {"admin": "poweroff", "registry": "poweroff"},
        boxes="lab/agent (libvirt, 2026.1128.1)\n",
    )

    assert Pipeline(lab, stamp=STAMP).release("uat") == 0

    tool = next(call for call in runner.calls if image_context(call, "tool-package"))
    hello = next(call for call in runner.calls if image_context(call, "web/app"))
    assert tool["args"][-1] == str(lab_root / "tool-package")
    assert f"PACKAGE_VERSION={LAB_VERSION}" in tool["args"]
    assert tool["args"][tool["args"].index("-f") + 1].endswith("Dockerfile.custom")
    assert f"PACKAGE_VERSION={LAB_VERSION}" in hello["args"]
    assert f"PACKAGE_INDEX_URL={INVENTORY.lab.pypi_url}" in hello["args"]


def test_release_skips_base_boxes_that_are_already_published(lab_root, make_lab):
    lab, runner = pipeline_lab(
        make_lab,
        lab_root,
        {"admin": "running", "registry": "running"},
        catalogs=PUBLISHED_BASE,
    )

    assert Pipeline(lab, stamp=STAMP).release("uat") == 0

    assert runner.find("box repackage") == []
    assert not any(build_layer(call, "base") for call in runner.calls)
    package = next(i for i, call in enumerate(runner.calls) if is_build(call, "app-package"))
    hello = next(i for i, call in enumerate(runner.calls) if image_context(call, "web/app"))
    packaged = next(i for i, call in enumerate(runner.calls) if build_layer(call, "vm"))
    create = next(i for i, call in enumerate(runner.calls) if is_up(call, "uat"))
    assert package < hello < packaged < create
    assert runner.find("box update") == []


def test_refresh_starts_foundations_then_publishes_then_redeploys(lab_root, make_lab):
    lab, runner = pipeline_lab(
        make_lab,
        lab_root,
        {"admin": "poweroff", "registry": "poweroff", "uat": "running"},
    )

    assert Pipeline(lab, stamp=STAMP).refresh("uat") == 0

    admin = next(i for i, call in enumerate(runner.calls) if is_up(call, "admin"))
    registry = next(i for i, call in enumerate(runner.calls) if is_up(call, "registry"))
    wheel = next(i for i, call in enumerate(runner.calls) if is_build(call, "app-package"))
    hello = next(i for i, call in enumerate(runner.calls) if image_context(call, "web/app"))
    redeploy = runner.index("--redeploy")
    assert admin < registry < wheel < hello < redeploy
    assert not any(is_build(call, "tool") for call in runner.calls)
    assert not any(is_up(call, "builder") for call in runner.calls)
    assert runner.ssh("admin")[-1] == "sudo stratvm guest sync-stacks --server lab-uat --redeploy"


def test_release_skips_publish_in_public_mode(lab_root, make_lab, tmp_path, monkeypatch):
    write_projects(lab_root)
    switch_to_public(lab_root)
    install_agent_box(tmp_path, monkeypatch, f"{REGISTRY_URL}/lab/agent/catalog.json")
    runner = PipelineHost(
        {"admin": "running", "registry": "running", "uat": "running"},
        catalogs=PUBLISHED_BASE,
    )
    lab = make_lab(runner=runner)

    assert Pipeline(lab, stamp=STAMP).release("uat") == 0

    assert runner.find("uv build") == []
    assert runner.find("docker build") == []
    packaged = next(i for i, call in enumerate(runner.calls) if build_layer(call, "vm"))
    create = next(i for i, call in enumerate(runner.calls) if is_up(call, "uat"))
    assert packaged < create


def test_refresh_skips_publish_in_public_mode(lab_root, make_lab):
    write_projects(lab_root)
    switch_to_public(lab_root)
    runner = PipelineHost({"admin": "running", "registry": "running", "uat": "running"})
    lab = make_lab(runner=runner)

    assert Pipeline(lab, stamp=STAMP).refresh("uat") == 0

    assert runner.find("uv build") == []
    assert runner.find("docker build") == []
    assert any("--redeploy" in command for command in runner.ssh())


def test_release_uses_the_public_box_when_the_catalog_is_up(
    lab_root, make_lab, tmp_path, monkeypatch
):
    write_projects(lab_root)
    switch_to_public(lab_root)
    edit_inventory(lab_root, 'catalog = ""', 'catalog = "https://example.test/boxes"')
    box_dir = install_agent_box(tmp_path, monkeypatch, "https://example.invalid/old.json")
    runner = PipelineHost(
        {"admin": "running", "registry": "running"},
        boxes="lab/agent (libvirt, 0.1.20260101000000)\n",
    )
    lab = make_lab(runner=runner)

    assert Pipeline(lab, stamp=STAMP).release("uat") == 0

    assert not any(build_layer(call, "vm") for call in runner.calls)
    assert runner.find("box repackage") == []
    assert (box_dir / "metadata_url").read_text() == "https://example.test/boxes/lab/agent.json"


def test_refresh_refuses_a_missing_vm(make_lab):
    runner = PipelineHost({"admin": "running", "registry": "running"})
    lab = make_lab(runner=runner)

    with pytest.raises(StratvmError, match="does not exist"):
        Pipeline(lab, stamp=STAMP).refresh("uat")

    assert runner.find("uv build") == []


def test_refresh_refuses_a_vm_without_release(make_lab):
    lab = make_lab({"admin": "running", "registry": "running", "dev": "running"})

    with pytest.raises(StratvmError, match="does not have release"):
        Pipeline(lab, stamp=STAMP).refresh("dev")
