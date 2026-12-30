import tomllib
from pathlib import Path

import pytest
from helpers import INVENTORY, OK, STAMP, FakeVagrant, dist_names, fail, write_projects
from stratvm.errors import StratvmError
from stratvm.host.publish import (
    Publisher,
    lab_version,
    newest_dist_version,
    release_version,
    stale_files,
    stale_tags,
)

REGISTRY_HOST = INVENTORY.lab.registry_host
WHEEL = "0.1.20260101000000"
OLDER = "0.1.20251201000000"
LAB_VERSION = f"0.1.{STAMP}.dev"


def listing(*names):
    return "\n".join(names) + "\n"


def wheels(dist, *versions):
    return listing(*(name for version in versions for name in dist_names(dist, version)))


def stamped(index):
    return f"0.1.{index:014d}"


def write_build(args, _input, cwd):
    project = tomllib.loads((Path(cwd) / "pyproject.toml").read_text())["project"]
    version = project["version"]
    dist = project["name"].replace("-", "_")
    out = Path(args[args.index("--out-dir") + 1])
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{dist}-{version}-py3-none-any.whl").write_bytes(b"wheel")
    (out / f"{dist}-{version}.tar.gz").write_bytes(b"sdist")
    return OK


def registry(*, packages="", tags=""):
    runner = FakeVagrant({"registry": "running"})
    runner.on("uv build", write_build)
    runner.on("/srv/lab-packages/", packages)
    if tags:
        runner.on("_manifests/tags", tags)
    return runner


def uploads(runner):
    return [call["args"][3] for call in runner.find("vagrant upload")]


def ssh_starting(runner, prefix):
    return [command for command in runner.ssh() if command.startswith(prefix)]


@pytest.mark.parametrize(
    ("base", "expected"),
    [("0.1.0", f"0.1.{STAMP}"), ("0.1.6", f"0.1.{STAMP}")],
    ids=["patch-zero", "later-patch"],
)
def test_release_version_keeps_major_minor_and_the_stamp(base, expected):
    assert release_version(base, STAMP) == expected


def test_lab_version_adds_the_dev_suffix():
    assert lab_version("0.1.0", STAMP) == LAB_VERSION


@pytest.mark.parametrize("stamp", ["20261128", "20261128130512dev"], ids=["short", "suffixed"])
def test_release_version_rejects_a_bad_stamp(stamp):
    with pytest.raises(StratvmError, match="stamp"):
        release_version("0.1.0", stamp)


@pytest.mark.parametrize("base", ["1", "0.beta.1"], ids=["major-only", "non-numeric"])
def test_release_version_rejects_a_base_without_major_minor(base):
    with pytest.raises(StratvmError, match="base"):
        release_version(base, STAMP)


def test_newest_dist_version_picks_the_highest_stamp():
    names = [
        "app_package-0.1.20260101000000-py3-none-any.whl",
        "app_package-0.1.20260101000000.tar.gz",
        "app_package-0.2.20251201000000-py3-none-any.whl",
        "README.txt",
    ]

    assert newest_dist_version(names) == "0.2.20251201000000"
    assert newest_dist_version(["README.txt"]) == ""


@pytest.mark.parametrize(
    ("keep", "dropped"),
    [
        (10, ["0.1.2", "0.1.1"]),
        (12, []),
        (1, [f"0.1.{index}" for index in range(11, 0, -1)]),
    ],
    ids=["newest-ten", "keep-all", "keep-one"],
)
def test_stale_files_drops_versions_past_keep(keep, dropped):
    names = ["README.txt", "not-a-dist.whl"]
    for index in range(1, 13):
        names.extend(dist_names("pkg", f"0.1.{index}"))

    stale = stale_files(names, keep=keep)

    assert stale == [name for version in dropped for name in dist_names("pkg", version)]


def test_stale_files_sorts_a_higher_minor_first():
    names = [*dist_names("pkg", "0.1.99"), *dist_names("pkg", "0.2.1")]

    assert stale_files(names, keep=1) == list(dist_names("pkg", "0.1.99"))


def test_stale_files_keeps_public_and_dev_channels_separately():
    names = []
    for index in range(1, 12):
        names.extend(dist_names("pkg", f"0.1.{index}"))
        names.extend(dist_names("pkg", f"0.1.{index}.dev"))

    assert stale_files(names) == [
        *dist_names("pkg", "0.1.1.dev"),
        *dist_names("pkg", "0.1.1"),
    ]


