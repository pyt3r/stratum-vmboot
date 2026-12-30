import json

import pytest
from helpers import FIXTURES, INVENTORY, FakeRunner, copy_tree, ok, switch_to_public, write_file
from stratvm.errors import StratvmError
from stratvm.guest.roles import GuestPaths, update_guest
from stratvm.host.actions import actions_text
from stratvm.host.tasks import render_tasks, tasks_text
from stratvm.inventory import load_inventory
from stratvm.profile import init_lab, machine_profile, render_lab, resolved_catalog_url
from stratvm.render import render_vm_env
from stratvm.secrets import prepare

PLAIN = """
schema_version = 0

[lab]

[tailscale]
tailnet = "labnet-01"
name_prefix = "lab"

[registry]
source = "public"
ghcr_user = "example"

[boxes]
default = "debian/trixie64"
version = "13.20260519.1"
catalog = ""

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


def write_inventory(tmp_path, text):
    path = tmp_path / "inventory.toml"
    path.write_text(text)
    return load_inventory(path)


def guest_paths(tmp_path):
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
    (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret\n")
    return paths


class GuestRunner(FakeRunner):
    def __init__(self):
        super().__init__(self._handle)

    def _handle(self, args, _input, _cwd):
        if args[:2] == ["docker", "compose"] and "ps" in args:
            return ok("tailscale Up\n")
        return ok()


def test_one_plain_vm_needs_no_admin_or_registry(tmp_path):
    inventory = write_inventory(tmp_path, PLAIN)
    vm = inventory.vm("solo")

    assert inventory.lab.core_vm == ""
    assert inventory.lab.registry_vm == ""
    assert vm.hostname == "lab-solo"
    assert vm.tag == "lab-work"
    text = render_vm_env(inventory, vm)
    assert "STRATVM_PROFILES=\n" in text or text.endswith("STRATVM_PROFILES=\n")
    assert "PERIPHERY_CORE_ADDRESS" not in text
    assert "STRATVM_REGISTRY" not in text
    profile = machine_profile(tmp_path, inventory, vm)
    assert profile["box"] == "debian/trixie64"
    assert profile["box_url"] == ""
    labels = [item["label"] for item in render_tasks(inventory)["tasks"]]
    assert "Create VM solo" in labels
    assert "Mirror Base Box" not in labels
    assert '"actions": []' in actions_text(inventory)


def test_admin_without_registry(tmp_path):
    text = PLAIN.replace("[lab]\n", '[lab]\ncore_vm = "admin"\n')
    text += """
[[vms]]
name = "admin"
role = "hub"
host = "macbook"
order = 5
sync = "copy"
"""
    inventory = write_inventory(tmp_path, text)

    assert inventory.lab.core_vm == "admin"
    assert inventory.lab.registry_vm == ""
    admin = render_vm_env(inventory, inventory.vm("admin"))
    guest = render_vm_env(inventory, inventory.vm("solo"))
    assert "STRATVM_PROFILES=hub,managed" in admin
    assert "STRATVM_PROFILES=managed" in guest
    assert "PERIPHERY_CORE_ADDRESS=ws://lab-admin.labnet-01.ts.net:9120" in guest
    assert "KOMODO_STACK_SERVERS=lab-solo" in admin
    labels = [item["label"] for item in render_tasks(inventory)["tasks"]]
    assert "Create VM admin" in labels
    assert "Create VM solo" not in labels
    assert "stratvm-check-solo" not in actions_text(inventory)
    assert "stratvm-apply-solo" in actions_text(inventory)


def test_backup_procedure_relays_to_the_registry_host():
    payload = json.loads(actions_text(INVENTORY))
    names = {row["name"] for row in payload["procedures"]}
    backup = next(row for row in payload["actions"] if row["name"] == "stratvm-registry-backup")

    assert "stratvm-backup-registry" in names
    assert backup["arguments"]["command"] == "stratvm guest relay macbook registry backup"
    assert "Backup Registry" in [item["label"] for item in render_tasks(INVENTORY)["tasks"]]


def test_registry_without_admin(tmp_path):
    text = PLAIN.replace('default = "debian/trixie64"', 'default = "lab/agent"')
    text = text.replace("[lab]\n", '[lab]\nregistry_vm = "registry"\n')
    text += """
