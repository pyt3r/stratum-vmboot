import hashlib
import json
import tarfile
from pathlib import Path

import pytest
from helpers import (
    INVENTORY,
    STAMP,
    FakeRunner,
    FakeVagrant,
    edit_inventory,
    fail,
    ok,
    write_project,
)
from stratvm.errors import StratvmError
from stratvm.host.boxes import Boxes, box_role, recompress_box, stale_box_versions
from stratvm.run import Result

REGISTRY_URL = INVENTORY.lab.registry_url
BOXES = "/srv/lab-boxes"
PARENT = "13.20260519.1"


def catalog(name, *versions, description=None, url=None):
    providers = [{"url": url}] if url else []
    body = {
        "name": name,
        "versions": [{"version": version, "providers": providers} for version in versions],
    }
    if description is not None:
        body["description"] = description
    return json.dumps(body)


def catalog_path(name):
    return f"{BOXES}/{name}/catalog.json"


class BoxHost(FakeVagrant):
    """Registry VM that stores box catalogs and writes packaged box files."""

    def __init__(self, catalogs=None, *, listing="", states=None):
        super().__init__(states or {"registry": "running"})
        self.catalogs = dict(catalogs or {})
        self.listing = listing
        self.written = ""
        self.downloads = []
        self.public = {}
        self.on("vagrant ssh -c cat ", self._cat)
        self.on("sudo tee", self._tee)
        self.on("ls -1 ", self._ls)
        self.on("vagrant box repackage", self._repackage)
        self.on("vagrant package", self._package)
        self.on("curl", self._curl)

    def _cat(self, args, _input, _cwd):
        path = args[3].removeprefix("cat ").strip().strip("'")
        body = self.catalogs.get(path, "")
        return ok(body) if body else fail("missing")

    def _tee(self, args, input, _cwd):
        path = args[3].split()[2].strip("'")
        self.catalogs[path] = input
        self.written = input
        return ok()

    def _ls(self, _args, _input, _cwd):
        return ok(self.listing)

    def _repackage(self, _args, _input, cwd):
        (Path(cwd) / "package.box").write_bytes(b"mirrored")
        return ok()

    def _package(self, args, _input, _cwd):
        output = Path(args[args.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"boxed")
        return ok()

    def _curl(self, args, _input, _cwd):
        if "-o" in args:
            dest = Path(args[args.index("-o") + 1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"parent")
            self.downloads.append(args[-1])
            return ok()
        return ok(self.public.get(args[-1], "{}"))


def builder_calls(runner, root):
    builder = str(root / "vm" / "builder")
    return [call for call in runner.calls if call["cwd"] == builder]


def ssh_commands(runner, prefix):
    return [text for text in runner.ssh() if text.startswith(prefix)]


def written_catalog(host):
    return json.loads(host.written)


def box_tar(path, payload):
    image = path.parent / "box.img"
    meta = path.parent / "metadata.json"
    image.write_bytes(payload)
    meta.write_text('{"provider":"libvirt"}\n')
    with tarfile.open(path, "w") as archive:
        archive.add(image, arcname="box.img")
        archive.add(meta, arcname="metadata.json")


def test_admin_has_no_role_box():
    assert box_role(INVENTORY, INVENTORY.vm("dev")) == "agent"
    assert box_role(INVENTORY, INVENTORY.vm("admin")) is None
    with pytest.raises(StratvmError, match="is not packaged"):
        box_role(INVENTORY, INVENTORY.vm("registry"))


def test_mirror_base_repackages_and_uploads(make_lab):
    host = BoxHost()
    lab = make_lab(runner=host)

    assert Boxes(lab).mirror_base() == 0

    repackage = next(
        call for call in host.calls if call["args"][:3] == ["vagrant", "box", "repackage"]
    )
    assert repackage["args"][3:] == ["debian/trixie64", "libvirt", PARENT]
    upload = next(call for call in host.calls if call["args"][:2] == ["vagrant", "upload"])
    assert upload["args"][3] == f"{BOXES}/debian/trixie64/{PARENT}/libvirt.box"
    written = written_catalog(host)
    checksum = written["versions"][-1]["providers"][0]["checksum"]
    assert written["versions"][-1]["version"] == PARENT
    assert checksum == hashlib.sha256(b"mirrored").hexdigest()
    assert "description" not in written
    assert ssh_commands(host, "sudo rm") == []


def test_mirror_base_refuses_when_repackage_writes_nothing(make_lab):
    host = BoxHost()
    host.on("vagrant box repackage", ok())
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="did not write package.box"):
        Boxes(lab).mirror_base()


def test_package_base_stamps_the_catalog_and_drops_old_versions(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    host = BoxHost(
        {
            catalog_path("lab/base"): catalog(
                "lab/base", "2026.1126.1", description="Parent: debian/trixie64"
            ),
            catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT),
        }
    )
    lab = make_lab(runner=host)
    version = f"0.1.{STAMP}.dev"

    assert Boxes(lab).package("base", STAMP) == 0

    packaged = [
        call["args"][call["args"].index("--output") + 1]
        for call in host.calls
        if call["args"][:2] == ["vagrant", "package"]
    ]
    assert packaged == [str(lab_root / "build" / "boxes" / f"lab-base-{version}.box")]
    upload = next(call for call in host.calls if call["args"][:2] == ["vagrant", "upload"])
    assert upload["args"][3].endswith(f"/lab/base/{version}/libvirt.box")
    builder = builder_calls(host, lab_root)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    for call in builder:
        assert call["env"]["STRATVM_BUILD_PARENT"] == "debian/trixie64"
        assert call["env"]["STRATVM_BUILD_PARENT_VERSION"] == PARENT
    up = next(call for call in builder if call["args"][:2] == ["vagrant", "up"])
    assert up["env"]["STRATVM_BUILD_LAYER"] == "base"
    assert "STRATVM_BUILD_HUB" not in up["env"]
    assert up["env"]["STRATVM_BUILD_PARENT_URL"].startswith("file:")
    written = written_catalog(host)
    assert [item["version"] for item in written["versions"]] == [version]
    provider = written["versions"][-1]["providers"][0]
    assert provider["name"] == "libvirt"
    assert provider["architecture"] == "amd64"
    assert provider["checksum_type"] == "sha256"
    assert provider["checksum"] == hashlib.sha256(b"boxed").hexdigest()
    assert provider["url"] == f"{REGISTRY_URL}/boxes/lab/base/{version}/libvirt.box"
    assert written["description"] == f"Parent: debian/trixie64 {PARENT}"


def test_package_agent_uses_the_newest_base(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    newest = "0.1.20261126130000"
    host = BoxHost(
        {
            catalog_path("lab/base"): catalog(
                "lab/base",
                "0.1.20261126120000",
                "2026.1126.10",
                newest,
                "0.1.20261126100000",
            ),
            catalog_path("lab/agent"): catalog("lab/agent", "2026.1126.1"),
        }
    )
    lab = make_lab(runner=host)
    version = f"0.1.{STAMP}.dev"

    assert Boxes(lab).package("agent", STAMP) == 0

    builder = builder_calls(host, lab_root)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    for call in builder:
        assert call["env"]["STRATVM_BUILD_PARENT"] == "lab/base"
        assert call["env"]["STRATVM_BUILD_PARENT_VERSION"] == newest
    up = next(call for call in builder if call["args"][:2] == ["vagrant", "up"])
    assert up["env"]["STRATVM_BUILD_LAYER"] == "vm"
    assert "STRATVM_BUILD_HUB" not in up["env"]
    written = written_catalog(host)
    assert written["description"] == f"Parent: lab/base {newest}"
    assert [item["version"] for item in written["versions"]] == [version]


def test_package_downloads_the_parent_when_it_is_not_on_disk(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    host = BoxHost({catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT)})
    lab = make_lab(runner=host)

    assert Boxes(lab).package("base", STAMP) == 0

    parent = lab_root / "build" / "boxes" / f"debian-trixie64-{PARENT}.box"
    assert host.downloads == [f"{REGISTRY_URL}/boxes/debian/trixie64/{PARENT}/libvirt.box"]
    assert parent.read_bytes() == b"parent"


def test_package_downloads_the_parent_from_the_registry_catalog(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    parent_url = f"{REGISTRY_URL}/boxes/debian/trixie64/{PARENT}/custom.box"
    host = BoxHost(
        {catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT, url=parent_url)}
    )
    lab = make_lab(runner=host)

    assert Boxes(lab).package("base", STAMP) == 0

    assert host.downloads == [parent_url]


def test_package_stops_when_the_parent_download_fails(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    host = BoxHost({catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT)})
    host.on("curl -fsSL -o", fail("offline"))
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="offline"):
        Boxes(lab).package("base", STAMP)

    assert host.machines("up") == []


def test_package_uses_a_parent_box_already_on_disk(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    parent = lab_root / "build" / "boxes" / f"debian-trixie64-{PARENT}.box"
    parent.parent.mkdir(parents=True)
    parent.write_bytes(b"local-parent")
    host = BoxHost({catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT)})
    lab = make_lab(runner=host)

    assert Boxes(lab).package("base", STAMP) == 0

    assert host.downloads == []
    assert parent.read_bytes() == b"local-parent"


def test_package_downloads_the_parent_from_the_public_catalog(lab_root, make_lab):
    write_project(lab_root, "lab", "0.1.0")
    edit_inventory(lab_root, 'catalog = ""', 'catalog = "https://example.test/boxes"')
    public_url = "https://example.test/debian.box"
    host = BoxHost({catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT)})
    host.public["https://example.test/boxes/debian/trixie64.json"] = json.dumps(
        {
            "name": "debian/trixie64",
            "versions": [
                {
                    "version": PARENT,
                    "providers": [{"url": public_url}],
                }
            ],
        }
    )
    lab = make_lab(runner=host)

    assert Boxes(lab).package("base", STAMP) == 0

    assert host.downloads == [public_url]


