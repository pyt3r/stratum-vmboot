import pytest
from helpers import FakeVagrant, write_file
from stratvm.cli import main
from stratvm.errors import StratvmError
from stratvm.host.boxes import Boxes
from stratvm.host.doctor import doctor
from stratvm.host.ops import Lab
from stratvm.host.tasks import render_tasks, write_tasks
from stratvm.inventory import find_root, inventory_warnings, load_inventory, parse_inventory
from stratvm.profile import init_lab, machine_profile
from stratvm.urls import route_paths, routes_file, vm_urls

HEAD = 'schema_version = 0\n[tailscale]\ntailnet = "labnet-01"\n'
DEV = '[[vms]]\nname = "dev"\n'
BASE = "https://stratvm-dev.labnet-01.ts.net"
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


def lab_with(extra="", vms=DEV):
    return parse_inventory(HEAD + extra + vms)


def lab_dir(root, text):
    path = root / "vm" / "inventory.toml"
    write_file(path, text)
    return load_inventory(path)


def warnings(root, text):
    return "\n".join(inventory_warnings(root, lab_dir(root, text)))


def test_minimal_inventory_uses_defaults():
    inventory = lab_with()
    lab = inventory.lab

    assert lab.schema_version == 0
    assert lab.title == lab.name_prefix == lab.box_namespace == lab.image_namespace == "stratvm"
    assert lab.image_source == "public"
    assert (lab.ghcr_domain, lab.ghcr_user) == ("ghcr.io", "")
    assert (lab.box, lab.box_version) == ("debian/trixie64", "13.20260519.1")
    assert lab.public_boxes == "https://pyt3r.com/stratvm/boxes"
    assert lab.guest.work_dir == "/work/stratvm"
    assert lab.guest.compose_project == "stratvm"
    assert inventory.hosts["local"].platform == "auto"
    vm = inventory.vm("dev")
    assert (vm.role, vm.host, vm.order, vm.sync) == ("dev", "local", 10, "copy")
    assert (vm.cpus, vm.memory) == (2, 2048)


def test_derived_defaults():
    inventory = lab_with('[guest]\nslug = "acme"\n[hosts.desk]\n', DEV + '[[vms]]\nname = "two"\n')

    assert inventory.lab.guest.work_dir == "/work/acme"
    assert inventory.lab.guest.compose_project == "acme"
    assert [vm.host for vm in inventory.vms] == ["desk", "desk"]
    assert [vm.order for vm in inventory.vms] == [10, 20]
    assert lab_with('[boxes]\ncatalog = ""\n').lab.public_boxes == ""


def test_public_source_is_kept():
    assert lab_with('[registry]\nsource = "public"\n').lab.image_source == "public"


def test_schema_version_is_required():
    with pytest.raises(StratvmError) as caught:
        parse_inventory('[tailscale]\ntailnet = "labnet-01"\n')

    assert str(caught.value) == (
        "schema_version is required. This stratvm supports schema_version = 0."
    )


@pytest.mark.parametrize("value", ["1", "2", "3", "-1", '"0"', "false", "true", "0.0"])
def test_unsupported_schema_versions(value):
    with pytest.raises(StratvmError) as caught:
        parse_inventory(f"schema_version = {value}\n")

    assert str(caught.value).endswith("This stratvm supports schema_version = 0.")


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_auto_platform_matches_this_machine(tmp_path, platform):
    inventory = lab_dir(tmp_path, HEAD + DEV)
    lab = Lab(tmp_path, runner=FakeVagrant({"dev": "running"}), platform=platform)

    assert lab.is_local(inventory.vm("dev"))


def test_other_default_box_floats(tmp_path):
    inventory = lab_with('[boxes]\ndefault = "stratvm/agent"\n')
    vm = inventory.vm("dev")

    assert inventory.box_pin(vm) == ("stratvm/agent", "")
    assert inventory.floating_lab_box(vm) == "stratvm/agent"
    profile = machine_profile(tmp_path, inventory, vm)
    assert profile["box_version"] == "" and profile["box_check_update"] is True

    pinned = lab_with('[boxes]\ndefault = "stratvm/agent"\n', DEV + 'box_version = "0.1.1"\n')
    assert not pinned.box_floats(pinned.vm("dev"))
    assert not lab_with().box_floats(lab_with().vm("dev"))


