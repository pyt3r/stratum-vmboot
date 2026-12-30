from pathlib import Path

import pytest
from stratvm.artifacts import _box_rows
from stratvm.assets import bootstrap_sh
from stratvm.cli import main
from stratvm.errors import StratvmError
from stratvm.host.boxes import Boxes
from stratvm.host.doctor import doctor
from stratvm.host.ops import Lab, image_script
from stratvm.host.tasks import render_tasks, write_tasks
from stratvm.inventory import (
    check_inventory,
    inventory_warnings,
    load_inventory,
    parse_inventory,
    read_inventory,
)
from stratvm.profile import init_lab, machine_profile
from stratvm.run import Result
from stratvm.schema import MOVED
from stratvm.urls import route_paths, routes_file, vm_urls

FIXTURES = Path(__file__).resolve().parent / "fixtures"
HEAD = 'schema_version = 2\n[tailscale]\ntailnet = "labnet-01"\n'
DEV = '[[vms]]\nname = "dev"\n'
BASE = "https://stratvm-dev.labnet-01.ts.net"
LEGACY = (FIXTURES / "inventory.toml").read_text()


def v2(extra="", vms=DEV):
    return parse_inventory(HEAD + extra + vms)


def lab_dir(root, text):
    path = root / "vm" / "inventory.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return load_inventory(path)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Runner:
    def __init__(self, state="running"):
        self.state = state
        self.calls = []

    def run(self, args, **_kwargs):
        self.calls.append(list(args))
        if list(args[:2]) == ["vagrant", "status"]:
            return Result(0, f"1,default,state,{self.state}\n", "")
        return Result(0, "", "")


def test_minimal_inventory_uses_defaults():
    inventory = v2()
    lab = inventory.lab
    assert lab.schema_version == 2
    assert lab.title == lab.name_prefix == lab.box_namespace == lab.image_namespace == "stratvm"
    assert lab.stratvm_image == "pyt3r/stratvm:latest"
    assert lab.image_source == lab.stratvm_source == "ghcr"
    assert (lab.ghcr_domain, lab.ghcr_user) == ("ghcr.io", "")
    assert (lab.box, lab.box_version) == ("debian/trixie64", "13.20260519.1")
    assert lab.public_boxes == "https://pyt3r.github.io/stratvm/boxes"
    assert lab.guest.work_dir == "/work/stratvm"
    assert lab.guest.compose_project == "stratvm"
    assert inventory.hosts["local"].platform == "auto"
    vm = inventory.vm("dev")
    assert (vm.role, vm.host, vm.order, vm.sync) == ("dev", "local", 10, "copy")
    assert (vm.cpus, vm.memory) == (2, 2048)


def test_derived_defaults():
    inventory = v2('[guest]\nslug = "acme"\n[hosts.desk]\n', DEV + '[[vms]]\nname = "two"\n')
    assert inventory.lab.guest.work_dir == "/work/acme"
    assert inventory.lab.guest.compose_project == "acme"
    assert [vm.host for vm in inventory.vms] == ["desk", "desk"]
    assert [vm.order for vm in inventory.vms] == [10, 20]
    assert v2('[boxes]\ncatalog = ""\n').lab.public_boxes == ""


def test_public_is_stored_as_ghcr(tmp_path):
    inventory = v2('[registry]\nsource = "public"\nstratvm_source = "public"\n')
    profile = machine_profile(tmp_path, inventory, inventory.vm("dev"))
    assert inventory.lab.image_source == "ghcr"
    assert profile["bootstrap"]["STRATVM_SOURCE"] == "ghcr"
    legacy = parse_inventory(LEGACY.replace('image_source = "registry"', 'image_source = "public"'))
    assert legacy.lab.image_source == "ghcr"


def test_legacy_schema_keeps_its_rules():
    assert parse_inventory("schema_version = 1\n" + LEGACY) == parse_inventory(LEGACY)
    with pytest.raises(StratvmError, match="inventory lab is missing stratvm_image"):
        parse_inventory('[lab]\ntailnet = "labnet-01"\n')
    legacy = parse_inventory(LEGACY)
    assert legacy.lab.public_boxes == ""
    assert not any(vm.derive_urls for vm in legacy.vms)


