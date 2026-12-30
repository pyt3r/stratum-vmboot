"""Snapshot the registry stores on delete and restore them on create."""

import shlex
import shutil
import tempfile
from pathlib import Path

from stratvm.errors import StratvmError


def store_paths(lab):
    guest = lab.inventory.lab.guest
    return (
        ("boxes", guest.boxes),
        ("packages", guest.packages),
        ("images", guest.images),
    )


def images_container(lab):
    return lab.inventory.lab.guest.container("images")


def snapshot(lab, vm, vg, status):
    """Copy the registry stores into build/registry/, then leave the VM ready to destroy.

    A failed copy deletes build/registry.tmp and leaves the previous snapshot in place.
    """
    started = status != "running"
    container = images_container(lab)
    if started:
        print(f"Starting {vm.name} to snapshot the registry.")
        vg.up(provision=False)
    try:
        stopped = vg.ssh(f"sudo docker stop {container}", check=False)
        if stopped.code != 0:
            raise StratvmError(stopped.detail("Could not stop the image registry."))
        _replace_with_copy(lab, vg)
    except Exception:
        _discard_partial(lab)
        vg.ssh(f"sudo docker start {container}", check=False)
        if started:
            vg.halt()
        raise
    print("Saved the registry stores to build/registry.")


def restore(lab, vm, vg):
    """Copy build/registry/ back onto the guest. Missing snapshot starts empty."""
    source = Path(lab.root) / "build" / "registry"
    stores = store_paths(lab)
    present = [(name, remote) for name, remote in stores if (source / name).is_dir()]
    if not present:
        print("No registry snapshot; stores start empty.")
        return
    remotes = " ".join(shlex.quote(remote) for _name, remote in present)
    made = vg.ssh(f"sudo mkdir -p {remotes}", check=False)
    if made.code != 0:
        raise StratvmError(made.detail("Could not create the registry stores."))

    def copy(host, ssh_file):
        for name, remote in present:
            _rsync(lab, ssh_file, f"{source / name}/", f"{host}:{remote}/")

    _with_ssh_file(vg.ssh_config(), copy)
    print(f"Restored the registry stores for {vm.name} from build/registry.")


def _replace_with_copy(lab, vg):
    root = Path(lab.root)
    dest = root / "build" / "registry"
    partial = root / "build" / "registry.tmp"
    if partial.exists():
        shutil.rmtree(partial)
    partial.mkdir(parents=True)

    def copy(host, ssh_file):
        for name, remote in store_paths(lab):
            target = partial / name
            target.mkdir()
            _rsync(lab, ssh_file, f"{host}:{remote}/", f"{target}/")

    _with_ssh_file(vg.ssh_config(), copy)
    backup = root / "build" / "registry.bak"
    if backup.exists():
        shutil.rmtree(backup)
    if dest.exists():
        dest.rename(backup)
    try:
        partial.rename(dest)
    except Exception:
        if backup.exists() and not dest.exists():
            backup.rename(dest)
        raise
    if backup.exists():
        shutil.rmtree(backup)


def _discard_partial(lab):
    partial = Path(lab.root) / "build" / "registry.tmp"
    if partial.exists():
        shutil.rmtree(partial)


def _with_ssh_file(config, copy):
    handle = tempfile.NamedTemporaryFile("w", delete=False)
    try:
        handle.write(config if config.endswith("\n") else config + "\n")
        handle.close()
        copy(_ssh_host(config), handle.name)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def _rsync(lab, ssh_file, source, destination):
    result = lab.runner.run(
        [
            "rsync",
            "-a",
            "--delete",
            "--rsync-path=sudo rsync",
            "-e",
            f"ssh -F {ssh_file}",
            source,
            destination,
        ],
        check=False,
        stream=True,
    )
    if result.code != 0:
        raise StratvmError(result.detail("Could not copy the registry stores."))


def _ssh_host(config):
    for line in config.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "Host":
            return parts[1]
    raise StratvmError("vagrant ssh-config has no host.")