@pytest.mark.parametrize("action", ["mirror_base", "package"])
def test_box_builds_ask_for_a_version(tmp_path, action):
    inventory = lab_dir(tmp_path, HEAD + '[boxes]\ndefault = "acme/base"\n' + DEV)
    boxes = Boxes(Lab(tmp_path, runner=FakeVagrant(), inventory=inventory))

    with pytest.raises(StratvmError, match="Set boxes.version"):
        if action == "package":
            boxes.package("base")
        else:
            boxes.mirror_base()


@pytest.mark.parametrize("action", ["create", "update"])
def test_token_needs_ghcr_user(tmp_path, action):
    lab_dir(tmp_path, HEAD + DEV)
    write_file(tmp_path / "secrets" / "ghcr-token", "ghp_example\n")
    runner = FakeVagrant()
    lab = Lab(tmp_path, runner=runner, http=lambda _url: 200)

    with pytest.raises(StratvmError, match="registry.ghcr_user"):
        getattr(lab, action)("dev")
    assert runner.calls == []
    write_file(tmp_path / "secrets" / "ghcr-token", "replace-with-github-token\n")
    lab.require_ghcr_user()


def test_route_paths():
    assert route_paths(APP_ROUTES, core=True) == ["/notes/", "/health", "/", "/dozzle"]
    assert route_paths(APP_ROUTES) == ["/notes/", "/health"]
    assert route_paths(":8444 {\n handle {\n error 404\n }\n}\n") == []


def test_urls_follow_the_served_routes(tmp_path):
    inventory = lab_with()
    vm = inventory.vm("dev")

    assert vm_urls(tmp_path, inventory, vm) == ()
    write_file(tmp_path / "vm/guest/docker-admin/routes.Caddyfile", APP_ROUTES)
    assert vm_urls(tmp_path, inventory, vm) == (BASE + "/notes/", BASE + "/health")
    overlay = tmp_path / "vm/machines/dev/overlay/docker-admin/routes.Caddyfile"
    write_file(overlay, ":8444 {\n handle {\n reverse_proxy app:80\n }\n}\n")
    assert routes_file(tmp_path, inventory, vm) == overlay
    assert vm_urls(tmp_path, inventory, vm) == (BASE + "/",)


def test_core_and_registry_urls(tmp_path):
    inventory = lab_with(
        '[lab]\ncore_vm = "dev"\nregistry_vm = "reg"\n', DEV + '[[vms]]\nname = "reg"\n'
    )
    reg = "https://stratvm-reg.labnet-01.ts.net"

    assert vm_urls(tmp_path, inventory, inventory.vm("dev")) == (BASE + "/", BASE + "/dozzle")
    assert vm_urls(tmp_path, inventory, inventory.vm("reg")) == (
        reg + "/",
        reg + "/pypi/",
        reg + "/boxes/",
        reg + "/images/",
    )


def test_explicit_urls_override(tmp_path):
    inventory = lab_with(vms=DEV + 'urls = ["/x/", "https://example.com/"]\n')

    assert vm_urls(tmp_path, inventory, inventory.vm("dev")) == (
        BASE + "/x/",
        "https://example.com/",
    )
    off = lab_with('[lab]\ncore_vm = "dev"\n', DEV + "urls = []\n")
    assert vm_urls(tmp_path, off, off.vm("dev")) == ()


def test_status_browser_and_tasks_use_derived_urls(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "")
    inventory = lab_dir(
        tmp_path, HEAD + '[lab]\ncore_vm = "dev"\n' + DEV + '[[vms]]\nname = "app"\n'
    )
    write_file(tmp_path / "vm/machines/app/overlay/docker-admin/routes.Caddyfile", APP_ROUTES)
    opened = []
    lab = Lab(
        tmp_path,
        runner=FakeVagrant({"dev": "running", "app": "running"}),
        opener=opened.append,
        http=lambda _url: 200,
    )

    lab.status()
    out = capsys.readouterr().out
    assert "URLS" in out and BASE + "/dozzle" in out
    lab.open_browser("app")
    assert opened[0] == "https://stratvm-app.labnet-01.ts.net/notes/"
    Lab(
        tmp_path,
        runner=FakeVagrant({"dev": "poweroff", "app": "poweroff"}),
        http=lambda _url: 200,
    ).status()
    assert BASE not in capsys.readouterr().out
    tasks = write_tasks(tmp_path, inventory).read_text()
    assert "Open Browser dev" in tasks and "Open Browser app" in tasks
    labels = [task["label"] for task in render_tasks(lab_with(), tmp_path)["tasks"]]
    assert "Open Browser dev" not in labels


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[lab\n", "not valid TOML"),
        ("schema_version = 0\n[tailscale]\ntailnet = 5\n", "tailscale.tailnet must be a string"),
    ],
)
def test_parse_errors_are_readable(tmp_path, text, message):
    path = tmp_path / "inventory.toml"
    path.write_text(text)

    with pytest.raises(StratvmError, match=message):
        load_inventory(path)


