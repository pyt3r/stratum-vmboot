import json
from pathlib import Path

import pytest
from helpers import edit_inventory, fail, ok, write_file
from stratvm.errors import StratvmError
from stratvm.host.bundle import host_bundle, record_install


def test_box_status_prints_this_hosts_vms(lab_root, make_lab, capsys):
    meta = (
        lab_root
        / "vm"
        / "machines"
        / "uat"
        / ".vagrant"
        / "machines"
        / "default"
        / "qemu"
        / "box_meta"
    )
    meta.parent.mkdir(parents=True)
    meta.write_text('{"name":"lab/agent","version":"0.1.20261129214510","provider":"libvirt"}\n')
    lab = make_lab({"dev": "poweroff"}, default="running")
    record_install(lab_root / "vm" / "machines" / "uat", host_bundle())

    assert lab.box_status() == 0

    payload = json.loads(capsys.readouterr().out)
    by_name = {row["name"]: row for row in payload["vms"]}
    assert "uat-linux" not in by_name
    assert by_name["uat"]["box"] == "lab/agent"
    assert by_name["uat"]["version"] == "0.1.20261129214510"
    assert by_name["uat"]["state"] == "running"
    assert by_name["dev"]["state"] == "poweroff"
    assert by_name["dev"]["version"] == ""
    assert payload["cli"] == host_bundle().identity()
    assert by_name["uat"]["cli"] == payload["cli"]
    assert by_name["dev"]["cli"] == {"version": "", "digest": ""}


def test_box_status_hides_the_cli_of_a_missing_guest(lab_root, make_lab, capsys):
    lab = make_lab({"uat": "running"}, default="not_created")
    record_install(lab_root / "vm" / "machines" / "dev", host_bundle())
    record_install(lab_root / "vm" / "machines" / "uat", host_bundle())

    assert lab.box_status() == 0

    payload = json.loads(capsys.readouterr().out)
    by_name = {row["name"]: row for row in payload["vms"]}
    assert by_name["dev"]["cli"] == {"version": "", "digest": ""}
    assert by_name["uat"]["cli"] == host_bundle().identity()


def test_box_status_refuses_a_machine_that_is_not_an_inventory_host(make_lab):
    lab = make_lab(platform="win32")

    with pytest.raises(StratvmError, match="not an inventory host"):
        lab.box_status()


def test_host_artifacts_starts_the_registry_then_asks_admin(make_lab, capsys):
    lab = make_lab(default="running")
    lab.runner.on("guest artifacts", "VM  KIND\n")

    assert lab.artifacts("uat") == 0

    assert "sudo stratvm guest artifacts --vm uat" in lab.runner.ssh()
    assert "VM  KIND" in capsys.readouterr().out


def test_host_artifacts_reports_a_guest_failure(make_lab):
    lab = make_lab(default="running")
    lab.runner.on("guest artifacts", fail("no report"))

    with pytest.raises(StratvmError, match="no report"):
        lab.artifacts("uat")


def test_artifacts_from_the_desktop_captures_the_admin_host_output(lab_root, make_lab, capsys):
    edit_inventory(
        lab_root, 'ssh = "lab@lab-mac"\n', 'ssh = "lab@lab-mac"\nrepo = "/Users/lab/lab"\n'
    )
    lab = make_lab(platform="linux")
    lab.runner.on("ssh lab@lab-mac", "VM  KIND")

    assert lab.artifacts("uat") == 0

    remote = lab.runner.find("ssh lab@lab-mac")
    assert len(remote) == 1
    assert "artifacts uat" in remote[0]["args"][-1]
    out = capsys.readouterr().out
    assert "Running artifacts uat on macbook." in out
    assert "VM  KIND\n" in out


def test_artifacts_from_the_desktop_reports_a_remote_failure(lab_root, make_lab):
    edit_inventory(
        lab_root, 'ssh = "lab@lab-mac"\n', 'ssh = "lab@lab-mac"\nrepo = "/Users/lab/lab"\n'
    )
    lab = make_lab(platform="linux")
    lab.runner.on("ssh lab@lab-mac", fail("admin down"))

    with pytest.raises(StratvmError, match="admin down"):
        lab.artifacts()


def test_status_prints_vms_tailscale_and_apps_without_secrets(
    lab_root, make_lab, capsys, monkeypatch
):
    write_file(
        lab_root / "secrets" / "vms" / "dev" / "tailscale.env",
        "TS_AUTHKEY=tskey-client-secret-value\n",
    )
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")
    lab = make_lab({"admin": "running", "dev": "running", "uat": "poweroff"})

    def apps(args, _input, cwd):
        if Path(cwd).name not in {"admin", "dev"}:
            return fail("ssh failed")
        if Path(cwd).name == "admin":
            return ok("")
        return ok("notes\tlab-notes-1\trunning\ncaddy\tlab-caddy-1\trunning\n")

    lab.runner.on("com.docker.compose.service", apps)
    lab.runner.on("tailscale status", "100.64.0.2  lab-dev  tagged-devices  linux  -\n")

    assert lab.status() == 0

    out = capsys.readouterr().out
    assert "Lab" in out
    assert "dev" in out and "running" in out and "connected" in out
    assert "uat" in out and "poweroff" in out
    assert "notes" in out and "caddy" in out
    assert "https://lab-admin.labnet-01.ts.net" in out
    assert "tskey-client-secret-value" not in out
    assert "KOMODO" not in out


