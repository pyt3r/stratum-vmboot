import struct
from pathlib import Path

import pytest
from helpers import (
    INVENTORY,
    FakeVagrant,
    argv,
    edit_inventory,
    fail,
    ok,
    registry_lines,
    write_file,
)
from stratvm.errors import StratvmError
from stratvm.host.bundle import host_bundle, installed
from stratvm.host.ops import Lab, ordered

MACBOOK = ("admin", "registry", "dev", "uat")
TAILNET = INVENTORY.lab.tailnet
REGISTRY_URL = INVENTORY.lab.registry_url


def write_pat(root, text="token\n"):
    return write_file(Path(root) / "secrets" / "ghcr-token", text)


def installed_boxes(*names):
    return "".join(f"{name} (libvirt, 0.1.20261129214510)\n" for name in names)


def box_home(tmp_path, monkeypatch, box):
    vagrant_home = tmp_path / "vagrant-home"
    box_dir = vagrant_home / "boxes" / box.replace("/", "-VAGRANTSLASH-")
    box_dir.mkdir(parents=True)
    (box_dir / "metadata_url").write_text("https://example.invalid/old.json")
    monkeypatch.setenv("VAGRANT_HOME", str(vagrant_home))
    return box_dir


def write_linked_box(path, backing):
    name = str(backing).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack(">4sIQI", b"QFI\xfb", 3, 20, len(name)) + name)


def linked_box(root, name="uat"):
    return (
        Path(root)
        / "vm"
        / "machines"
        / name
        / ".vagrant"
        / "machines"
        / "default"
        / "qemu"
        / "vq_test"
        / "linked-box.img"
    )


def on_tailnet(lab, text="lab-admin active\n"):
    lab.runner.on("tailscale", text)
    return lab


def watch(lab, callback):
    original = lab.runner.run

    def run(args, *, input=None, cwd=None, env=None, check=False, stream=False):
        callback(list(args), cwd)
        return original(args, input=input, cwd=cwd, env=env, check=check, stream=stream)

    lab.runner.run = run


def ssh_commands(lab):
    return lab.runner.ssh()


def test_order_starts_with_admin_and_stops_with_admin():
    create = [vm.name for vm in ordered(INVENTORY, INVENTORY.group("macbook"), "create")]
    stop = [vm.name for vm in ordered(INVENTORY, INVENTORY.group("macbook"), "stop")]

    assert create == ["admin", "registry", "dev", "uat"]
    assert stop == ["uat", "dev", "registry", "admin"]


def test_create_group_brings_admin_up_before_the_others(make_lab):
    lab = make_lab()

    lab.create_group("macbook")

    assert lab.runner.machines("up") == ["admin", "registry", "dev", "uat"]
    assert lab.runner.machines("rsync") == ["admin", "registry", "uat"]
    syncs = lab.runner.find("sync-stacks")
    assert len(syncs) == 1
    assert "--server" not in argv(syncs[0])


def test_restart_stops_then_starts_and_waits_for_periphery(make_lab):
    slept = []
    lab = make_lab({"uat": "running"}, sleep=slept.append)

    assert lab.restart("uat") == 0

    order = [
        lab.runner.index(step) for step in ("halt", "vagrant up", "docker restart", "docker ps")
    ]
    assert order == sorted(order)
    assert slept == [5]


def test_restart_skips_periphery_on_admin(make_lab):
    lab = make_lab({"admin": "running"})

    assert lab.restart("admin") == 0

    assert lab.runner.machines("halt") == ["admin"]
    assert lab.runner.machines("up") == ["admin"]
    assert not any("docker restart" in command for command in ssh_commands(lab))


