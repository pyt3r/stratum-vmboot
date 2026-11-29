"""Publish a lab build, then create a VM or redeploy hello."""

import os
from pathlib import Path

from vmboot.errors import VmbootError
from vmboot.host.boxes import Boxes, box_role
from vmboot.host.publish import Publisher, utc_stamp
from vmboot.inventory import machine_dir


class Pipeline:
    def __init__(self, lab, *, publisher=None, boxes=None, stamp=""):
        self.lab = lab
        self.publisher = publisher or Publisher(lab)
        self.boxes = boxes or Boxes(lab)
        self.stamp = stamp

    def release(self, name):
        vm = self.lab.inventory.vm(name)
        role = box_role(vm)
        self._ensure_foundations()
        stamp = self.stamp or utc_stamp()
        self.publisher.python("", stamp)
        self.publisher.image("", stamp)
        lab = self.lab.inventory.lab
        if not self.boxes.published(lab.box):
            self.boxes.mirror_base()
        if not self.boxes.published("stratum/base"):
            self.boxes.package("base", stamp)
        if role:
            self.boxes.package(role, stamp)
            self._update_local_box(vm, role)
        return self.lab.create(vm.name)

    def republish(self):
        stamp = self.stamp or utc_stamp()
        print(f"Republishing {stamp}.")
        self.publisher.python("", stamp)
        self.publisher.image("", stamp)
        self.boxes.package("base", stamp)
        self.boxes.package("agent", stamp)
        return 0

    def refresh(self, name):
        vm = self.lab.inventory.vm(name)
        self._ensure_foundations()
        self._require_exists(vm)
        stamp = self.stamp or utc_stamp()
        self.publisher.python("stratum-package", stamp)
        for entry in self.publisher.dependents("stratum-package"):
            self.publisher.image(entry.name, stamp)
        return self.lab.sync_stacks(server=vm.hostname, redeploy=True)

    def _ensure_foundations(self):
        lab = self.lab.inventory.lab
        self.lab.start(lab.core_vm)
        self.lab.start(lab.registry_vm)

    def _require_exists(self, vm):
        if not self.lab.is_local(vm):
            return
        if self.lab.vagrant_for(vm).status() == "not_created":
            raise VmbootError(f"{vm.name} does not exist. Run Create VM {vm.name}.")

    def _update_local_box(self, vm, role):
        if not self.lab.is_local(vm):
            return
        box = f"stratum/{role}"
        if not _box_installed(self.lab, box):
            return
        catalog = f"{self.lab.inventory.lab.boxes_url}/{box}/catalog.json"
        _point_box_at_catalog(box, catalog)
        self.lab.runner.run(
            [
                "vagrant",
                "box",
                "update",
                "--box",
                box,
                "--provider",
                host_provider(self.lab.platform),
            ],
            cwd=machine_dir(self.lab.root, vm.name),
            check=True,
            stream=True,
        )


def host_provider(platform):
    if platform == "darwin":
        return "qemu"
    return "libvirt"


def _vagrant_home():
    home = os.environ.get("VAGRANT_HOME", "").strip()
    if home:
        return Path(home).expanduser()
    return Path.home() / ".vagrant.d"


def _point_box_at_catalog(box, catalog):
    """Vagrant box update reads the URL saved at first install, not the Vagrantfile."""
    path = _vagrant_home() / "boxes" / box.replace("/", "-VAGRANTSLASH-") / "metadata_url"
    if not path.parent.is_dir():
        raise VmbootError(f"{box} is installed but {path.parent} is missing.")
    path.write_text(catalog)


def _box_installed(lab, name):
    result = lab.runner.run(["vagrant", "box", "list"], check=False)
    if result.code != 0:
        raise VmbootError(result.detail("vagrant box list failed."))
    prefix = name + " "
    return any(line.startswith(prefix) for line in result.out.splitlines())
