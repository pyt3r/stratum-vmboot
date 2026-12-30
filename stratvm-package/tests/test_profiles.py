import json
from pathlib import Path

import pytest
from stratvm.errors import StratvmError
from stratvm.guest.roles import GuestPaths, update_guest
from stratvm.host.actions import actions_text
from stratvm.host.tasks import render_tasks, tasks_text
from stratvm.inventory import load_inventory
from stratvm.profile import init_lab, machine_profile, render_lab, resolved_catalog_url
from stratvm.render import render_vm_env
from stratvm.run import Result
from stratvm.secrets import prepare

ROOT = Path(__file__).resolve().parent / "fixtures"

PLAIN = """
[lab]
tailnet = "labnet-01"
stratvm_image = "ghcr.io/example/stratvm:latest"
stratvm_source = "ghcr"
image_source = "ghcr"
box = "debian/trixie64"
box_version = "13.20260519.1"
ghcr_domain = "ghcr.io"
ghcr_user = "example"
name_prefix = "lab"

[hosts.macbook]
platform = "darwin"

[[vms]]
name = "solo"
role = "work"
host = "macbook"
order = 10
sync = "copy"
cpus = 2
memory = 2048
"""


def _write(tmp_path, text):
    path = tmp_path / "inventory.toml"
    path.write_text(text)
    return load_inventory(path)


def test_one_plain_vm_needs_no_admin_or_registry(tmp_path):
    inventory = _write(tmp_path, PLAIN)
    assert inventory.lab.core_vm == ""
    assert inventory.lab.registry_vm == ""
    vm = inventory.vm("solo")
    assert vm.hostname == "lab-solo"
    assert vm.tag == "lab-work"
    text = render_vm_env(inventory, vm)
    assert "STRATVM_PROFILES=\n" in text or text.endswith("STRATVM_PROFILES=\n")
    assert "PERIPHERY_CORE_ADDRESS" not in text
    assert "STRATVM_REGISTRY" not in text
    profile = machine_profile(tmp_path, inventory, vm)
    assert profile["box"] == "debian/trixie64"
    assert profile["box_url"] == ""
    tasks = render_tasks(inventory)
    labels = [item["label"] for item in tasks["tasks"]]
    assert "Create VM solo" in labels
    assert "Mirror Base Box" not in labels
    assert json_actions_empty(inventory)


def json_actions_empty(inventory):
    payload = actions_text(inventory)
    return '"actions": []' in payload


def test_admin_without_registry(tmp_path):
    text = PLAIN.replace('name_prefix = "lab"\n', 'name_prefix = "lab"\ncore_vm = "admin"\n')
    text += """
[[vms]]
name = "admin"
role = "hub"
host = "macbook"
order = 5
sync = "copy"
"""
    inventory = _write(tmp_path, text)
    assert inventory.lab.core_vm == "admin"
    assert inventory.lab.registry_vm == ""
    admin = render_vm_env(inventory, inventory.vm("admin"))
    assert "STRATVM_PROFILES=hub,managed" in admin
    guest = render_vm_env(inventory, inventory.vm("solo"))
    assert "STRATVM_PROFILES=managed" in guest
    assert "PERIPHERY_CORE_ADDRESS=ws://lab-admin.labnet-01.ts.net:9120" in guest
    assert "KOMODO_STACK_SERVERS=lab-solo" in admin
    labels = [item["label"] for item in render_tasks(inventory)["tasks"]]
    assert "Create VM admin" in labels
    assert "Create VM solo" not in labels
    assert "stratvm-check-solo" not in actions_text(inventory)
    assert "stratvm-apply-solo" in actions_text(inventory)


def test_backup_procedure_relays_to_the_registry_host():
    fixture = load_inventory(ROOT / "inventory.toml")
    payload = json.loads(actions_text(fixture))
    names = {row["name"] for row in payload["procedures"]}
    assert "stratvm-backup-registry" in names
    backup = next(row for row in payload["actions"] if row["name"] == "stratvm-registry-backup")
    assert backup["arguments"]["command"] == "stratvm guest relay macbook registry backup"
    assert "Backup Registry" in [item["label"] for item in render_tasks(fixture)["tasks"]]