def test_missing_inventory_file_is_reported(tmp_path):
    path = tmp_path / "inventory.toml"

    with pytest.raises(StratvmError, match="Missing"):
        load_inventory(path)


def test_find_root_walks_up_from_a_nested_directory(tmp_path):
    lab_dir(tmp_path, HEAD + DEV)
    nested = tmp_path / "vm" / "machines" / "dev"
    nested.mkdir(parents=True)

    assert find_root(nested) == tmp_path.resolve()


def test_find_root_fails_when_no_inventory_is_above(tmp_path):
    with pytest.raises(StratvmError, match="vm/inventory.toml was not found"):
        find_root(tmp_path)


def test_warnings(tmp_path):
    assert warnings(tmp_path, HEAD + DEV) == ""
    assert "still replace-with-tailnet" in warnings(
        tmp_path, HEAD.replace("labnet-01", "replace-with-tailnet") + DEV
    )
    assert "ends in .ts.net" in warnings(tmp_path, HEAD.replace("labnet-01", "x.ts.net") + DEV)
    stale = DEV + 'urls = ["https://stratvm-dev.old.ts.net/", "https://example.com/"]\n'
    found = warnings(tmp_path, HEAD + stale)
    assert "old.ts.net" in found and "example.com" not in found
    (tmp_path / "vm/machines/dev/overlay").mkdir(parents=True)
    assert 'sync = "mount"' in warnings(tmp_path, HEAD + DEV + 'sync = "mount"\n')


@pytest.mark.parametrize("command", [["validate"], ["host", "validate"]])
def test_validate_command(tmp_path, monkeypatch, capsys, command):
    monkeypatch.chdir(tmp_path)

    assert main(command) == 1
    path = tmp_path / "vm" / "inventory.toml"
    write_file(path, HEAD.replace("labnet-01", "replace-with-tailnet") + DEV)
    assert main(command) == 0
    out = capsys.readouterr().out
    assert "Warning:" in out and "is valid (schema version 0, 1 VM)" in out
    assert sorted(item.name for item in tmp_path.rglob("*")) == ["inventory.toml", "vm"]
    path.write_text(HEAD + DEV + "cpus = 0\n")
    assert main(command) == 1
    assert "vms.dev.cpus" in capsys.readouterr().err


def test_doctor_fails_on_invalid_inventory(tmp_path, capsys):
    write_file(tmp_path / "vm" / "inventory.toml", "schema_version = 0\n")

    code = doctor(
        FakeVagrant(),
        lambda name: f"/usr/bin/{name}",
        platform="darwin",
        plugins={"vagrant-qemu": "0.8.0"},
        cwd=tmp_path,
        python_info=(3, 12, 4),
        app_present=True,
    )

    assert code == 1
    assert "tailscale.tailnet is required" in capsys.readouterr().out


def test_init_cli_writes_a_host_only_when_asked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert main(["init", "--yes", "--host", "local"]) == 0
    assert "[hosts.local]" in (tmp_path / "vm/inventory.toml").read_text()


def test_init_does_not_ask_for_the_platform(tmp_path, monkeypatch):
    prompts = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: prompts.append(prompt) or "")

    assert main(["init"]) == 0
    assert prompts and not any("platform" in prompt for prompt in prompts)


def test_init_lab_normalizes_linux_and_refuses_a_bad_vm_name(tmp_path):
    path = init_lab(tmp_path / "b", platform="linux2")

    assert load_inventory(path).hosts["local"].platform == "linux"
    with pytest.raises(StratvmError, match="DNS-safe"):
        init_lab(tmp_path / "c", vm="Bad Name")
    assert not (tmp_path / "c").exists()