def test_restart_group_stops_in_reverse_and_starts_forward(make_lab):
    slept = []
    lab = make_lab({name: "running" for name in MACBOOK}, sleep=slept.append)

    assert lab.restart_group("macbook") == 0

    assert lab.runner.machines("halt") == ["uat", "dev", "registry", "admin"]
    assert lab.runner.machines("up") == ["admin", "registry", "dev", "uat"]
    restarts = [
        Path(call["cwd"]).name for call in lab.runner.calls if "docker restart" in argv(call)
    ]
    waits = [
        Path(call["cwd"]).name for call in lab.runner.calls if "docker ps --filter" in argv(call)
    ]
    assert restarts == ["registry", "dev", "uat"]
    assert waits == ["registry", "dev", "uat"]
    assert slept == [5]


def test_restart_group_relays_to_the_desktop(make_lab):
    lab = on_tailnet(make_lab())

    assert lab.restart_group("desktop") == 0

    remote = lab.runner.find("ssh desktop")
    assert len(remote) == 1
    assert "restart --group desktop" in remote[0]["args"][-1]
    assert "--key-stdin" not in remote[0]["args"][-1]


def test_start_group_starts_forward_then_restarts_periphery(make_lab):
    slept = []
    lab = make_lab({name: "poweroff" for name in MACBOOK}, sleep=slept.append)

    assert lab.start_group("macbook") == 0

    assert lab.runner.machines("up") == ["admin", "registry", "dev", "uat"]
    restarts = [
        Path(call["cwd"]).name for call in lab.runner.calls if "docker restart" in argv(call)
    ]
    assert restarts == ["registry", "dev", "uat"]
    assert slept == [5]


def test_start_group_relays_to_the_desktop_without_a_key(make_lab):
    lab = on_tailnet(make_lab())

    assert lab.start_group("desktop") == 0

    remote = lab.runner.find("ssh desktop")
    assert len(remote) == 1
    assert "start --group desktop" in remote[0]["args"][-1]
    assert "--key-stdin" not in remote[0]["args"][-1]


def test_stop_group_halts_admin_last(make_lab):
    lab = make_lab(default="running")

    lab.stop_group("macbook")

    assert lab.runner.machines("halt") == ["uat", "dev", "registry", "admin"]


def test_delete_group_destroys_admin_last(make_lab):
    lab = make_lab(default="running")

    lab.delete_group("macbook")

    assert lab.runner.machines("destroy") == ["uat", "dev", "registry", "admin"]


def test_update_group_creates_or_updates_then_syncs_stacks(make_lab):
    lab = make_lab({name: "running" for name in MACBOOK})

    assert lab.update_group("macbook") == 0

    assert lab.runner.machines("up")[0] == "admin"
    assert "dev" in lab.runner.machines("up")
    assert lab.runner.find("sync-stacks")


def test_pull_images_runs_the_guest_command(make_lab):
    lab = make_lab({"dev": "running"})

    assert lab.pull_images("dev") == 0

    assert ssh_commands(lab) == ["sudo stratvm guest pull-images"]


def test_update_containers_group_runs_admin_first(make_lab):
    lab = make_lab(default="running")

    lab.update_containers_group("macbook")

    names = [
        Path(call["cwd"]).name
        for call in lab.runner.calls
        if "guest update-containers" in argv(call)
    ]
    assert names == ["admin", "registry", "dev", "uat"]


def test_pull_images_group_relays_without_a_key(make_lab):
    lab = on_tailnet(make_lab())

    lab.pull_images_group("desktop")

    remote = lab.runner.find("ssh desktop")
    assert len(remote) == 1
    assert "pull-images --group desktop" in remote[0]["args"][-1]
    assert "--key-stdin" not in remote[0]["args"][-1]


@pytest.mark.parametrize(
    ("state", "message"),
    [
        ("not_created", "does not exist"),
        ("poweroff", "is not running"),
    ],
    ids=["missing", "stopped"],
)
def test_pull_images_refuses_a_guest_that_is_not_running(make_lab, state, message):
    lab = make_lab({"dev": state})

    with pytest.raises(StratvmError, match=message):
        lab.pull_images("dev")