def test_registry_without_admin(tmp_path):
    text = PLAIN.replace('box = "debian/trixie64"', 'box = "lab/agent"')
    text = text.replace('name_prefix = "lab"\n', 'name_prefix = "lab"\nregistry_vm = "registry"\n')
    text += """
[[vms]]
name = "registry"
role = "store"
host = "macbook"
order = 5
sync = "copy"
"""
    inventory = _write(tmp_path, text)
    assert inventory.lab.core_vm == ""
    guest = render_vm_env(inventory, inventory.vm("solo"))
    assert "STRATVM_PROFILES=\n" in guest or guest.endswith("STRATVM_PROFILES=\n")
    assert "PERIPHERY_CORE_ADDRESS" not in guest
    registry = render_vm_env(inventory, inventory.vm("registry"))
    assert "STRATVM_PROFILES=registry" in registry
    labels = [item["label"] for item in render_tasks(inventory)["tasks"]]
    assert "Create VM solo" in labels
    assert "Create VM registry" in labels
    assert json_actions_empty(inventory)


def test_custom_prefix_and_release_flag(tmp_path):
    inventory = load_inventory(ROOT / "inventory.toml")
    assert inventory.vm("uat").release is True
    assert inventory.vm("uat-linux").release is False
    text = (
        (ROOT / "inventory.toml").read_text().replace('name_prefix = "lab"', 'name_prefix = "acme"')
    )
    inventory = _write(tmp_path, text)
    assert inventory.vm("dev").hostname == "acme-dev"
    assert inventory.vm("dev").tag == "acme-dev"
    assert inventory.lab.registry_host.startswith("acme-registry.")


def test_secrets_outside_the_repo(tmp_path):
    outside = tmp_path / "outside"
    token = outside / "token"
    secrets = outside / "solo"
    text = PLAIN.replace(
        'name_prefix = "lab"\n',
        f'name_prefix = "lab"\nghcr_token = "{token}"\n',
    )
    text = text.replace(
        "memory = 2048\n",
        f'memory = 2048\nsecrets_dir = "{secrets}"\n',
    )
    root = tmp_path / "lab"
    (root / "vm" / "secrets-template").mkdir(parents=True)
    (root / "vm" / "inventory.toml").write_text(text)
    (root / "vm" / "secrets-template" / "ghcr-token.example").write_text(
        "replace-with-github-token\n"
    )
    (root / "vm" / "secrets-template" / "tailscale.env.example").write_text("TS_AUTHKEY=\n")
    inventory = load_inventory(root / "vm" / "inventory.toml")
    prepare(root, inventory)
    assert token.is_file()
    assert (secrets / "tailscale.env").is_file()
    assert not (root / "secrets").exists()
    profile = machine_profile(root, inventory, inventory.vm("solo"))
    assert profile["secrets_dir"] == str(secrets.resolve())
    assert profile["ghcr_token"] == str(token.resolve())
    assert "token-value" not in str(profile)


def test_two_hosts_on_one_platform_need_hostname(tmp_path):
    text = (
        PLAIN
        + """
[hosts.other]
platform = "darwin"
"""
    )
    with pytest.raises(StratvmError, match="hostname"):
        _write(tmp_path, text)
    text = (
        PLAIN.replace(
            'platform = "darwin"\n',
            'platform = "darwin"\nhostname = "mac-a"\n',
        )
        + """
[hosts.other]
platform = "darwin"
hostname = "mac-b"
"""
    )
    inventory = _write(tmp_path, text)
    assert inventory.host_for_platform("darwin", hostname="mac-b").name == "other"


def test_stratvm_box_without_registry_is_rejected(tmp_path):
    text = PLAIN.replace('box = "debian/trixie64"', 'box = "stratvm/agent"')
    with pytest.raises(StratvmError, match="registry_vm"):
        _write(tmp_path, text)


def test_public_catalog_stratvm_box_needs_no_registry(tmp_path):
    text = PLAIN.replace(
        'box = "debian/trixie64"\n',
        'box = "stratvm/agent"\npublic_boxes = "https://example.test/boxes"\n',
    )
    inventory = _write(tmp_path, text)
    assert inventory.lab.registry_vm == ""
    assert inventory.vms[0].box == ""
    assert inventory.lab.box == "stratvm/agent"