@pytest.mark.parametrize(
    ("value", "message"),
    [("3", "Upgrade stratvm"), ("0", "must be 1 or 2"), ('"2"', "integer"), ("true", "integer")],
)
def test_unsupported_schema_versions(value, message):
    with pytest.raises(StratvmError, match=message):
        parse_inventory(f"schema_version = {value}\n")


def test_every_legacy_key_still_works_in_v2(tmp_path):
    legacy = load_inventory(FIXTURES / "inventory.toml")
    path = tmp_path / "inventory.toml"
    path.write_text("schema_version = 2\n" + LEGACY)
    moved, warnings = check_inventory(path)
    present = [key for key in MOVED.values() if key in read_inventory(path)["lab"]]
    assert len(warnings) == len(present)
    assert "lab.image_source is deprecated. Use registry.source." in warnings
    for key in present:
        assert getattr(moved.lab, key) == getattr(legacy.lab, key)


def test_alias_conflicts():
    same = v2('[lab]\nimage_source = "ghcr"\n[registry]\nsource = "public"\n')
    assert same.lab.image_source == "ghcr"
    with pytest.raises(StratvmError, match="lab.box and boxes.default have different values"):
        v2('[lab]\nbox = "a/b"\n[boxes]\ndefault = "c/d"\n')


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_auto_platform_matches_this_machine(tmp_path, platform):
    inventory = lab_dir(tmp_path, HEAD + DEV)
    lab = Lab(tmp_path, runner=Runner(), platform=platform)
    assert lab.is_local(inventory.vm("dev"))


def test_several_hosts_need_explicit_settings():
    hosts = '[hosts.a]\nplatform = "darwin"\n[hosts.b]\n'
    with pytest.raises(StratvmError) as caught:
        v2(hosts)
    assert "hosts.b.platform must be darwin or linux" in str(caught.value)
    assert "vms.dev.host is required" in str(caught.value)
    with pytest.raises(StratvmError, match="each needs hostname"):
        v2(hosts + 'platform = "darwin"\n', DEV + 'host = "a"\n')
    with pytest.raises(StratvmError, match="must be darwin or linux"):
        v2('[hosts.a]\nplatform = "windows"\n')


def test_other_default_box_floats(tmp_path):
    inventory = v2('[boxes]\ndefault = "stratvm/agent"\n')
    vm = inventory.vm("dev")
    assert inventory.box_pin(vm) == ("stratvm/agent", "")
    assert inventory.floating_lab_box(vm) == "stratvm/agent"
    profile = machine_profile(tmp_path, inventory, vm)
    assert profile["box_version"] == "" and profile["box_check_update"] is True
    old, new = "0.1.20260101000000", "0.1.20260201000000"
    registry = {"boxes": {"stratvm/agent": [old, new]}}
    row = _box_rows(inventory, registry, vm, {"box": "stratvm/agent", "version": old})[0]
    assert row.latest == new

    pinned = v2('[boxes]\ndefault = "stratvm/agent"\n', DEV + f'box_version = "{old}"\n')
    assert not pinned.box_floats(pinned.vm("dev"))
    assert not v2().box_floats(v2().vm("dev"))


def test_box_builds_ask_for_a_version(tmp_path):
    inventory = lab_dir(tmp_path, HEAD + '[boxes]\ndefault = "acme/base"\n' + DEV)
    boxes = Boxes(Lab(tmp_path, runner=Runner(), inventory=inventory))
    with pytest.raises(StratvmError, match="Set boxes.version"):
        boxes.mirror_base()
    with pytest.raises(StratvmError, match="Set boxes.version"):
        boxes.package("base")