def test_pull_images_reports_a_guest_failure(make_lab):
    lab = make_lab({"dev": "running"})
    lab.runner.on("guest pull-images", fail("pull failed"))

    with pytest.raises(StratvmError, match="pull failed"):
        lab.pull_images("dev")


def test_desktop_group_relays_the_key_and_checks_the_tailnet(lab_root, make_lab):
    write_file(
        lab_root / "secrets" / "vms" / "admin" / "komodo.env",
        "KOMODO_ONBOARDING_KEY=relay-key\n",
    )
    lab = on_tailnet(make_lab(default="running"))

    lab.create_group("desktop")

    remote = lab.runner.find("ssh desktop")
    assert len(remote) == 1
    assert "create --group desktop --key-stdin" in remote[0]["args"][-1]
    assert remote[0]["input"] == "relay-key\n"
    assert lab.runner.find("tailscale")


def test_desktop_group_refuses_when_admin_is_off_the_tailnet(make_lab):
    lab = make_lab()
    lab.runner.on("tailscale", "no peers\n")

    with pytest.raises(StratvmError, match="not on the tailnet"):
        lab.start_group("desktop")


def test_update_refuses_a_missing_vm(make_lab):
    lab = make_lab()

    with pytest.raises(StratvmError, match="does not exist"):
        lab.update("dev")

    assert lab.tailnet.calls == []


def test_start_refuses_a_missing_vm(make_lab):
    lab = make_lab()

    with pytest.raises(StratvmError, match="does not exist"):
        lab.start("uat")


def test_open_argv_uses_vagrant_locally_and_ssh_for_the_desktop(make_lab):
    lab = make_lab()

    assert lab.open_argv("dev")[:2] == ["vagrant", "ssh"]
    remote = lab.open_argv("uat-linux")
    assert remote[:3] == ["ssh", "-t", "desktop"]
    assert "vagrant ssh" in remote[-1]


def test_open_changes_into_the_local_machine_then_execs(lab_root, make_lab, monkeypatch):
    lab = make_lab()
    seen = {}
    monkeypatch.setattr("os.chdir", lambda path: seen.setdefault("cwd", path))
    monkeypatch.setattr("os.execvp", lambda file, args: seen.update(file=file, args=args))

    lab.open("dev")

    assert Path(seen["cwd"]) == lab_root / "vm" / "machines" / "dev"
    assert seen["file"] == "vagrant"
    assert seen["args"][:2] == ["vagrant", "ssh"]


def test_open_execs_ssh_for_a_desktop_vm_without_changing_directory(make_lab, monkeypatch):
    lab = make_lab()
    seen = {}
    monkeypatch.setattr("os.chdir", lambda path: seen.setdefault("cwd", path))
    monkeypatch.setattr("os.execvp", lambda file, args: seen.update(file=file, args=args))

    lab.open("uat-linux")

    assert "cwd" not in seen
    assert seen["file"] == "ssh"
    assert seen["args"][:3] == ["ssh", "-t", "desktop"]


def test_create_streams_vagrant_up_rsync_and_provision(make_lab):
    lab = make_lab({"admin": "running"})

    assert lab.create("uat") == 0

    streamed = [
        (call["args"][1], call["stream"])
        for call in lab.runner.calls
        if call["args"][0] == "vagrant" and call["cwd"] and Path(call["cwd"]).name == "uat"
    ]
    assert ("up", True) in streamed
    assert ("rsync", True) in streamed
    assert ("provision", True) in streamed
    assert ("upload", True) in streamed
    provisions = [
        call["args"][3] for call in lab.runner.calls if call["args"][:2] == ["vagrant", "provision"]
    ]
    assert provisions == ["bootstrap", "stratvm"]


def test_create_records_the_installed_cli(lab_root, make_lab):
    lab = make_lab({"admin": "running"})

    assert lab.create("uat") == 0

    assert installed(lab_root / "vm" / "machines" / "uat") == host_bundle().identity()
    sync = lab.runner.find("sync-stacks")
    assert len(sync) == 1
    assert "--server lab-uat" in argv(sync[0])