def test_old_guest_env_still_starts_periphery(tmp_path):
    paths = GuestPaths(
        work=tmp_path / "work",
        generated=tmp_path / "generated",
        secrets=tmp_path / "secrets",
        ghcr_token=tmp_path / "ghcr-token",
        komodo=tmp_path / "komodo",
        stage_key=tmp_path / "stage",
        return_key=tmp_path / "return",
    )
    paths.generated.mkdir()
    paths.secrets.mkdir()
    paths.work.mkdir()
    (paths.work / "docker-admin").mkdir()
    (paths.generated / "vm.env").write_text(
        "STRATVM_ROLE=dev\n"
        "STRATVM_VM=dev\n"
        "TS_HOSTNAME=lab-dev\n"
        "TS_TAG=lab-dev\n"
        "TS_TAILNET=labnet-01\n"
        "PERIPHERY_CORE_ADDRESS=ws://lab-admin.labnet-01.ts.net:9120\n"
    )
    (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret\n")

    class FakeRunner:
        def __init__(self):
            self.calls = []

        def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
            self.calls.append({"args": list(args), "env": env})
            if args[:2] == ["docker", "compose"] and "ps" in args:
                return Result(0, "tailscale Up\n", "")
            return Result(0, "", "")

    runner = FakeRunner()
    assert update_guest(paths, runner, attempts=1) == 0
    assert any(call["args"][-1] == "periphery" for call in runner.calls)


def test_plain_guest_starts_listed_stacks(tmp_path):
    inventory = _write(tmp_path, PLAIN)
    paths = GuestPaths(
        work=tmp_path / "work",
        generated=tmp_path / "generated",
        secrets=tmp_path / "secrets",
        ghcr_token=tmp_path / "ghcr-token",
        komodo=tmp_path / "komodo",
        stage_key=tmp_path / "stage",
        return_key=tmp_path / "return",
    )
    paths.generated.mkdir()
    paths.secrets.mkdir()
    paths.work.mkdir()
    (paths.work / "docker-admin").mkdir()
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")
    hello = stacks / "app"
    hello.mkdir()
    (hello / "compose.yaml").write_text("name: hello\n")
    (paths.generated / "vm.env").write_text(render_vm_env(inventory, inventory.vm("solo")))
    (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret\n")

    class FakeRunner:
        def __init__(self):
            self.calls = []

        def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
            self.calls.append({"args": list(args), "cwd": cwd})
            if args[:2] == ["docker", "compose"] and "ps" in args:
                return Result(0, "tailscale Up\n", "")
            return Result(0, "", "")

    runner = FakeRunner()
    assert update_guest(paths, runner, attempts=1) == 0
    assert not any(call["args"][-1] == "periphery" for call in runner.calls)
    started = [
        call
        for call in runner.calls
        if call["args"][:2] == ["docker", "compose"]
        and call["args"][-2:] == ["up", "-d"]
        and call["cwd"]
        and str(call["cwd"]).endswith("app")
    ]
    assert started


def test_public_catalog_is_preferred_and_registry_is_the_fallback(tmp_path):
    text = (ROOT / "inventory.toml").read_text()
    text = text.replace(
        'box = "debian/trixie64"\n',
        'box = "debian/trixie64"\npublic_boxes = "https://example.test/boxes"\n',
    )
    inventory = _write(tmp_path, text)
    dev = inventory.vm("dev")
    profile = machine_profile(tmp_path, inventory, dev)
    assert profile["box_url"] == "https://example.test/boxes/lab/agent.json"
    registry = machine_profile(tmp_path, inventory, inventory.vm("registry"))
    assert registry["box_url"] == "https://example.test/boxes/debian/trixie64.json"
    assert resolved_catalog_url(inventory, dev, probe=lambda _url: 200) == (
        "https://example.test/boxes/lab/agent.json"
    )
    assert resolved_catalog_url(inventory, dev, probe=lambda _url: 0) == (
        f"{inventory.lab.boxes_url}/lab/agent/catalog.json"
    )
    fallback = machine_profile(tmp_path, inventory, dev, probe=lambda _url: 0)
    assert fallback["box_url"] == f"{inventory.lab.boxes_url}/lab/agent/catalog.json"
    source, image = inventory.lab.stratvm_for(dev)
    assert source == "registry"
    assert inventory.lab.stratvm_fallback(dev) == ""
    ghcr = _write(
        tmp_path,
        text.replace('stratvm_source = "registry"', 'stratvm_source = "ghcr"'),
    )
    assert ghcr.lab.stratvm_fallback(ghcr.vm("dev")) == ghcr.lab.stratvm_registry_image


def test_init_refuses_to_overwrite(tmp_path):
    path = init_lab(tmp_path, platform="darwin")
    assert path.is_file()
    inventory = load_inventory(path)
    assert len(inventory.vms) == 1
    assert inventory.lab.core_vm == ""
    assert inventory.lab.stratvm_image == "pyt3r/stratvm:latest"
    assert inventory.lab.box == "debian/trixie64"
    catalog = inventory.lab.public_catalog_url(inventory.lab.box)
    assert catalog.endswith("/boxes/debian/trixie64.json")
    assert "[[python]]" not in path.read_text()
    with pytest.raises(StratvmError, match="already exists"):
        init_lab(tmp_path, platform="darwin")


def test_render_writes_profiles_and_vagrantfiles(tmp_path):
    vm = tmp_path / "vm"
    vm.mkdir()
    (vm / "inventory.toml").write_text((ROOT / "inventory.toml").read_text())
    (vm / "secrets-template").mkdir()
    inventory = load_inventory(vm / "inventory.toml")
    for item in inventory.vms:
        (vm / "machines" / item.name).mkdir(parents=True)
    render_lab(tmp_path, inventory)
    for item in inventory.vms:
        machine = vm / "machines" / item.name
        assert (machine / "profile.json").is_file()
        assert "Stratvm.configure(config)" in (machine / "Vagrantfile").read_text()
        env = (machine / ".generated" / "vm.env").read_text()
        assert "STRATVM_PROFILES=" in env
    builder = json.loads((vm / "builder" / "profile.json").read_text())
    assert builder["guest"]["compose_project"] == "lab"
    assert builder["guest"]["boxes"] == "/srv/lab-boxes"
    assert builder["guest"]["packages"] == "/srv/lab-packages"
    assert builder["guest"]["images"] == "/srv/lab-images"
    assert builder["guest"]["title"] == "Lab"
    assert (tmp_path / ".vscode" / "tasks.json").read_text() == tasks_text(inventory)
    admin = (vm / "machines" / "admin" / ".generated" / "vm.env").read_text()
    assert "KOMODO_STACK_SERVERS=lab-dev,lab-uat,lab-uat-linux" in admin
    assembled = tmp_path / "build" / "guest" / "komodo" / "actions.json"
    assert assembled.is_file()
    assert "stratvm-pull-images-admin" in assembled.read_text()


def test_one_core_vm_is_its_own_stack_server(tmp_path):
    text = PLAIN.replace('name_prefix = "lab"\n', 'name_prefix = "lab"\ncore_vm = "solo"\n')
    inventory = _write(tmp_path, text)
    env = render_vm_env(inventory, inventory.vm("solo"))
    assert "STRATVM_PROFILES=hub,managed" in env
    assert "KOMODO_STACK_SERVERS=lab-solo" in env


def test_core_and_registry_still_use_the_core_as_the_stack_server(tmp_path):
    inventory = _write(
        tmp_path,
        """
[lab]
tailnet = "labnet-01"
stratvm_image = "ghcr.io/example/stratvm:latest"
stratvm_source = "ghcr"
image_source = "ghcr"
box = "debian/trixie64"
box_version = "13.20260519.1"
ghcr_domain = "ghcr.io"
ghcr_user = "example"
name_prefix = "lab"
core_vm = "admin"
registry_vm = "registry"

[hosts.macbook]
platform = "darwin"

[[vms]]
name = "admin"
role = "hub"
host = "macbook"
order = 5
sync = "copy"

[[vms]]
name = "registry"
role = "store"
host = "macbook"
order = 6
sync = "copy"
""",
    )
    env = render_vm_env(inventory, inventory.vm("admin"))
    assert "KOMODO_STACK_SERVERS=lab-admin" in env