@pytest.mark.parametrize(
    ("keep", "dropped"),
    [
        (10, [stamped(2), stamped(1)]),
        (12, []),
        (1, [stamped(index) for index in range(11, 0, -1)]),
    ],
    ids=["newest-ten", "keep-all", "keep-one"],
)
def test_stale_tags_drops_stamped_tags_past_keep(keep, dropped):
    tags = ["latest", "dev", *[stamped(index) for index in range(1, 13)]]

    stale = stale_tags(tags, keep=keep)

    assert stale == dropped
    assert "latest" not in stale
    assert "dev" not in stale


def test_stale_tags_sorts_a_higher_minor_first():
    tags = [stamped(99), "0.2.00000000000001"]

    assert stale_tags(tags, keep=1) == [stamped(99)]


def test_stale_tags_keeps_public_and_dev_channels_separately():
    tags = [stamped(index) for index in range(1, 12)]
    tags.extend(f"{stamped(index)}.dev" for index in range(1, 12))

    assert stale_tags(tags) == [stamped(1), f"{stamped(1)}.dev"]


def test_publish_python_stamps_a_staged_copy(lab_root, make_lab, capsys):
    write_projects(lab_root)
    versions = [f"0.1.{int(STAMP) - index}" for index in range(11)]
    runner = registry(packages=wheels("tool", *versions))
    lab = make_lab(runner=runner)

    assert Publisher(lab).python("tool", STAMP) == 0

    build = runner.find("uv build")[0]
    assert "--package" not in build["args"]
    assert build["cwd"] == lab_root / "build" / "stage" / "tool"
    staged = (lab_root / "build" / "stage" / "tool" / "pyproject.toml").read_text()
    assert f'version = "{LAB_VERSION}"' in staged
    source = (lab_root / "tool-package" / "pyproject.toml").read_text()
    assert 'version = "0.1.3"' in source
    assert ".dev" not in source
    dist = "tool_package"
    assert uploads(runner) == [
        f"/srv/lab-packages/tool/{dist}-{LAB_VERSION}-py3-none-any.whl",
        f"/srv/lab-packages/tool/{dist}-{LAB_VERSION}.tar.gz",
    ]
    oldest = f"0.1.{int(STAMP) - 10}"
    wheel, sdist = dist_names("tool", oldest)
    remote = "/srv/lab-packages/tool"
    assert ssh_starting(runner, "rm ") == [f"rm -f -- {remote}/{wheel} {remote}/{sdist}"]
    printed = capsys.readouterr().out
    assert "Pruned tool: removed 1 old versions." in printed
    assert f"Published tool {LAB_VERSION}." in printed


def test_publish_python_keeps_ten_or_fewer(lab_root, make_lab, capsys):
    write_projects(lab_root)
    versions = [f"0.1.{int(STAMP) - index}" for index in range(10)]
    runner = registry(packages=wheels("tool", *versions))
    lab = make_lab(runner=runner)

    assert Publisher(lab).python("tool", STAMP) == 0

    assert ssh_starting(runner, "rm ") == []
    printed = capsys.readouterr().out
    assert "Pruned" not in printed
    assert f"Published tool {LAB_VERSION}." in printed


def test_publish_python_rejects_an_unknown_package(make_lab):
    with pytest.raises(StratvmError, match="Unknown python"):
        Publisher(make_lab()).python("nope", STAMP)


def test_publish_python_asks_for_the_apps_clone(make_lab):
    with pytest.raises(StratvmError, match="Clone apps next to"):
        Publisher(make_lab()).python("app-package", STAMP)


def test_publish_image_asks_for_orbstack(make_lab):
    runner = FakeVagrant().on("docker info", fail("cannot connect"))

    with pytest.raises(StratvmError, match="Start OrbStack"):
        Publisher(make_lab(runner=runner)).image()


def test_publish_tool_image_installs_the_newest_published_wheel(lab_root, make_lab, capsys):
    write_projects(lab_root)
    runner = registry(packages=wheels("tool", WHEEL, OLDER))
    lab = make_lab(runner=runner)

    assert Publisher(lab).image("tool", STAMP) == 0

    build = runner.find("docker build")[0]
    tag = f"{REGISTRY_HOST}/lab/tool:{LAB_VERSION}"
    latest = f"{REGISTRY_HOST}/lab/tool:latest"
    assert build["args"][build["args"].index("--platform") + 1] == "linux/amd64"
    assert build["args"][build["args"].index("-t") + 1] == tag
    assert latest in build["args"]
    assert build["args"][-1] == str(lab_root / "tool-package")
    assert build["args"][build["args"].index("-f") + 1].endswith("Dockerfile.custom")
    assert f"PACKAGE_VERSION={WHEEL}" in build["args"]
    assert f"IMAGE_VERSION={LAB_VERSION}" in build["args"]
    assert f"PACKAGE_VERSION={LAB_VERSION}" not in build["args"]
    assert f"PACKAGE_INDEX_URL={lab.inventory.lab.pypi_url}" in build["args"]
    assert not (lab_root / "build" / "stage" / "tool").exists()
    assert [call["args"][2] for call in runner.find("docker push")] == [tag, latest]
    printed = capsys.readouterr().out
    assert f"Using tool {WHEEL}." in printed
    assert f"Published {tag}." in printed
    assert f"Published {latest}." in printed