def test_delete_streams_destroy(make_lab):
    lab = make_lab({"uat": "poweroff"})

    assert lab.delete("uat") == 0

    delete = [call for call in lab.runner.calls if call["args"][0] == "vagrant"]
    assert [(call["args"][1], call["stream"]) for call in delete] == [
        ("status", False),
        ("destroy", True),
    ]


def test_delete_forgets_the_installed_cli(lab_root, make_lab):
    lab = make_lab({"admin": "running"})
    lab.create("uat")
    machine = lab_root / "vm" / "machines" / "uat"
    assert installed(machine)["digest"]

    assert lab.delete("uat") == 0

    assert installed(machine)["digest"] == ""


def test_delete_removes_a_tailscale_node_when_the_guest_is_gone(make_lab, capsys):
    lab = make_lab()

    assert lab.delete("uat") == 0

    assert lab.tailnet.calls == [{"vm": "uat", "tailnet": TAILNET, "drop_connected": True}]
    assert lab.runner.machines("destroy") == []
    assert "does not exist" in capsys.readouterr().out


def test_delete_destroys_the_guest_before_its_tailscale_node(make_lab):
    lab = make_lab({"uat": "poweroff"})
    order = []
    real_cleanup = lab.tailnet.cleanup

    def cleanup(*args, **kwargs):
        order.append(("tailnet", kwargs["drop_connected"]))
        return real_cleanup(*args, **kwargs)

    def destroyed(args, _cwd):
        if args[:2] == ["vagrant", "destroy"]:
            order.append("destroy")

    lab.tailnet.cleanup = cleanup
    watch(lab, destroyed)

    assert lab.delete("uat") == 0

    assert order == ["destroy", ("tailnet", True)]


def test_create_refuses_an_existing_guest(make_lab):
    lab = make_lab({"uat": "poweroff", "admin": "running"})

    with pytest.raises(StratvmError, match="already exists") as caught:
        lab.create("uat")

    assert "stratvm update uat" in str(caught.value)
    assert "stratvm apply" in str(caught.value)
    assert lab.runner.machines("destroy") == []
    assert lab.runner.machines("up") == []


def test_create_joins_a_missing_guest(make_lab):
    lab = make_lab({"admin": "running"})
    order = []
    real_cleanup = lab.tailnet.cleanup

    def cleanup(*args, **kwargs):
        order.append(("tailnet", kwargs["drop_connected"]))
        return real_cleanup(*args, **kwargs)

    def created(args, cwd):
        if args[:2] == ["vagrant", "up"] and Path(cwd).name == "uat":
            order.append("up")
        elif args[:2] == ["vagrant", "provision"]:
            order.append(args[3])

    lab.tailnet.cleanup = cleanup
    watch(lab, created)

    assert lab.create("uat") == 0

    assert order == [("tailnet", True), "up", "bootstrap", "stratvm", ("tailnet", False)]
    assert lab.tailnet.calls[0]["tailnet"] == TAILNET
    sync = lab.runner.find("sync-stacks")
    assert len(sync) == 1
    assert "--server lab-uat" in argv(sync[0])


def test_create_stages_the_admin_onboarding_key(lab_root, make_lab):
    write_file(
        lab_root / "secrets" / "vms" / "admin" / "komodo.env",
        "KOMODO_ONBOARDING_KEY=guest-key\n",
    )
    lab = make_lab({"admin": "running"})

    assert lab.create("uat") == 0

    staged = [
        call
        for call in lab.runner.calls
        if "komodo-onboarding-key" in argv(call) and "return" not in argv(call)
    ]
    assert staged[0]["input"] == "guest-key\n"
    assert any("chmod 600 /run/komodo-onboarding-key" in argv(call) for call in lab.runner.calls)


