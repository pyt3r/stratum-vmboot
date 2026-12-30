import json
from pathlib import Path

import pytest
from helpers import FakeVagrant, edit_inventory, fail, ok
from stratvm.errors import StratvmError
from stratvm.host.backup import Backup, _stale_public_wheels

CATALOG = "https://example.test/boxes"
PARENT = "13.20260519.1"
PUBLIC = [
    "0.1.20260101000000",
    "0.1.20260102000000",
    "0.1.20260103000000",
    "0.1.20260104000000",
]
NEWEST = PUBLIC[-3:]
OLD_WHEEL = "stratvm-0.1.20260101000000-py3-none-any.whl"
OLD_SDIST = "stratvm-0.1.20260101000000.tar.gz"
DEV_WHEEL = "stratvm-0.1.20260105000000.dev-py3-none-any.whl"


def box_catalog(name, versions, *, url="https://example.test/{name}/{version}.box"):
    return {
        "name": name,
        "versions": [
            {
                "version": version,
                "providers": [{"url": url.format(name=name, version=version)}],
            }
            for version in versions
        ],
    }


def pypi_index(versions):
    return {"releases": {version: [] for version in versions}}


def pypi_files(version):
    wheel = f"stratvm-{version}-py3-none-any.whl"
    sdist = f"stratvm-{version}.tar.gz"
    return {
        "urls": [
            {"filename": wheel, "url": f"https://example.test/pypi/{wheel}"},
            {"filename": sdist, "url": f"https://example.test/pypi/{sdist}"},
        ]
    }


class PublicIndex:
    def __init__(self, pages):
        self.pages = dict(pages)

    def __call__(self, url):
        if url not in self.pages:
            return 404, ""
        body = self.pages[url]
        if isinstance(body, tuple):
            return body
        if isinstance(body, str):
            return 200, body
        return 200, json.dumps(body)