def test_publish_app_image_installs_the_newest_published_wheel(lab_root, make_lab, capsys):
    write_projects(lab_root)
    packages = listing(
        f"app_package-{WHEEL}-py3-none-any.whl",
        f"app_package-{WHEEL}.tar.gz",
        f"app_package-{OLDER}-py3-none-any.whl",
        "README.txt",
    )
    runner = registry(packages=packages)
    lab = make_lab(runner=runner)

    assert Publisher(lab).image("app", STAMP) == 0

    build = runner.find("docker build")[0]
    hello = lab_root.parent / "apps" / "web" / "app"
    assert build["args"][-1] == str(hello.resolve())
    assert f"PACKAGE_VERSION={WHEEL}" in build["args"]
    assert f"IMAGE_VERSION={LAB_VERSION}" in build["args"]
    assert f"PACKAGE_VERSION={LAB_VERSION}" not in build["args"]
    assert f"PACKAGE_INDEX_URL={lab.inventory.lab.pypi_url}" in build["args"]
    assert f"Using app-package {WHEEL}." in capsys.readouterr().out
    assert [call["args"][2] for call in runner.find("docker push")] == [
        f"{REGISTRY_HOST}/lab/app:{LAB_VERSION}",
        f"{REGISTRY_HOST}/lab/app:latest",
    ]


def test_publish_app_image_refuses_when_the_wheel_is_missing(lab_root, make_lab):
    write_projects(lab_root)
    runner = registry()
    runner.on("/srv/lab-packages/", fail("missing"))
    lab = make_lab(runner=runner)

    with pytest.raises(StratvmError, match="publish python app-package"):
        Publisher(lab).image("app", STAMP)

    assert runner.find("docker build") == []


def test_publish_app_image_asks_for_the_apps_clone(make_lab):
    with pytest.raises(StratvmError, match="Clone apps next to"):
        Publisher(make_lab()).image("app", STAMP)


def test_publish_image_prunes_old_tags_then_restarts(lab_root, make_lab, capsys):
    write_projects(lab_root)
    tags = listing("latest", "dev", *[stamped(index) for index in range(1, 13)])
    runner = registry(packages=wheels("tool", WHEEL), tags=tags)
    lab = make_lab(runner=runner)

    assert Publisher(lab).image("tool", STAMP) == 0

    assert runner.index("docker push") < runner.index("_manifests/tags")
    assert runner.index("_manifests/tags") < runner.index("sudo rm")
    assert runner.index("sudo rm") < runner.index("garbage-collect")
    assert runner.index("garbage-collect") < runner.index("sudo docker restart")
    assert runner.index("sudo docker restart") < runner.index("wget")
    command = ssh_starting(runner, "sudo rm")[0]
    assert "/tool/_manifests/tags/0.1.00000000000001" in command
    assert "/tool/_manifests/tags/0.1.00000000000002" in command
    assert "/tags/latest" not in command
    assert "/tags/dev" not in command
    collected = runner.find("garbage-collect")[0]["args"][3]
    assert "lab-images-1" in collected
    assert "--delete-untagged" in collected
    assert runner.find("sudo docker restart")[0]["args"][3] == "sudo docker restart lab-images-1"
    assert "http://127.0.0.1:5000/v2/" in runner.find("wget")[0]["args"][3]
    assert "Pruned tool: removed 2 old tags." in capsys.readouterr().out


def test_publish_image_keeps_ten_tags(lab_root, make_lab, capsys):
    write_projects(lab_root)
    tags = listing("latest", *[stamped(index) for index in range(1, 11)])
    runner = registry(packages=wheels("tool", WHEEL), tags=tags)
    lab = make_lab(runner=runner)

    assert Publisher(lab).image("tool", STAMP) == 0

    assert ssh_starting(runner, "sudo rm") == []
    assert runner.find("garbage-collect") == []
    assert "Pruned" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("package", "images"),
    [("app-package", ["app"]), ("tool", ["tool"])],
    ids=["app-package", "tool"],
)
def test_dependents_follow_the_image_package(make_lab, package, images):
    assert [item.name for item in Publisher(make_lab()).dependents(package)] == images