def test_create_saves_the_admin_onboarding_key(lab_root, make_lab):
    lab = make_lab()
    lab.runner.on("komodo-onboarding-key.return", "saved-key\n")

    assert lab.create("admin") == 0

    path = lab_root / "secrets" / "vms" / "admin" / "komodo.env"
    assert "KOMODO_ONBOARDING_KEY=saved-key" in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600


def test_create_updates_an_installed_unpinned_stratvm_box_before_up(
    lab_root, make_lab, tmp_path, monkeypatch
):
    box_dir = box_home(tmp_path, monkeypatch, "lab/agent")
    runner = FakeVagrant(boxes=installed_boxes("lab/agent", "debian/trixie64"))
    lab = make_lab(runner=runner)

    assert lab.create("uat") == 0

    update = lab.runner.index("vagrant box update")
    up = lab.runner.index("vagrant up")
    assert update < up
    assert lab.runner.calls[update]["args"] == [
        "vagrant",
        "box",
        "update",
        "--box",
        "lab/agent",
        "--provider",
        "libvirt",
    ]
    assert Path(lab.runner.calls[update]["cwd"]) == lab_root / "vm" / "machines" / "uat"
    catalog = f"{REGISTRY_URL}/boxes/lab/agent/catalog.json"
    assert (box_dir / "metadata_url").read_text() == catalog


def test_create_leaves_a_pinned_box_installed(lab_root, make_lab, tmp_path, monkeypatch):
    box_home(tmp_path, monkeypatch, "debian/trixie64")
    agent = tmp_path / "vagrant-home" / "boxes" / "lab-VAGRANTSLASH-agent"
    agent.mkdir(parents=True)
    (agent / "metadata_url").write_text("https://example.invalid/old.json")
    runner = FakeVagrant(boxes=installed_boxes("lab/agent", "debian/trixie64"))
    lab = make_lab(runner=runner)

    assert lab.create("admin") == 0

    assert not lab.runner.find("vagrant box update")


def test_create_skips_box_update_when_the_box_is_not_installed(make_lab):
    lab = make_lab()

    assert lab.create("uat") == 0

    assert lab.runner.machines("up") == ["uat"]
    assert not lab.runner.find("vagrant box update")


@pytest.mark.parametrize("action", ["start", "update", "restart"])
def test_missing_backing_file_is_refused_before_up(lab_root, make_lab, action):
    missing = lab_root / "gone" / "box.img"
    image = linked_box(lab_root)
    write_linked_box(image, missing)
    lab = make_lab({"uat": "poweroff"})

    with pytest.raises(StratvmError, match=r"box\.img") as caught:
        getattr(lab, action)("uat")

    assert "Run stratvm create uat." in str(caught.value)
    assert image.is_file()
    assert lab.runner.machines("up") == []
    assert lab.runner.machines("destroy") == []


def test_start_boots_when_the_backing_file_is_present(lab_root, make_lab):
    backing = lab_root / "box.img"
    backing.write_bytes(b"base")
    write_linked_box(linked_box(lab_root), backing)
    lab = make_lab({"uat": "poweroff"})

    assert lab.start("uat") == 0

    assert lab.runner.machines("up") == ["uat"]


def test_update_reclaims_the_hostname_and_syncs_that_server(make_lab):
    lab = make_lab({"dev": "poweroff", "admin": "running"})

    assert lab.update("dev") == 0

    assert lab.tailnet.calls == [{"vm": "dev", "tailnet": TAILNET, "drop_connected": False}]
    assert lab.runner.machines("destroy") == []
    sync = lab.runner.find("sync-stacks")
    assert len(sync) == 1
    assert "--server lab-dev" in argv(sync[0])


def test_update_copies_the_inventory_onto_admin(lab_root, make_lab):
    lab = make_lab({"admin": "running"})

    assert lab.update("admin") == 0

    installed_inventory = [
        call
        for call in lab.runner.calls
        if call["args"][:3] == ["vagrant", "ssh", "-c"] and "inventory.toml" in call["args"][3]
    ]
    assert len(installed_inventory) == 1
    assert installed_inventory[0]["input"] == (lab_root / "vm" / "inventory.toml").read_text()
    assert lab.runner.index("vagrant rsync") < lab.runner.calls.index(installed_inventory[0])