def test_status_treats_a_numbered_tailscale_peer_as_connected(make_lab, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")
    lab = make_lab({"dev": "running"})
    lab.runner.on("tailscale status", "100.64.0.2  lab-dev-1  tagged-devices  linux  -\n")
    lab.runner.on("com.docker.compose.service", "notes\tlab-notes-1\trunning\n")

    assert lab.status() == 0

    assert "connected" in capsys.readouterr().out


def test_status_ignores_an_offline_tailscale_peer(make_lab, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")
    lab = make_lab({"dev": "running"})
    lab.runner.on("tailscale status", "100.64.0.2  lab-dev  tagged-devices  linux  offline\n")
    lab.runner.on("com.docker.compose.service", "notes\tlab-notes-1\trunning\n")

    assert lab.status() == 0

    out = capsys.readouterr().out
    assert "dev" in out
    assert "connected" not in out


def test_status_keeps_going_when_tailscale_or_ssh_fails(make_lab, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")
    lab = make_lab({"dev": "running"})
    lab.runner.on("tailscale status", fail("Tailscale is stopped"))
    lab.runner.on("vagrant ssh", fail("ssh failed"))

    assert lab.status() == 0

    out = capsys.readouterr().out
    assert "dev" in out
    assert "--" in out
    assert "connected" not in out


def test_status_marks_a_guest_unknown_when_vagrant_fails(make_lab, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "tailscale")
    lab = make_lab()
    lab.runner.on("vagrant status", fail("vagrant missing"))

    assert lab.status() == 0

    assert "unknown" in capsys.readouterr().out


def test_view_prints_this_hosts_guest_states(make_lab, capsys):
    lab = make_lab({"dev": "running", "uat": "poweroff"})

    assert lab.view() == 0

    out = capsys.readouterr().out
    assert "dev: running" in out
    assert "uat: poweroff" in out
    assert "uat-linux" not in out
    assert "editor tasks" not in out
    assert "Komodo" not in out


def test_view_prints_the_vagrant_error_for_a_guest(make_lab, capsys):
    lab = make_lab()
    lab.runner.on("vagrant status", fail("vagrant missing"))

    assert lab.view() == 0

    assert "vagrant missing" in capsys.readouterr().out


def test_open_browser_prints_and_opens_each_url(make_lab, capsys):
    opened = []
    lab = make_lab(opener=opened.append)

    assert lab.open_browser("admin") == 0

    out = capsys.readouterr().out
    assert opened
    assert opened[0] in out


def test_open_browser_refuses_a_vm_with_no_urls(lab_root, make_lab):
    edit_inventory(
        lab_root,
        'name = "admin"\nrole = "admin"\nhost = "macbook"\norder = 10\nsync = "copy"\n',
        'name = "admin"\nrole = "admin"\nhost = "macbook"\norder = 10\nsync = "copy"\nurls = []\n',
    )
    lab = make_lab(opener=lambda _url: None)

    with pytest.raises(StratvmError, match="No URLs for admin"):
        lab.open_browser("admin")


def test_status_prints_placeholders_when_no_guest_is_running(make_lab, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "")
    lab = make_lab()

    assert lab.status() == 0

    out = capsys.readouterr().out
    assert "APPLICATIONS" in out
    assert "URLS" in out
    assert out.count("--") >= 2


def test_status_prints_placeholders_when_tailscale_is_missing(make_lab, capsys, monkeypatch):
    monkeypatch.setattr("stratvm.host.ops.tailscale_cli", lambda: "")
    lab = make_lab({"dev": "running"})
    lab.runner.on("com.docker.compose.service", "")

    assert lab.status() == 0

    out = capsys.readouterr().out
    assert "dev" in out
    assert "APPLICATIONS" in out
    assert "--" in out
    assert "connected" not in out


def test_artifacts_starts_a_remote_registry_when_admin_is_local(lab_root, make_lab):
    edit_inventory(
        lab_root,
        'name = "registry"\nrole = "registry"\nhost = "macbook"',
        'name = "registry"\nrole = "registry"\nhost = "desktop"',
    )
    edit_inventory(
        lab_root,
        'name = "uat"\nrole = "uat"\nhost = "macbook"',
        'name = "uat"\nrole = "uat"\nhost = "desktop"',
    )
    lab = make_lab({"admin": "running"})
    lab.runner.on("tailscale", "lab-admin active\n")
    lab.runner.on("guest artifacts", "VM  KIND\n")

    assert lab.artifacts() == 0

    remote = lab.runner.find("ssh desktop")
    assert remote
    assert "start registry" in remote[0]["args"][-1]