def test_package_refuses_when_the_parent_is_missing(make_lab):
    host = BoxHost()
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="Run stratvm host box package base first"):
        Boxes(lab).package("agent", STAMP)

    assert host.machines("up") == []


def test_package_base_refuses_when_the_debian_box_is_not_mirrored(make_lab):
    host = BoxHost()
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="Run stratvm host box mirror-base first"):
        Boxes(lab).package("base", STAMP)

    assert host.machines("up") == []


def test_package_ignores_an_old_scheme_parent(make_lab):
    host = BoxHost({catalog_path("lab/base"): catalog("lab/base", "2026.1126.10")})
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="Run stratvm host box package base first"):
        Boxes(lab).package("agent", STAMP)

    assert host.machines("up") == []


def test_package_refuses_an_unknown_role(make_lab):
    lab = make_lab(runner=BoxHost())

    with pytest.raises(StratvmError, match="Package base or agent"):
        Boxes(lab).package("desktop", STAMP)


def test_package_refuses_a_stopped_registry(make_lab):
    lab = make_lab(runner=BoxHost(states={"registry": "poweroff"}))

    with pytest.raises(StratvmError, match="not running"):
        Boxes(lab).package("base")


def test_box_build_needs_no_registry(lab_root, make_lab):
    host = BoxHost(states={})
    lab = make_lab(runner=host)
    parent = lab_root / "debian.box"
    parent.write_bytes(b"debian")
    seen = {}

    def capture(_args, _input, cwd):
        url = host.calls[-1]["env"]["STRATVM_BUILD_PARENT_URL"]
        seen["catalog"] = json.loads(Path(url.removeprefix("file://")).read_text())
        seen["profile"] = json.loads((Path(cwd) / "profile.json").read_text())
        return ok()

    host.on("vagrant up", capture)
    output = lab_root / "out" / "base.box"

    assert Boxes(lab).build("base", "0.2.0", output, parent_file=parent) == 0

    assert output.read_bytes() == b"boxed"
    builder = builder_calls(host, lab_root)
    assert [call["args"][1] for call in builder] == ["destroy", "up", "package", "destroy"]
    assert builder == host.calls
    assert builder[1]["env"]["STRATVM_BUILD_LAYER"] == "base"
    version = seen["catalog"]["versions"][0]
    assert seen["catalog"]["name"] == "debian/trixie64"
    assert version["version"] == PARENT
    assert version["providers"][0]["url"] == parent.resolve().as_uri()
    assert version["providers"][0]["checksum"] == hashlib.sha256(b"debian").hexdigest()
    assert "STRATVM_IMAGE" not in seen["profile"]["bootstrap"]