@pytest.mark.parametrize("action", ["create", "update"])
def test_token_needs_ghcr_user(tmp_path, action):
    lab_dir(tmp_path, HEAD + DEV)
    write(tmp_path / "secrets" / "ghcr-token", "ghp_example\n")
    runner = Runner()
    lab = Lab(tmp_path, runner=runner, http=lambda _url: 200)
    with pytest.raises(StratvmError, match="registry.ghcr_user"):
        getattr(lab, action)("dev")
    assert runner.calls == []
    write(tmp_path / "secrets" / "ghcr-token", "replace-with-github-token\n")
    lab.require_ghcr_user(lab.inventory.vm("dev"))


def test_login_is_skipped_without_a_user():
    assert '[ -n "${GHCR_USER:-}" ]' in image_script(v2())
    assert '-n "${GHCR_USER:-}"' in bootstrap_sh().read_text()


# URLs

APP_ROUTES = """# handle /comment* {
:8444 {
	handle /dozzle* {
		reverse_proxy 127.0.0.1:8080 {
			flush_interval -1
		}
	}
	handle_path /notes* {
		reverse_proxy notes:8080
	}
	handle /v2* {
		reverse_proxy 127.0.0.1:5000
	}
	handle @named {
		respond "x"
	}
	handle /health {
		respond "ok"
	}
	handle {
		reverse_proxy 127.0.0.1:9120
	}
}
"""


def test_route_paths():
    assert route_paths(APP_ROUTES, core=True) == ["/notes/", "/health", "/", "/dozzle"]
    assert route_paths(APP_ROUTES) == ["/notes/", "/health"]
    assert route_paths(":8444 {\n handle {\n error 404\n }\n}\n") == []


def test_urls_follow_the_served_routes(tmp_path):
    inventory = v2()
    vm = inventory.vm("dev")
    assert vm_urls(tmp_path, inventory, vm) == ()
    write(tmp_path / "vm/guest/docker-admin/routes.Caddyfile", APP_ROUTES)
    assert vm_urls(tmp_path, inventory, vm) == (BASE + "/notes/", BASE + "/health")
    overlay = tmp_path / "vm/machines/dev/overlay/docker-admin/routes.Caddyfile"
    write(overlay, ":8444 {\n handle {\n reverse_proxy app:80\n }\n}\n")
    assert routes_file(tmp_path, inventory, vm) == overlay
    assert vm_urls(tmp_path, inventory, vm) == (BASE + "/",)


def test_core_and_registry_urls(tmp_path):
    inventory = v2('[lab]\ncore_vm = "dev"\nregistry_vm = "reg"\n', DEV + '[[vms]]\nname = "reg"\n')
    assert vm_urls(tmp_path, inventory, inventory.vm("dev")) == (BASE + "/", BASE + "/dozzle")
    reg = "https://stratvm-reg.labnet-01.ts.net"
    assert vm_urls(tmp_path, inventory, inventory.vm("reg")) == (
        reg + "/",
        reg + "/pypi/",
        reg + "/boxes/",
        reg + "/images/",
    )


def test_explicit_urls_override(tmp_path):
    inventory = v2(vms=DEV + 'urls = ["/x/", "https://example.com/"]\n')
    assert vm_urls(tmp_path, inventory, inventory.vm("dev")) == (
        BASE + "/x/",
        "https://example.com/",
    )
    off = v2('[lab]\ncore_vm = "dev"\n', DEV + "urls = []\n")
    assert vm_urls(tmp_path, off, off.vm("dev")) == ()


def test_status_browser_and_tasks_use_derived_urls(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "")
    inventory = lab_dir(
        tmp_path, HEAD + '[lab]\ncore_vm = "dev"\n' + DEV + '[[vms]]\nname = "app"\n'
    )
    write(tmp_path / "vm/machines/app/overlay/docker-admin/routes.Caddyfile", APP_ROUTES)
    opened = []
    lab = Lab(tmp_path, runner=Runner(), opener=opened.append, http=lambda _url: 200)
    lab.status()
    out = capsys.readouterr().out
    assert "URLS" in out and BASE + "/dozzle" in out
    lab.open_browser("app")
    assert opened[0] == "https://stratvm-app.labnet-01.ts.net/notes/"
    Lab(tmp_path, runner=Runner("poweroff"), http=lambda _url: 200).status()
    assert BASE not in capsys.readouterr().out
    tasks = write_tasks(tmp_path, inventory).read_text()
    assert "Open Browser dev" in tasks and "Open Browser app" in tasks
    labels = [task["label"] for task in render_tasks(v2(), tmp_path)["tasks"]]
    assert "Open Browser dev" not in labels