[[vms]]
name = "registry"
role = "store"
host = "macbook"
order = 5
sync = "copy"
"""
    inventory = write_inventory(tmp_path, text)

    assert inventory.lab.core_vm == ""
    guest = render_vm_env(inventory, inventory.vm("solo"))
    registry = render_vm_env(inventory, inventory.vm("registry"))
    assert "STRATVM_PROFILES=\n" in guest or guest.endswith("STRATVM_PROFILES=\n")
    assert "PERIPHERY_CORE_ADDRESS" not in guest
    assert "STRATVM_PROFILES=registry" in registry
    labels = [item["label"] for item in render_tasks(inventory)["tasks"]]
    assert "Create VM solo" in labels
    assert "Create VM registry" in labels
    assert '"actions": []' in actions_text(inventory)


def test_custom_prefix_and_release_flag(tmp_path):
    assert INVENTORY.vm("uat").release is True
    assert INVENTORY.vm("uat-linux").release is False
    text = (
        (FIXTURES / "inventory.toml")
        .read_text()
        .replace('name_prefix = "lab"', 'name_prefix = "acme"')
    )
    inventory = write_inventory(tmp_path, text)

    assert inventory.vm("dev").hostname == "acme-dev"
    assert inventory.vm("dev").tag == "acme-dev"
    assert inventory.lab.registry_host.startswith("acme-registry.")


def test_secrets_outside_the_repo(tmp_path):
    outside = tmp_path / "outside"
    token = outside / "token"
    secrets = outside / "solo"
    text = PLAIN.replace("[registry]\n", f'[registry]\nghcr_token = "{token}"\n')
    text = text.replace("memory = 2048\n", f'memory = 2048\nsecrets_dir = "{secrets}"\n')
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
    assert inventory.lab.token_path(root) == token
    assert "token-value" not in str(profile)


def test_public_catalog_stratvm_box_needs_no_registry(tmp_path):
    text = PLAIN.replace('default = "debian/trixie64"', 'default = "stratvm/agent"').replace(
        'catalog = ""\n',
        'catalog = "https://example.test/boxes"\n',
    )
    inventory = write_inventory(tmp_path, text)

    assert inventory.lab.registry_vm == ""
    assert inventory.vms[0].box == ""
    assert inventory.lab.box == "stratvm/agent"


def test_default_box_uses_boxes_url_when_the_catalog_is_off(tmp_path):
    text = PLAIN.replace(
        'catalog = ""\n',
        'catalog = ""\nurl = "https://example.test/base.json"\n',
    )
    inventory = write_inventory(tmp_path, text)

    profile = machine_profile(tmp_path, inventory, inventory.vm("solo"))

    assert profile["box_url"] == "https://example.test/base.json"


def test_guest_env_without_profiles_starts_no_periphery(tmp_path):
    paths = guest_paths(tmp_path)
    write_file(
        paths.generated / "vm.env",
        "STRATVM_ROLE=dev\n"
        "STRATVM_VM=dev\n"
        "TS_HOSTNAME=lab-dev\n"
        "TS_TAG=lab-dev\n"
        "TS_TAILNET=labnet-01\n"
        "PERIPHERY_CORE_ADDRESS=ws://lab-admin.labnet-01.ts.net:9120\n",
    )
    runner = GuestRunner()

    assert update_guest(paths, runner, attempts=1) == 0
    assert not any(call["args"][-1] == "periphery" for call in runner.calls)


def test_plain_guest_starts_listed_stacks(tmp_path):
    inventory = write_inventory(tmp_path, PLAIN)
    paths = guest_paths(tmp_path)
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")
    hello = stacks / "app"
    hello.mkdir()
    (hello / "compose.yaml").write_text("name: hello\n")
    write_file(paths.generated / "vm.env", render_vm_env(inventory, inventory.vm("solo")))
    runner = GuestRunner()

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
    text = (
        (FIXTURES / "inventory.toml")
        .read_text()
        .replace(
            'catalog = ""\n',
            'catalog = "https://example.test/boxes"\n',
        )
    )
    inventory = write_inventory(tmp_path, text)
    dev = inventory.vm("dev")

    profile = machine_profile(tmp_path, inventory, dev)
    registry = machine_profile(tmp_path, inventory, inventory.vm("registry"))
    assert profile["box_url"] == "https://example.test/boxes/lab/agent.json"
    assert registry["box_url"] == "https://example.test/boxes/debian/trixie64.json"
    assert resolved_catalog_url(inventory, dev, probe=lambda _url: 200) == (
        "https://example.test/boxes/lab/agent.json"
    )
    assert resolved_catalog_url(inventory, dev, probe=lambda _url: 0) == (
        f"{inventory.lab.boxes_url}/lab/agent/catalog.json"
    )
    fallback = machine_profile(tmp_path, inventory, dev, probe=lambda _url: 0)
    assert fallback["box_url"] == f"{inventory.lab.boxes_url}/lab/agent/catalog.json"


def test_starter_is_minimal(tmp_path):
    assert init_lab(tmp_path).read_text() == (
        "# Tailscale hostname is stratvm-dev. The tag is tag:stratvm-dev.\n"
        "schema_version = 0\n\n"
        '[lab]\ntitle = "stratvm"\n\n'
        '[tailscale]\ntailnet = "replace-with-tailnet"\n\n'
        '[[vms]]\nname = "dev"\n'
    )


def test_init_refuses_to_overwrite(tmp_path):
    path = init_lab(tmp_path, platform="darwin")
    inventory = load_inventory(path)

    assert path.is_file()
    assert len(inventory.vms) == 1
    assert inventory.lab.core_vm == ""
    assert inventory.lab.box == "debian/trixie64"
    catalog = inventory.lab.public_catalog_url(inventory.lab.box)
    assert catalog.endswith("/boxes/debian/trixie64.json")
    assert "[[python]]" not in path.read_text()
    with pytest.raises(StratvmError, match="already exists"):
        init_lab(tmp_path, platform="darwin")


def test_render_writes_profiles_and_vagrantfiles(tmp_path):
    vm = tmp_path / "vm"
    vm.mkdir()
    (vm / "inventory.toml").write_text((FIXTURES / "inventory.toml").read_text())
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
    inventory = write_inventory(tmp_path, PLAIN.replace("[lab]\n", '[lab]\ncore_vm = "solo"\n'))

    env = render_vm_env(inventory, inventory.vm("solo"))

    assert "STRATVM_PROFILES=hub,managed" in env
    assert "KOMODO_STACK_SERVERS=lab-solo" in env


def test_core_and_registry_still_use_the_core_as_the_stack_server(tmp_path):
    inventory = write_inventory(
        tmp_path,
        """
schema_version = 0

[lab]
core_vm = "admin"
registry_vm = "registry"

[tailscale]
tailnet = "labnet-01"
name_prefix = "lab"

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


def test_inventory_parses_image_source_and_image_ref(tmp_path):
    hello = next(item for item in INVENTORY.images if item.name == "app")

    assert INVENTORY.lab.image_source == "registry"
    assert hello.ghcr == "ghcr.io/example/app"
    assert INVENTORY.lab.image_ref(hello) == f"{INVENTORY.lab.registry_host}/lab/app:latest"
    copy_tree(tmp_path)
    switch_to_public(tmp_path)
    ghcr = load_inventory(tmp_path / "vm" / "inventory.toml")
    hello = next(item for item in ghcr.images if item.name == "app")
    assert ghcr.lab.image_source == "public"
    assert ghcr.lab.image_ref(hello) == "ghcr.io/example/app:latest"
    text = render_vm_env(ghcr, ghcr.vm("dev"))
    assert "STRATVM_IMAGE_APP=ghcr.io/example/app:latest" in text