def test_update_uploads_the_ghcr_token(lab_root, make_lab):
    pat = write_pat(lab_root)
    lab = make_lab({"registry": "running"})

    assert lab.update("registry") == 0

    uploads = [call for call in lab.runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert len(uploads) == 2
    assert uploads[0]["args"][2:] == [str(pat), "/tmp/lab-ghcr-token"]
    assert ssh_commands(lab)[0].startswith("sudo install -m 600")
    assert "/opt/lab-ghcr-token" in ssh_commands(lab)[0]


def test_update_skips_a_placeholder_ghcr_token(lab_root, make_lab):
    write_pat(lab_root, "replace-with-github-token\n")
    lab = make_lab({"registry": "running"})

    assert lab.update("registry") == 0

    uploads = [call for call in lab.runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert [call["args"][3] for call in uploads] == [f"/tmp/stratvm-{host_bundle().digest}.tar"]


@pytest.mark.parametrize("name", ["admin", "dev"])
def test_update_uploads_the_ghcr_token_to_admin_and_dev(lab_root, make_lab, name):
    pat = write_pat(lab_root)
    lab = make_lab({"admin": "running", "dev": "running", "registry": "running"})

    assert lab.update(name) == 0

    uploads = [call for call in lab.runner.calls if call["args"][:2] == ["vagrant", "upload"]]
    assert uploads[0]["args"][2:] == [str(pat), "/tmp/lab-ghcr-token"]


def test_update_reports_a_failed_token_install(lab_root, make_lab):
    write_pat(lab_root)
    lab = make_lab({"registry": "running"})
    lab.runner.on("sudo install -m 600", fail("denied"))

    with pytest.raises(StratvmError, match="Could not install the GHCR token"):
        lab.update("registry")


def test_update_refuses_a_missing_admin_inventory(lab_root, make_lab):
    lab = make_lab({"admin": "running"})
    (lab_root / "vm" / "inventory.toml").unlink()

    with pytest.raises(StratvmError, match="Missing"):
        lab.update("admin")


def test_update_containers_does_not_prepare_the_image_on_the_host(make_lab):
    lab = make_lab({"registry": "running"})

    assert lab.update_containers("registry") == 0

    assert ssh_commands(lab) == ["sudo stratvm guest update-containers"]


def test_create_uploads_the_token_before_bootstrap(lab_root, make_lab):
    write_pat(lab_root)
    lab = make_lab()
    order = []

    def created(args, _cwd):
        if args[:2] == ["vagrant", "upload"]:
            order.append("upload")
        elif args[:3] == ["vagrant", "provision", "--provision-with"]:
            order.append(args[3])
        elif args[:2] == ["vagrant", "up"]:
            order.append(tuple(args))

    watch(lab, created)

    assert lab.create("registry") == 0

    assert order.index("upload") < order.index("bootstrap")
    assert ("vagrant", "up", "--no-provision") in order


def test_registry_create_does_not_sync_stacks(make_lab):
    lab = make_lab()

    assert lab.create("registry") == 0

    assert [call["drop_connected"] for call in lab.tailnet.calls] == [True, False]
    assert not lab.runner.find("sync-stacks")


def test_remote_create_syncs_stacks_on_this_machine(make_lab):
    lab = on_tailnet(make_lab({"admin": "running"}))

    assert lab.create("uat-linux") == 0

    assert lab.tailnet.calls == []
    remote = lab.runner.find("ssh desktop")
    assert "create uat-linux" in remote[0]["args"][-1]
    sync = lab.runner.find("sync-stacks")
    assert len(sync) == 1
    assert "--server lab-uat-linux" in argv(sync[0])


def test_remote_update_relays_to_the_desktop(make_lab):
    lab = on_tailnet(make_lab())

    assert lab.update("uat-linux") == 0

    remote = lab.runner.find("ssh desktop")
    assert "update uat-linux" in remote[0]["args"][-1]


def test_remote_restart_relays_to_the_desktop(make_lab):
    lab = on_tailnet(make_lab())

    assert lab.restart("uat-linux") == 0

    remote = lab.runner.find("ssh desktop")
    assert "restart uat-linux" in remote[0]["args"][-1]


def test_remote_command_failure_is_reported(make_lab):
    lab = on_tailnet(make_lab())
    lab.runner.on("ssh desktop", fail("desktop down"))

    with pytest.raises(StratvmError, match="desktop down"):
        lab.start("uat-linux")


def test_registry_start_starts_exited_containers_then_waits(make_lab):
    polls = {"n": 0}

    def http(_url):
        polls["n"] += 1
        return 200 if polls["n"] > 1 else 0

    slept = []
    lab = make_lab({"registry": "running"}, sleep=slept.append, http=http)
    lab.runner.on("docker ps -a", registry_lines(exited=True))

    assert lab.start("registry") == 0

    started = lab.runner.find("docker start")
    assert started and "lab-boxes-1" in argv(started[0])
    assert "lab-images-1" in argv(started[0])
    assert slept == [2]
    assert lab.runner.machines("up") == []


def test_registry_start_fails_when_a_container_is_missing(make_lab):
    lab = make_lab({"registry": "running"})
    lab.runner.on("docker ps -a", registry_lines(missing={"lab-pypi-1"}))

    with pytest.raises(StratvmError, match="Run stratvm-update-and-wait-registry"):
        lab.start("registry")


def test_registry_start_fails_when_containers_cannot_start(make_lab):
    lab = make_lab({"registry": "running"}, sleep=lambda _seconds: None)
    lab.runner.on("docker ps -a", registry_lines(exited=True))
    lab.runner.on("docker start", fail("cannot start"))

    with pytest.raises(StratvmError, match="cannot start"):
        lab.start("registry")


def test_registry_start_fails_when_the_registry_never_answers(make_lab):
    lab = make_lab({"registry": "running"}, sleep=lambda _seconds: None, http=lambda _url: 0)

    with pytest.raises(StratvmError, match="The registry did not answer"):
        lab.start("registry")


def test_registry_start_fails_when_containers_cannot_be_listed(make_lab):
    lab = make_lab({"registry": "running"}, sleep=lambda _seconds: None)
    lab.runner.on("docker ps -a", fail("docker down"))

    with pytest.raises(StratvmError, match="docker down"):
        lab.start("registry")


def test_apply_creates_missing_vms_and_updates_running_ones(make_lab, monkeypatch, capsys):
    created = []
    updated = []
    monkeypatch.setattr(Lab, "create", lambda self, name, **_kwargs: created.append(name) or 0)
    monkeypatch.setattr(Lab, "update", lambda self, name, **_kwargs: updated.append(name) or 0)
    lab = make_lab({"admin": "running", "uat": "poweroff"})

    assert lab.apply() == 0

    assert created == ["registry", "dev"]
    assert updated == ["admin"]
    assert "uat is poweroff, so apply left it stopped." in capsys.readouterr().out
    created.clear()
    updated.clear()
    assert lab.apply("macbook") == 0
    assert created == ["registry", "dev"]
    assert updated == ["admin"]


def test_start_reports_already_running(make_lab, capsys):
    lab = make_lab({"uat": "running"})

    assert lab.start("uat") == 0

    assert "already running" in capsys.readouterr().out
    assert lab.runner.machines("up") == []


def test_stop_halts_once_then_reports_already_stopped(make_lab, capsys):
    lab = make_lab({"uat": "running"})

    assert lab.stop("uat") == 0
    assert lab.stop("uat") == 0

    assert "already stopped" in capsys.readouterr().out
    assert lab.runner.machines("halt") == ["uat"]


def test_restart_fails_when_periphery_never_reports_up(make_lab):
    lab = make_lab({"uat": "running"}, sleep=lambda _seconds: None)
    lab.runner.on("docker ps --filter", ok("Exited (1)\n"))

    with pytest.raises(StratvmError, match="Periphery on uat did not report Up"):
        lab.restart("uat")


def test_sync_stacks_reports_a_guest_failure(make_lab):
    lab = make_lab({"admin": "running"})
    lab.runner.on("sync-stacks", fail("komodo down"))

    with pytest.raises(StratvmError, match="komodo down"):
        lab.sync_stacks()


def test_create_reports_a_failed_onboarding_stage(lab_root, make_lab):
    write_file(
        lab_root / "secrets" / "vms" / "admin" / "komodo.env",
        "KOMODO_ONBOARDING_KEY=guest-key\n",
    )
    lab = make_lab({"admin": "running"})
    lab.runner.on("tee /run/komodo-onboarding-key", fail("no space"))

    with pytest.raises(StratvmError, match="Could not stage the onboarding key"):
        lab.create("uat")


def test_unknown_group_is_refused(make_lab):
    lab = make_lab()

    with pytest.raises(StratvmError, match="Unknown host group"):
        lab.start_group("nope")


def test_remote_open_requires_ssh_and_repo(lab_root, make_lab):
    edit_inventory(lab_root, 'repo = "/home/lab/Projects/lab"\n', "")
    lab = make_lab()

    with pytest.raises(StratvmError, match="hosts.desktop.ssh and hosts.desktop.repo"):
        lab.open_argv("uat-linux")


def test_registry_returns_the_running_guest(lab_root, make_lab):
    lab = make_lab({"registry": "running"})

    vg = lab.registry()

    assert vg.directory == str(lab_root / "vm" / "machines" / "registry")


def test_registry_refuses_a_stopped_guest(make_lab):
    lab = make_lab({"registry": "poweroff"})

    with pytest.raises(StratvmError, match="registry is not running"):
        lab.registry()


def test_registry_refuses_a_guest_on_another_machine(make_lab):
    lab = make_lab(platform="linux")

    with pytest.raises(StratvmError, match="registry is not on this machine"):
        lab.registry()


def test_apply_skips_vms_that_live_on_another_host(make_lab, capsys):
    lab = make_lab()

    assert lab.apply("desktop") == 0

    assert "uat-linux is not on this machine." in capsys.readouterr().out
    assert lab.runner.machines("up") == []


def test_stop_group_relays_to_the_desktop(make_lab):
    lab = on_tailnet(make_lab())

    assert lab.stop_group("desktop") == 0

    remote = lab.runner.find("ssh desktop")
    assert "stop --group desktop" in remote[0]["args"][-1]


def test_remote_pull_images_relays_to_the_desktop(make_lab):
    lab = on_tailnet(make_lab())

    assert lab.pull_images("uat-linux") == 0

    remote = lab.runner.find("ssh desktop")
    assert "pull-images uat-linux" in remote[0]["args"][-1]


def test_sync_stacks_can_redeploy(make_lab):
    lab = make_lab({"admin": "running"})

    assert lab.sync_stacks(redeploy=True) == 0

    assert any("sync-stacks --redeploy" in command for command in lab.runner.ssh("admin"))


def test_update_reports_a_failed_inventory_install(make_lab):
    lab = make_lab({"admin": "running"})
    lab.runner.on("inventory.toml", fail("tee failed"))

    with pytest.raises(StratvmError, match="tee failed"):
        lab.update("admin")


def test_start_resolves_a_relative_backing_file(lab_root, make_lab):
    image = linked_box(lab_root)
    write_linked_box(image, "box.img")
    lab = make_lab({"uat": "poweroff"})

    with pytest.raises(StratvmError, match="backing file"):
        lab.start("uat")

    (image.parent / "box.img").write_bytes(b"base")
    assert lab.start("uat") == 0
    assert lab.runner.machines("up") == ["uat"]