def test_box_build_agent_needs_the_base_file(lab_root, make_lab):
    host = BoxHost(states={})
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="--parent"):
        Boxes(lab).build("agent", "0.2.0", lab_root / "agent.box")

    base = lab_root / "base.box"
    base.write_bytes(b"base")
    assert Boxes(lab).build("agent", "0.2.0", lab_root / "agent.box", parent_file=base) == 0
    env = builder_calls(host, lab_root)[1]["env"]
    assert env["STRATVM_BUILD_PARENT"] == "lab/base"
    assert env["STRATVM_BUILD_PARENT_VERSION"] == "0.2.0"
    assert env["STRATVM_BUILD_LAYER"] == "vm"


def test_box_build_refuses_a_missing_parent_file(lab_root, make_lab):
    lab = make_lab(runner=BoxHost(states={}))

    with pytest.raises(StratvmError, match="Missing"):
        Boxes(lab).build("base", "0.2.0", lab_root / "base.box", parent_file=lab_root / "gone.box")


def test_box_build_refuses_a_box_github_would_reject(lab_root, make_lab, monkeypatch):
    lab = make_lab(runner=BoxHost(states={}))
    monkeypatch.setattr("stratvm.host.boxes.MAX_BOX_BYTES", 5)

    with pytest.raises(StratvmError, match="must be under"):
        Boxes(lab).build("base", "0.2.0", lab_root / "base.box")