# Validation


@pytest.mark.parametrize(
    ("extra", "vms", "message"),
    [
        ("", DEV + "cpu = 2\n", "Unknown key vms.dev.cpu. Did you mean cpus?"),
        ("[nope]\n", DEV, "Unknown key nope"),
        ("", DEV + 'cpus = "2"\n', "vms.dev.cpus must be an integer"),
        ("", DEV + "cpus = true\n", "must be an integer"),
        ("", DEV + "memory = 0\n", "at least 1"),
        ("", DEV + 'release = "yes"\n', "true or false"),
        ("", DEV + "urls = [1]\n", "list of strings"),
        ("", DEV + 'urls = ["notes"]\n', "must start with /"),
        ("", DEV + 'sync = "rsync"\n', "must be copy or mount"),
        ("", DEV + 'role = ""\n', "role is empty"),
        ("", DEV + 'host = "far"\n', "is not a host"),
        ("", DEV + DEV, "used more than once"),
        ("", "[[vms]]\n", "vms\\[0\\].name is required"),
        ("", '[[vms]]\nname = "My_VM"\n', "DNS-safe"),
        ('name_prefix = "Bad"\n', DEV, "tailscale.name_prefix"),
        ('provision_tag = "admin"\n', DEV, "tag:name"),
        ('[boxes]\ndefault = "debian"\n', DEV, "not a box name"),
        ("", DEV + 'box_version = "a b"\n', "not a box version"),
        ('[registry]\nstratvm_image = "Not An Image"\n', DEV, "not an image reference"),
        ('[registry]\nsource = "s3"\n', DEV, "must be public or registry"),
        ('[registry]\nstratvm_source = "s3"\n', DEV, "public, registry, or mount"),
        ('[registry]\nstratvm_source = "registry"\n', DEV, "stratvm_registry_image is required"),
        ('[registry]\nsource = "registry"\n', DEV, "lab.registry_vm is required"),
        ('[boxes]\ndefault = "stratvm/agent"\ncatalog = ""\n', DEV, "lab.registry_vm is required"),
        ('[lab]\ncore_vm = "gone"\n', DEV, "lab.core_vm gone is not a VM"),
        ('[guest]\nslug = "a/b"\n', DEV, "guest.slug"),
        ('[guest]\nwork_dir = "work"\n', DEV, "absolute path"),
        ("", '[vms]\nname = "dev"\n', "written \\[\\[vms\\]\\]"),
        (
            "",
            DEV + '[[images]]\nname = "a"\ncontext = "."\npackage = "p"\nghcr = "o/a"\n',
            "images.a.package p is not in \\[\\[python\\]\\]",
        ),
        (
            "",
            DEV + '[[python]]\nname = "p"\n[[images]]\nname = "a"\ncontext = "."\npackage = "p"\n',
            "images.a.ghcr is required",
        ),
    ],
)
def test_v2_errors(extra, vms, message):
    with pytest.raises(StratvmError, match=message):
        v2(extra, vms)


def test_v2_reports_all_problems():
    with pytest.raises(StratvmError) as caught:
        parse_inventory('schema_version = 2\n[[vms]]\nname = "dev"\ncpus = 0\nsync = "x"\n')
    text = str(caught.value)
    assert "3 problems" in text and "tailscale.tailnet is required" in text


