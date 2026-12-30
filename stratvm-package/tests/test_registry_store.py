from pathlib import Path

import pytest
from helpers import FakeVagrant, fail
from stratvm.errors import StratvmError


def registry_steps(runner):
    kinds = []
    for call in runner.calls:
        args = call["args"]
        if args[:3] == ["vagrant", "ssh", "-c"] and "docker stop" in args[3]:
            kinds.append("stop")
        elif args[:3] == ["vagrant", "ssh", "-c"] and "docker start" in args[3]:
            kinds.append("start")
        elif args[:2] == ["vagrant", "ssh-config"]:
            kinds.append("ssh-config")
        elif args[:1] == ["rsync"]:
            kinds.append("rsync")
        elif args[:2] == ["vagrant", "destroy"]:
            kinds.append("destroy")
        elif args[:2] == ["vagrant", "up"]:
            kinds.append(tuple(args))
        elif args[:2] == ["vagrant", "provision"]:
            kinds.append(args[3])
        elif args[:3] == ["vagrant", "ssh", "-c"] and "mkdir" in args[3]:
            kinds.append("mkdir")
    return kinds


def snapshot_marker(lab_root, text="keep"):
    marker = lab_root / "build" / "registry" / "boxes" / "marker"
    marker.parent.mkdir(parents=True)
    marker.write_text(text)
    return marker


def test_delete_snapshots_a_running_registry_before_destroy(lab_root, make_lab, capsys):
    runner = FakeVagrant({"registry": "running"})
    lab = make_lab(runner=runner)

    assert lab.delete("registry") == 0

    assert registry_steps(runner) == [
        "stop",
        "ssh-config",
        "rsync",
        "rsync",
        "rsync",
        "destroy",
    ]
    copies = [call for call in runner.calls if call["args"][:1] == ["rsync"]]
    assert [call["args"][-2] for call in copies] == [
        "default:/srv/lab-boxes/",
        "default:/srv/lab-packages/",
        "default:/srv/lab-images/",
    ]
    assert [Path(call["args"][-1]).name for call in copies] == ["boxes", "packages", "images"]
    assert all(call["stream"] is True for call in copies)
    assert "--rsync-path=sudo rsync" in copies[0]["args"]
    assert (lab_root / "build" / "registry" / "images").is_dir()
    assert not (lab_root / "build" / "registry.tmp").exists()
    assert "Saved the registry stores to build/registry." in capsys.readouterr().out


def test_delete_starts_a_stopped_registry_before_the_snapshot(make_lab):
    runner = FakeVagrant({"registry": "poweroff"})
    lab = make_lab(runner=runner)

    assert lab.delete("registry") == 0

    kinds = registry_steps(runner)
    assert kinds[0] == ("vagrant", "up", "--no-provision")
    assert kinds[1:] == ["stop", "ssh-config", "rsync", "rsync", "rsync", "destroy"]


def test_delete_keeps_a_snapshot_when_the_registry_was_never_created(lab_root, make_lab):
    marker = snapshot_marker(lab_root)
    runner = FakeVagrant()
    lab = make_lab(runner=runner)

    assert lab.delete("registry") == 0

    assert marker.read_text() == "keep"
    assert registry_steps(runner) == []


def test_snapshot_keeps_the_previous_copy_when_rsync_fails(lab_root, make_lab):
    marker = snapshot_marker(lab_root)
    runner = FakeVagrant({"registry": "running"}).on("rsync", fail("rsync failed"))
    lab = make_lab(runner=runner)

    with pytest.raises(StratvmError, match="rsync failed"):
        lab.delete("registry")

    assert marker.read_text() == "keep"
    assert not (lab_root / "build" / "registry.tmp").exists()
    assert "destroy" not in registry_steps(runner)
    assert "start" in registry_steps(runner)


def test_snapshot_keeps_the_previous_copy_when_the_registry_cannot_stop(lab_root, make_lab):
    marker = snapshot_marker(lab_root)
    runner = FakeVagrant({"registry": "running"}).on("docker stop", fail("stop failed"))
    lab = make_lab(runner=runner)

    with pytest.raises(StratvmError, match="stop failed"):
        lab.delete("registry")

    assert marker.read_text() == "keep"
    assert "destroy" not in registry_steps(runner)
    assert "start" in registry_steps(runner)


def test_delete_does_not_snapshot_a_guest(make_lab, capsys):
    runner = FakeVagrant({"uat": "poweroff"})
    lab = make_lab(runner=runner)

    assert lab.delete("uat") == 0

    assert registry_steps(runner) == ["destroy"]
    assert "Saved the registry stores" not in capsys.readouterr().out


def test_registry_create_restores_a_snapshot_before_stratvm(lab_root, make_lab, capsys):
    for name in ("boxes", "packages", "images"):
        folder = lab_root / "build" / "registry" / name
        folder.mkdir(parents=True)
        (folder / "marker").write_text("keep\n")
    runner = FakeVagrant()
    lab = make_lab(runner=runner)

    assert lab.create("registry") == 0

    kinds = registry_steps(runner)
    assert "bootstrap" in kinds
    assert "stratvm" in kinds
    assert kinds.index("bootstrap") < kinds.index("mkdir")
    assert kinds.index("mkdir") < kinds.index("ssh-config")
    assert kinds.index("ssh-config") < kinds.index("rsync")
    assert kinds.index("rsync") < kinds.index("stratvm")
    copies = [call["args"][-1] for call in runner.calls if call["args"][:1] == ["rsync"]]
    assert copies == [
        "default:/srv/lab-boxes/",
        "default:/srv/lab-packages/",
        "default:/srv/lab-images/",
    ]
    printed = capsys.readouterr().out
    assert "Restored the registry stores for registry from build/registry." in printed
    assert "No registry snapshot" not in printed


def test_registry_create_starts_empty_without_a_snapshot(make_lab, capsys):
    runner = FakeVagrant()
    lab = make_lab(runner=runner)

    assert lab.create("registry") == 0

    assert registry_steps(runner) == [
        ("vagrant", "up", "--no-provision"),
        "bootstrap",
        "stratvm",
    ]
    assert [call for call in runner.calls if call["args"][:1] == ["rsync"]] == []
    assert "No registry snapshot; stores start empty." in capsys.readouterr().out


def test_create_does_not_restore_a_guest(lab_root, make_lab, capsys):
    folder = lab_root / "build" / "registry" / "boxes"
    folder.mkdir(parents=True)
    (folder / "marker").write_text("keep\n")
    runner = FakeVagrant({"admin": "running"})
    lab = make_lab(runner=runner)

    assert lab.create("uat") == 0

    assert [call for call in runner.calls if call["args"][:1] == ["rsync"]] == []
    assert "ssh-config" not in registry_steps(runner)
    printed = capsys.readouterr().out
    assert "Saved the registry stores" not in printed
    assert "Restored the registry stores" not in printed