def test_box_build_refuses_when_vagrant_writes_no_box(lab_root, make_lab):
    host = BoxHost(states={})
    host.on("vagrant package", ok())
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="vagrant package did not write"):
        Boxes(lab).build("base", "0.2.0", lab_root / "base.box")


def test_recompress_repacks_an_uncompressed_image(tmp_path):
    box = tmp_path / "role.box"
    box_tar(box, b"q" * 40)

    def handler(args, _input, _cwd):
        if args[:3] == ["qemu-img", "check", "--output=json"]:
            return Result(0, json.dumps({"compressed-clusters": 0}), "")
        if args[:2] == ["qemu-img", "convert"]:
            Path(args[-1]).write_bytes(b"small")
            return Result(0, "", "")
        return Result(1, "", "unexpected")

    runner = FakeRunner(handler)

    recompress_box(box, runner)

    with tarfile.open(box) as archive:
        assert archive.extractfile("box.img").read() == b"small"
        assert archive.extractfile("metadata.json").read().startswith(b"{")
    assert runner.calls[1]["args"][:3] == ["qemu-img", "convert", "-c"]


def test_recompress_leaves_a_compressed_image(tmp_path):
    box = tmp_path / "role.box"
    box_tar(box, b"already")
    before = box.read_bytes()

    def handler(args, _input, _cwd):
        if args[:3] == ["qemu-img", "check", "--output=json"]:
            return Result(0, json.dumps({"compressed-clusters": 3}), "")
        return Result(1, "", "unexpected")

    runner = FakeRunner(handler)

    recompress_box(box, runner)

    assert box.read_bytes() == before
    assert all(call["args"][:2] != ["qemu-img", "convert"] for call in runner.calls)


def test_recompress_stops_when_qemu_img_check_fails(tmp_path):
    box = tmp_path / "role.box"
    box_tar(box, b"q" * 40)
    runner = FakeRunner(lambda *_args: Result(1, "", "broken image"))

    with pytest.raises(StratvmError, match="broken image"):
        recompress_box(box, runner)


def test_recompress_skips_a_tar_without_an_image(tmp_path):
    box = tmp_path / "role.box"
    meta = tmp_path / "metadata.json"
    meta.write_text('{"provider":"libvirt"}\n')
    with tarfile.open(box, "w") as archive:
        archive.add(meta, arcname="metadata.json")
    before = box.read_bytes()
    runner = FakeRunner(lambda *_args: Result(1, "", "unexpected"))

    recompress_box(box, runner)

    assert box.read_bytes() == before
    assert runner.calls == []