def test_valid_image_references():
    digest = "sha256:" + "a" * 64
    for ref in ("stratvm", "localhost:5000/a/b:1.2", f"ghcr.io/o/app@{digest}"):
        assert v2(f'[registry]\nstratvm_image = "{ref}"\n').lab.stratvm_image == ref


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[lab\n", "not valid TOML"),
        ('lab = "x"\n', "lab must be a table"),
        ("[hosts.a]\n", "hosts.a is missing platform"),
        (LEGACY.replace("order = 10", 'order = "ten"', 1), "order must be an integer"),
        (LEGACY.replace('tailnet = "labnet-01"', "tailnet = 5"), "lab.tailnet must be a string"),
        (LEGACY.replace("order = 10", 'order = 10\nurls = "x"', 1), "list of strings"),
        ('[vms]\nname = "dev"\n', "list of tables"),
    ],
)
def test_legacy_parse_errors_are_readable(tmp_path, text, message):
    path = tmp_path / "inventory.toml"
    path.write_text(text)
    with pytest.raises(StratvmError, match=message):
        load_inventory(path)


def _warnings(root, text):
    lab_dir(root, text)
    inventory, warnings = check_inventory(root / "vm" / "inventory.toml")
    return "\n".join(inventory_warnings(root, inventory, warnings))


def test_warnings(tmp_path):
    assert _warnings(tmp_path, HEAD + DEV) == ""
    assert "still replace-with-tailnet" in _warnings(
        tmp_path, HEAD.replace("labnet-01", "replace-with-tailnet") + DEV
    )
    assert "ends in .ts.net" in _warnings(tmp_path, HEAD.replace("labnet-01", "x.ts.net") + DEV)
    stale = DEV + 'urls = ["https://stratvm-dev.old.ts.net/", "https://example.com/"]\n'
    found = _warnings(tmp_path, HEAD + stale)
    assert "old.ts.net" in found and "example.com" not in found
    (tmp_path / "vm/machines/dev/overlay").mkdir(parents=True)
    assert 'sync = "mount"' in _warnings(tmp_path, HEAD + DEV + 'sync = "mount"\n')
    found = _warnings(tmp_path, LEGACY.replace("[lab]\n", "[lab]\ntypo = 1\n") + "[boxes]\n")
    assert "Unknown key lab.typo" in found and "schema_version = 2" in found


@pytest.mark.parametrize("command", [["validate"], ["host", "validate"]])
def test_validate_command(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)
    assert main(command) == 1
    path = tmp_path / "vm" / "inventory.toml"
    write(path, HEAD.replace("labnet-01", "replace-with-tailnet") + DEV)
    assert main(command) == 0
    out = capsys.readouterr().out
    assert "Warning:" in out and "is valid" in out
    assert sorted(item.name for item in tmp_path.rglob("*")) == ["inventory.toml", "vm"]
    path.write_text(HEAD + DEV + "cpus = 0\n")
    assert main(command) == 1
    assert "vms.dev.cpus" in capsys.readouterr().err


def test_doctor_fails_on_invalid_inventory(tmp_path, capsys):
    write(tmp_path / "vm" / "inventory.toml", "schema_version = 2\n")
    code = doctor(
        Runner(),
        lambda name: f"/usr/bin/{name}",
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )
    assert code == 1
    assert "tailscale.tailnet is required" in capsys.readouterr().out


# init


def test_starter_is_minimal(tmp_path):
    assert init_lab(tmp_path).read_text() == (
        "# Tailscale hostname is stratvm-dev. The tag is tag:stratvm-dev.\n"
        "schema_version = 2\n\n"
        '[lab]\ntitle = "stratvm"\n\n'
        '[tailscale]\ntailnet = "replace-with-tailnet"\n\n'
        '[[vms]]\nname = "dev"\n'
    )


def test_init_writes_a_host_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--yes", "--host", "local"]) == 0
    assert "[hosts.local]" in (tmp_path / "vm/inventory.toml").read_text()
    path = init_lab(tmp_path / "b", platform="linux2")
    assert load_inventory(path).hosts["local"].platform == "linux"
    with pytest.raises(StratvmError, match="DNS-safe"):
        init_lab(tmp_path / "c", vm="Bad Name")
    assert not (tmp_path / "c").exists()


def test_init_does_not_ask_for_the_platform(tmp_path, monkeypatch):
    prompts = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "")
    assert main(["init"]) == 0
    assert prompts and not any("platform" in prompt for prompt in prompts)