class RegistryHost(FakeVagrant):
    def __init__(self, *, wheels=(), states=None):
        super().__init__(states or {"registry": "running"})
        self.catalogs = {}
        self.wheels = set(wheels)
        self.removed = []
        self.downloads = []
        self.on("vagrant ssh -c cat ", self._cat)
        self.on("sudo tee", self._tee)
        self.on("ls -1 ", self._ls)
        self.on("rm -f --", self._rm)
        self.on("curl", self._curl)

    def _cat(self, args, _input, _cwd):
        path = args[3].removeprefix("cat ").strip().strip("'")
        body = self.catalogs.get(path, "")
        return ok(body) if body else fail("missing")

    def _tee(self, args, input, _cwd):
        path = args[3].split()[2].strip("'")
        self.catalogs[path] = input
        return ok()

    def _ls(self, args, _input, _cwd):
        remote = args[3]
        if "lab-packages" in remote:
            return ok("\n".join(sorted(self.wheels)) + ("\n" if self.wheels else ""))
        return ok("")

    def _rm(self, args, _input, _cwd):
        for token in args[3].split()[3:]:
            name = Path(token.strip("'")).name
            self.removed.append(name)
            self.wheels.discard(name)
        return ok()

    def _curl(self, args, _input, _cwd):
        dest = Path(args[args.index("-o") + 1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"copied")
        self.downloads.append(args[-1])
        if "lab-packages" in str(dest) or dest.suffix in {".whl", ".gz"}:
            self.wheels.add(dest.name)
        return ok()


def enable_public_catalog(lab_root):
    edit_inventory(lab_root, 'catalog = ""', f'catalog = "{CATALOG}"')


def public_pages(*, debian=None, base=None, agent=None, pypi=None, files=None):
    versions = PUBLIC
    pages = {
        f"{CATALOG}/debian/trixie64.json": debian
        if debian is not None
        else box_catalog("debian/trixie64", [PARENT, "12.0.0"]),
        f"{CATALOG}/lab/base.json": base if base is not None else box_catalog("lab/base", versions),
        f"{CATALOG}/lab/agent.json": agent
        if agent is not None
        else box_catalog("lab/agent", versions),
        "https://pypi.org/pypi/stratvm/json": pypi if pypi is not None else pypi_index(versions),
    }
    for version in files if files is not None else versions:
        pages[f"https://pypi.org/pypi/stratvm/{version}/json"] = pypi_files(version)
    return pages


def uploaded(host):
    return [call["args"][3] for call in host.calls if call["args"][:2] == ["vagrant", "upload"]]


def test_backup_prune_keeps_dev_wheels_and_the_newest_public_releases():
    names = [
        "stratvm-0.0.20260101000000-py3-none-any.whl",
        "stratvm-0.0.20260102000000-py3-none-any.whl",
        "stratvm-0.0.20260103000000-py3-none-any.whl",
        "stratvm-0.0.20260104000000-py3-none-any.whl",
        "stratvm-0.1.20260105000000.dev-py3-none-any.whl",
        "README.txt",
    ]

    stale = _stale_public_wheels(names, 3)

    assert stale == ["stratvm-0.0.20260101000000-py3-none-any.whl"]


def test_backup_copies_the_newest_public_boxes_and_wheels(lab_root, make_lab, capsys):
    enable_public_catalog(lab_root)
    host = RegistryHost(wheels=[OLD_WHEEL, OLD_SDIST, DEV_WHEEL])
    lab = make_lab(runner=host)
    fetch = PublicIndex(public_pages())

    assert Backup(lab, fetch=fetch).run() == 0

    destinations = uploaded(host)
    assert f"/srv/lab-boxes/debian/trixie64/{PARENT}/libvirt.box" in destinations
    for version in NEWEST:
        assert f"/srv/lab-boxes/lab/base/{version}/libvirt.box" in destinations
        assert f"/srv/lab-boxes/lab/agent/{version}/libvirt.box" in destinations
        assert f"/srv/lab-packages/stratvm/stratvm-{version}-py3-none-any.whl" in destinations
        assert f"/srv/lab-packages/stratvm/stratvm-{version}.tar.gz" in destinations
    assert f"/srv/lab-boxes/lab/base/{PUBLIC[0]}/libvirt.box" not in destinations
    assert f"/srv/lab-packages/stratvm/{OLD_WHEEL}" not in destinations
    written = json.loads(host.catalogs["/srv/lab-boxes/lab/base/catalog.json"])
    assert [item["version"] for item in written["versions"]] == NEWEST
    assert written["description"] == f"Parent: debian/trixie64 {PARENT}"
    agent = json.loads(host.catalogs["/srv/lab-boxes/lab/agent/catalog.json"])
    assert agent["description"] == f"Parent: lab/base {NEWEST[-1]}"
    assert set(host.removed) == {OLD_WHEEL, OLD_SDIST}
    assert DEV_WHEEL in host.wheels
    assert OLD_WHEEL not in host.wheels
    printed = capsys.readouterr().out
    assert "Pruned stratvm: removed 2 old public files." in printed
    assert "Backed up the public stratvm releases." in printed


def test_backup_copies_the_pinned_debian_version(lab_root, make_lab):
    enable_public_catalog(lab_root)
    host = RegistryHost()
    lab = make_lab(runner=host)
    fetch = PublicIndex(public_pages(debian=box_catalog("debian/trixie64", ["14.0.0", PARENT])))

    assert Backup(lab, fetch=fetch).run() == 0

    assert f"/srv/lab-boxes/debian/trixie64/{PARENT}/libvirt.box" in uploaded(host)
    assert "/srv/lab-boxes/debian/trixie64/14.0.0/libvirt.box" not in uploaded(host)


def test_backup_refuses_an_empty_public_catalog_setting(make_lab):
    lab = make_lab(runner=RegistryHost())

    with pytest.raises(StratvmError, match="boxes.catalog is empty"):
        Backup(lab, fetch=PublicIndex({})).run()


@pytest.mark.parametrize(
    ("page", "match"),
    [
        ((500, ""), "Could not read"),
        ("not json", "not valid JSON"),
        ("[]", "not valid JSON"),
        ({"name": "debian/trixie64", "versions": []}, "no versions to copy"),
        (
            {
                "name": "debian/trixie64",
                "versions": [{"version": PARENT, "providers": []}],
            },
            "no box URL",
        ),
    ],
    ids=["http-error", "invalid-json", "not-an-object", "no-versions", "no-url"],
)
def test_backup_stops_on_a_bad_catalog(lab_root, make_lab, page, match):
    enable_public_catalog(lab_root)
    host = RegistryHost()
    lab = make_lab(runner=host)
    pages = public_pages()
    pages[f"{CATALOG}/debian/trixie64.json"] = page

    with pytest.raises(StratvmError, match=match):
        Backup(lab, fetch=PublicIndex(pages)).run()

    assert uploaded(host) == []
    assert host.downloads == []


def test_backup_refuses_a_stopped_registry(lab_root, make_lab):
    enable_public_catalog(lab_root)
    lab = make_lab(runner=RegistryHost(states={"registry": "poweroff"}))

    with pytest.raises(StratvmError, match="not running"):
        Backup(lab, fetch=PublicIndex(public_pages())).run()


def test_backup_stops_when_pypi_has_no_stamped_releases(lab_root, make_lab):
    enable_public_catalog(lab_root)
    host = RegistryHost()
    lab = make_lab(runner=host)
    fetch = PublicIndex(public_pages(pypi={"releases": {"1.0.0": []}}, files=[]))

    with pytest.raises(StratvmError, match="PyPI has no stamped"):
        Backup(lab, fetch=fetch).run()


def test_backup_stops_when_pypi_has_no_files_for_a_release(lab_root, make_lab):
    enable_public_catalog(lab_root)
    host = RegistryHost()
    lab = make_lab(runner=host)
    pages = public_pages()
    pages[f"https://pypi.org/pypi/stratvm/{NEWEST[-1]}/json"] = {"urls": []}

    with pytest.raises(StratvmError, match="PyPI has no files"):
        Backup(lab, fetch=PublicIndex(pages)).run()


@pytest.mark.parametrize(
    ("url", "page", "match"),
    [
        ("https://pypi.org/pypi/stratvm/json", (500, ""), "Could not read"),
        ("https://pypi.org/pypi/stratvm/json", "not json", "did not return JSON"),
        ("https://pypi.org/pypi/stratvm/json", "[]", "did not return JSON"),
        (f"https://pypi.org/pypi/stratvm/{NEWEST[-1]}/json", (503, ""), "Could not read"),
    ],
    ids=["index-http", "index-invalid-json", "index-not-an-object", "files-http"],
)
def test_backup_stops_on_a_bad_pypi_response(lab_root, make_lab, url, page, match):
    enable_public_catalog(lab_root)
    lab = make_lab(runner=RegistryHost())
    pages = public_pages()
    pages[url] = page

    with pytest.raises(StratvmError, match=match):
        Backup(lab, fetch=PublicIndex(pages)).run()


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("lab-packages/stratvm &&", "mkdir failed"),
        ("ls -1 /srv/lab-packages/stratvm", "list failed"),
        ("sudo chmod -R a+rX /srv/lab-packages/stratvm", "chmod failed"),
    ],
    ids=["mkdir", "list", "chmod"],
)
def test_backup_stops_when_the_wheel_directory_command_fails(lab_root, make_lab, command, message):
    enable_public_catalog(lab_root)
    host = RegistryHost()
    host.on(command, fail(message))
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match=message):
        Backup(lab, fetch=PublicIndex(public_pages())).run()


def test_backup_stops_when_old_public_wheels_cannot_be_removed(lab_root, make_lab):
    enable_public_catalog(lab_root)
    host = RegistryHost(wheels=[OLD_WHEEL, DEV_WHEEL])
    host.on("rm -f --", fail("rm failed"))
    lab = make_lab(runner=host)

    with pytest.raises(StratvmError, match="rm failed"):
        Backup(lab, fetch=PublicIndex(public_pages())).run()

    assert DEV_WHEEL in host.wheels
    assert OLD_WHEEL in host.wheels