def test_recompress_skips_a_file_that_is_not_a_tar(tmp_path):
    box = tmp_path / "role.box"
    box.write_bytes(b"boxed")
    runner = FakeRunner(lambda *_args: Result(1, "", "unexpected"))

    recompress_box(box, runner)

    assert box.read_bytes() == b"boxed"
    assert runner.calls == []


def test_published_ignores_old_stratvm_versions(make_lab):
    host = BoxHost(
        {
            catalog_path("lab/base"): catalog("lab/base", "2026.1128.1"),
            catalog_path("debian/trixie64"): catalog("debian/trixie64", PARENT),
        }
    )
    boxes = Boxes(make_lab(runner=host))

    assert boxes.published("lab/base") is False
    assert boxes.published("debian/trixie64") is True


def test_published_is_false_when_the_catalog_is_missing(make_lab):
    boxes = Boxes(make_lab(runner=BoxHost()))

    assert boxes.published("lab/base") is False


def test_published_accepts_catalog_json_wrapped_in_ssh_noise(make_lab):
    body = catalog("debian/trixie64", PARENT)
    host = BoxHost(
        {
            catalog_path("debian/trixie64"): (
                f"vagrant: checkpoint notice\n{body}\nConnection to 127.0.0.1 closed.\n"
            )
        }
    )
    lab = make_lab(runner=host)

    assert Boxes(lab).published("debian/trixie64") is True

    cat = next(
        call
        for call in host.calls
        if call["args"][:3] == ["vagrant", "ssh", "-c"] and call["args"][3].startswith("cat ")
    )
    assert cat["args"][-1] == "--no-tty"


def test_published_rejects_an_invalid_box_name(make_lab):
    lab = make_lab(runner=BoxHost())

    with pytest.raises(StratvmError, match="Invalid box name"):
        Boxes(lab).published("nopath")


def test_published_rejects_catalog_text_that_is_not_json(make_lab):
    host = BoxHost({catalog_path("debian/trixie64"): "not json\n"})
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="is not valid JSON"):
        Boxes(lab).published("debian/trixie64")


def test_push_trims_the_catalog_and_removes_old_versions(lab_root, make_lab, capsys):
    old = [f"0.1.2026110{index}000000" for index in range(1, 5)]
    new = "0.1.20261105000000"
    listing = "\n".join([*old, new, "2026.1129.1", "catalog.json"]) + "\n"
    host = BoxHost(
        {catalog_path("lab/base"): catalog("lab/base", *old)},
        listing=listing,
    )
    box_dir = lab_root / "build" / "boxes"
    box_dir.mkdir(parents=True)
    current = box_dir / f"lab-base-{new}.box"
    current.write_bytes(b"new")
    (box_dir / f"lab-base-{old[0]}.box").write_bytes(b"old")
    (box_dir / f"lab-base-{old[3]}.box").write_bytes(b"kept")
    (box_dir / "lab-agent-0.1.20261101000000.box").write_bytes(b"agent")
    (box_dir / "debian-trixie64-13.20260519.1.box").write_bytes(b"debian")
    (box_dir / "lab-uat-1.box").write_bytes(b"legacy")
    (box_dir / "bento-debian.box").write_bytes(b"bento")
    lab = make_lab(runner=host)

    assert Boxes(lab).push("lab/base", new, current, f"debian/trixie64 {PARENT}") == 0

    written = written_catalog(host)
    assert [item["version"] for item in written["versions"]] == [old[2], old[3], new]
    removed = ssh_commands(host, "sudo rm")
    assert len(removed) == 1
    for version in (old[0], old[1], "2026.1129.1"):
        assert f"/lab/base/{version}" in removed[0]
    for version in (old[2], old[3], new, "catalog.json"):
        assert f"/lab/base/{version}" not in removed[0]
    assert not (box_dir / f"lab-base-{old[0]}.box").exists()
    assert (box_dir / f"lab-base-{old[3]}.box").is_file()
    assert current.is_file()
    assert (box_dir / "lab-agent-0.1.20261101000000.box").is_file()
    assert (box_dir / "debian-trixie64-13.20260519.1.box").is_file()
    assert not (box_dir / "lab-uat-1.box").exists()
    assert not (box_dir / "bento-debian.box").exists()
    printed = capsys.readouterr().out
    assert "Pruned lab/base: removed 3 old versions." in printed
    assert "Removed old box files from build/boxes: bento-debian.box, lab-uat-1.box" in printed


