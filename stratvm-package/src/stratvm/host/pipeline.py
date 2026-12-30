"""Publish a lab build, then create a VM or redeploy the refresh images."""

import os
from pathlib import Path

from stratvm.errors import StratvmError
from stratvm.host.boxes import BOX_FORMAT, Boxes, box_role
from stratvm.host.publish import Publisher, utc_stamp
from stratvm.inventory import machine_dir
from stratvm.profile import public_catalog_up, resolved_catalog_url


class Pipeline:
    def __init__(self, lab, *, publisher=None, boxes=None, stamp=""):
        self.lab = lab
        self.publisher = publisher or Publisher(lab)
        self.boxes = boxes or Boxes(lab)
        self.stamp = stamp

    def release(self, name):
        vm = self.lab.inventory.vm(name)
        self.lab.inventory.require_registry()
        if self.lab.inventory.lab.core_vm:
            self.lab.inventory.require_core()
        if not vm.release:
            raise StratvmError(f"{vm.name} does not have release = true.")
        role = box_role(self.lab.inventory, vm)
        if self.lab.is_local(vm):
            self.lab.require_ghcr_user(vm)
        self._ensure_foundations()
        stamp = self.stamp or utc_stamp()
        if not _ghcr_mode(self.lab.inventory.lab):
            self.publisher.python("", stamp)
            self.publisher.image("", stamp)
        lab = self.lab.inventory.lab
        box = lab.box_name(role) if role else (vm.box or lab.box)
        if public_catalog_up(self.lab.inventory, box, self.lab.http):
            print(f"The public {box} catalog is up.")
        else:
            if not self.boxes.published(lab.box):
                self.boxes.mirror_base()
            if role and not self.boxes.published(lab.box_name("base")):
                self.boxes.package("base", stamp)
            if role:
                self.boxes.package(role, stamp)
                self._update_local_box(vm, role)
        if self.lab.is_local(vm) and self.lab.vagrant_for(vm).status() != "not_created":
            self.lab.delete(vm.name)
        return self.lab.create(vm.name)

    def refresh(self, name):
        vm = self.lab.inventory.vm(name)
        self.lab.inventory.require_registry()
        if not vm.release:
            raise StratvmError(f"{vm.name} does not have release = true.")
        self._ensure_foundations()
        self._require_exists(vm)
        refresh = self.lab.inventory.refresh_images()
        if _ghcr_mode(self.lab.inventory.lab):
            names = ", ".join(item.name for item in refresh) or "refresh"
            print(f"The GHCR {names} image comes from CI.")
        else:
            stamp = self.stamp or utc_stamp()
            packages = []
            for entry in refresh:
                if entry.package not in packages:
                    packages.append(entry.package)
            for package in packages:
                self.publisher.python(package, stamp)
            for entry in refresh:
                self.publisher.image(entry.name, stamp)
        return self.lab.sync_stacks(server=vm.hostname, redeploy=True)

    def _ensure_foundations(self):
        inventory = self.lab.inventory
        if inventory.lab.core_vm:
            self.lab.start(inventory.lab.core_vm)
        self.lab.start(inventory.require_registry().name)

    def _require_exists(self, vm):
        if not self.lab.is_local(vm):
            return
        if self.lab.vagrant_for(vm).status() == "not_created":
            raise StratvmError(f"{vm.name} does not exist. Run stratvm create {vm.name}.")

    def _update_local_box(self, vm, role):
        update_local_box(self.lab, vm, self.lab.inventory.lab.box_name(role))


def _ghcr_mode(lab):
    return lab.image_source == "ghcr" and lab.stratvm_source == "ghcr"


def update_local_box(lab, vm, box):
    """Point an installed box at the lab catalog, then download a newer version."""
    if not lab.is_local(vm):
        return
    if not _box_installed(lab, box):
        return
    catalog = resolved_catalog_url(lab.inventory, vm, lab.http)
    if not catalog:
        catalog = f"{lab.inventory.lab.boxes_url}/{box}/catalog.json"
    _point_box_at_catalog(box, catalog)
    lab.runner.run(
        [
            "vagrant",
            "box",
            "update",
            "--box",
            box,
            "--provider",
            BOX_FORMAT,
        ],
        cwd=machine_dir(lab.root, vm.name),
        check=True,
        stream=True,
    )


def _vagrant_home():
    home = os.environ.get("VAGRANT_HOME", "").strip()
    if home:
        return Path(home).expanduser()
    return Path.home() / ".vagrant.d"


def _point_box_at_catalog(box, catalog):
    """Vagrant box update reads the URL saved at first install, not the Vagrantfile."""
    path = _vagrant_home() / "boxes" / box.replace("/", "-VAGRANTSLASH-") / "metadata_url"
    if not path.parent.is_dir():
        raise StratvmError(f"{box} is installed but {path.parent} is missing.")
    path.write_text(catalog)


def _box_installed(lab, name):
    result = lab.runner.run(["vagrant", "box", "list"], check=False)
    if result.code != 0:
        raise StratvmError(result.detail("vagrant box list failed."))
    prefix = name + " "
    return any(line.startswith(prefix) for line in result.out.splitlines())
