import re
from dataclasses import dataclass
from typing import Literal

import pytest
from stratvm import schema
from stratvm.errors import StratvmError
from stratvm.inventory import GuestLayout, build_inventory
from stratvm.schema import setting

LOWER = schema.Pattern(re.compile("^[a-z]+$"), "lowercase")


@dataclass(frozen=True)
class Sample:
    name: str = setting(pattern=LOWER)
    derived: str = setting(required=False)
    mode: Literal["a", "b"] = setting("a")
    count: int = setting(2, minimum=1)
    flag: bool = setting(False)
    items: tuple[str, ...] = setting((), pattern=LOWER)
    label: str = setting("x", nonempty=True)
    kept: str = setting("y", keep_empty=True, pattern=LOWER)
    other: str = setting("", key="renamed", fallback="z")
    internal: str = ""


def check(**data):
    return schema.check(Sample, {"name": "n", **data})


def test_checker_fills_defaults_and_leaves_derived_fields_out():
    values, errors = check()
    assert errors == []
    assert values == {
        "name": "n",
        "mode": "a",
        "count": 2,
        "flag": False,
        "items": (),
        "label": "x",
        "kept": "y",
        "other": "z",
    }


def test_checker_converts_and_maps_values():
    values, errors = check(items=["a"], renamed="r", kept="", mode="", count=5, flag=True)
    assert errors == []
    assert values["items"] == ("a",)
    assert (values["other"], values["kept"], values["mode"]) == ("r", "", "a")
    assert (values["count"], values["flag"]) == (5, True)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "s.name is required."),
        ({"name": ""}, "s.name is empty."),
        ({"name": "N"}, "s.name 'N' is not lowercase."),
        ({"name": "n", "label": ""}, "s.label is empty."),
        ({"name": "n", "mode": "c"}, "s.mode 'c' must be a or b."),
        ({"name": "n", "count": True}, "s.count must be an integer."),
        ({"name": "n", "count": 0}, "s.count must be at least 1."),
        ({"name": "n", "flag": 1}, "s.flag must be true or false."),
        ({"name": "n", "items": "a"}, "s.items must be a list."),
        ({"name": "n", "items": [1]}, "s.items must be a list of strings."),
        ({"name": "n", "items": ["A"]}, "s.items 'A' is not lowercase."),
        ({"name": "n", "other": "r"}, "Unknown key s.other."),
        ({"name": "n", "internal": "r"}, "Unknown key s.internal."),
    ],
)
def test_checker_errors(data, message):
    assert schema.check(Sample, data, "s")[1] == [message]


def test_checker_refuses_unsupported_types():
    @dataclass
    class Odd:
        ratio: float = setting(1.0)

    with pytest.raises(TypeError, match="Unsupported setting type"):
        schema.check(Odd, {})


def test_constructors_do_not_validate():
    assert GuestLayout(slug="Not A Slug", work_dir="relative").slug == "Not A Slug"


def inventory(**sections):
    return build_inventory({"schema_version": 0, "tailscale": {"tailnet": "labnet"}, **sections})


def error(**sections):
    with pytest.raises(StratvmError) as caught:
        inventory(**sections)
    return str(caught.value)


def test_empty_strings_use_defaults():
    given = inventory(
        lab={"title": "", "core_vm": ""},
        tailscale={"tailnet": "labnet", "name_prefix": "", "provision_tag": ""},
        registry={"source": "", "namespace": "", "ghcr_domain": "", "ghcr_token": ""},
        boxes={"default": "", "version": "", "namespace": ""},
        guest={"slug": "", "work_dir": "", "compose_project": ""},
        hosts={"desk": {"platform": "", "ssh": "me@desk", "relay": ""}},
        vms=[{"name": "dev", "host": "", "sync": "", "secrets_dir": ""}],
        python=[{"name": "p", "path": ""}],
    )
    plain = inventory(hosts={"desk": {"ssh": "me@desk"}}, vms=[{"name": "dev"}])
    assert given.lab == plain.lab
    assert given.hosts == plain.hosts
    assert given.hosts["desk"].relay == "me@desk"
    assert given.vms == plain.vms
    assert given.vm("dev").secrets_dir == "secrets/vms/dev"
    assert given.python[0].path == "p"


def test_empty_required_and_nonempty_values_fail():
    assert error(vms=[{"name": ""}]) == "vms[0].name is empty."
    assert error(vms=[{"name": "dev", "role": ""}]) == "vms.dev.role is empty."
    image = {"name": "a", "context": "", "package": "", "ghcr": "o/a"}
    text = error(images=[image])
    assert "images.a.context is empty." in text and "images.a.package is empty." in text


def test_zero_order_is_kept():
    vm = inventory(vms=[{"name": "dev", "order": 0}]).vm("dev")
    assert vm.order == 0 and vm.derive_urls and vm.name_prefix == "stratvm"
    assert not inventory(vms=[{"name": "dev", "urls": []}]).vm("dev").derive_urls


@pytest.mark.parametrize("host", [{}, {"platform": ""}, {"platform": "auto"}])
def test_several_hosts_refuse_auto(host):
    hosts = {"a": {"platform": "linux"}, "b": host}
    assert error(hosts=hosts) == (
        "hosts.b.platform must be darwin or linux when the lab has several hosts."
    )


def test_host_platform_choices():
    assert inventory(hosts={"a": {"platform": "auto"}}).hosts["a"].platform == "auto"
    hosts = {"a": {"platform": "linux"}, "b": {"platform": 3}}
    assert error(hosts=hosts) == "hosts.b.platform must be a string."
    hosts["b"] = {"platform": "windows"}
    assert error(hosts=hosts) == "hosts.b.platform 'windows' must be darwin or linux."
    shared = {"a": {"platform": "linux", "hostname": "one"}, "b": {"platform": "linux"}}
    assert error(hosts=shared) == "Hosts b share platform linux, so each needs hostname."
    shared["b"]["hostname"] = "two"
    assert list(inventory(hosts=shared).hosts) == ["a", "b"]


def test_release_needs_the_registry_host():
    lab = {"registry_vm": "reg"}
    hosts = {"a": {"platform": "linux"}, "b": {"platform": "darwin"}}
    reg = {"name": "reg", "host": "a"}
    app = {"name": "app", "host": "b", "release": True}
    assert error(lab=lab, hosts=hosts, vms=[reg, app]) == (
        "app has release = true, so it must be on the registry host."
    )
    assert inventory(lab=lab, hosts=hosts, vms=[reg, {**app, "host": "a"}]).vm("app").release
    assert error(vms=[{"name": "app", "release": True}]) == (
        "lab.registry_vm is required for release = true."
    )


def test_long_hostname_fails():
    assert "longer than 63 characters" in error(vms=[{"name": "a" * 60}])


@pytest.mark.parametrize(
    ("sections", "where"),
    [
        ({"vms": [{"name": "dev", "derive_urls": True}]}, "vms.dev.derive_urls"),
        ({"vms": [{"name": "dev", "name_prefix": "x"}]}, "vms.dev.name_prefix"),
        ({"hosts": {"a": {"name": "a"}}}, "hosts.a.name"),
        ({"lab": {"schema_version": 0}}, "lab.schema_version"),
        ({"lab": {"guest": {}}}, "lab.guest"),
        ({"lab": {"public_boxes": ""}}, "lab.public_boxes"),
    ],
)
def test_internal_fields_are_unknown_keys(sections, where):
    assert error(**sections).startswith(f"Unknown key {where}.")