def test_push_keeps_a_pinned_box_version(lab_root, make_lab):
    edit_inventory(
        lab_root,
        'sync = "mount"\nbox = "lab/agent"\n',
        'sync = "mount"\nbox = "lab/agent"\nbox_version = "0.1.20261101000000"\n',
    )
    pinned = "0.1.20261101000000"
    older = [f"0.1.2026110{index}000000" for index in range(1, 5)]
    new = "0.1.20261105000000"
    host = BoxHost({catalog_path("lab/agent"): catalog("lab/agent", *older)})
    box = lab_root / "build" / "boxes" / f"lab-agent-{new}.box"
    box.parent.mkdir(parents=True)
    box.write_bytes(b"agent")
    lab = make_lab(runner=host)

    assert Boxes(lab).push("lab/agent", new, box, "") == 0

    written = [item["version"] for item in written_catalog(host)["versions"]]
    assert pinned in written
    assert "0.1.20261102000000" not in written
    assert new in written


def test_push_refuses_a_missing_box_file(lab_root, make_lab):
    lab = make_lab(runner=BoxHost())

    with pytest.raises(StratvmError, match="Missing"):
        Boxes(lab).push("lab/base", "0.1.20261105000000", lab_root / "missing.box", "")


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("sudo mkdir", "mkdir failed"),
        ("ls -1 ", "list failed"),
        ("sudo chmod", "chmod failed"),
    ],
    ids=["mkdir", "list", "chmod"],
)
def test_push_stops_when_the_registry_command_fails(lab_root, make_lab, command, message):
    host = BoxHost(listing="0.1.20261101000000\n")
    host.on(command, fail(message))
    box = lab_root / "build" / "boxes" / "lab-base-0.1.20261105000000.box"
    box.parent.mkdir(parents=True)
    box.write_bytes(b"new")
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match=message):
        Boxes(lab).push("lab/base", "0.1.20261105000000", box, "")


def test_push_stops_when_old_remote_versions_cannot_be_removed(lab_root, make_lab):
    host = BoxHost(listing="0.1.20261101000000\n")
    host.on("sudo rm", fail("rm failed"))
    box = lab_root / "build" / "boxes" / "lab-base-0.1.20261105000000.box"
    box.parent.mkdir(parents=True)
    box.write_bytes(b"new")
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="rm failed"):
        Boxes(lab).push("lab/base", "0.1.20261105000000", box, "")


def test_push_stops_when_the_catalog_cannot_be_written(lab_root, make_lab):
    host = BoxHost()
    host.on("sudo tee", fail("disk full"))
    box = lab_root / "build" / "boxes" / "lab-base-0.1.20261105000000.box"
    box.parent.mkdir(parents=True)
    box.write_bytes(b"new")
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="disk full"):
        Boxes(lab).push("lab/base", "0.1.20261105000000", box, "")


def test_stale_box_versions_keeps_three_and_every_pin():
    versions = [
        "0.1.20260105000000",
        "0.1.20260104000000",
        "0.1.20260103000000",
        "0.1.20260102000000",
        "0.1.20260101000000",
    ]

    stale = stale_box_versions("lab/base", versions, pinned=["0.1.20260101000000"])

    assert stale == ["0.1.20260102000000"]


def test_stale_box_versions_leaves_a_mirror_alone():
    assert stale_box_versions("debian/trixie64", ["13.20260519.1", "12.0.0"]) == []


def test_stale_box_versions_keeps_public_and_dev_separately():
    versions = [
        "0.1.20260105000000",
        "0.1.20260104000000",
        "0.1.20260103000000",
        "0.1.20260102000000",
        "0.1.20260105000000.dev",
        "0.1.20260104000000.dev",
        "0.1.20260103000000.dev",
        "0.1.20260102000000.dev",
    ]

    stale = stale_box_versions("lab/base", versions)

    assert stale == ["0.1.20260102000000.dev", "0.1.20260102000000"]
