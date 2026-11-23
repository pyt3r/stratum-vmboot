"""Create, update, and power the lab. Group order keeps Core first."""

import os
import shlex
import sys
from pathlib import Path

from vmboot.envfile import load, upsert
from vmboot.errors import VmbootError
from vmboot.host.remote import run_remote
from vmboot.host.vagrant import Vagrant
from vmboot.inventory import load_inventory
from vmboot.render import write_generated
from vmboot.run import Runner
from vmboot.secrets import prepare

FORWARD = {"create", "update", "start"}
IMAGE_SCRIPT = (
    "set -eu; "
    ". /opt/stratum-generated/bootstrap.env; "
    'if [ "$VMBOOT_SOURCE" = mount ]; then '
    'docker build -t "$VMBOOT_IMAGE" /opt/vmboot-src; '
    "else "
    'docker pull "$VMBOOT_IMAGE"; '
    "fi"
)


def ordered(vms, action):
    forward = sorted(vms, key=lambda vm: (vm.role != "admin", vm.order))
    if action in FORWARD:
        return forward
    return list(reversed(forward))


class Lab:
    def __init__(self, root, runner=None, inventory=None, platform=None, sleep=None, opener=None):
        self.root = Path(root)
        self.runner = runner or Runner()
        self.inventory = inventory or load_inventory(self.root / "vm" / "inventory.toml")
        self.platform = platform or sys.platform
        self.sleep = sleep or (lambda _seconds: None)
        self.opener = opener

    def current_host(self):
        return self.inventory.host_for_platform(self.platform)

    def is_local(self, vm):
        current = self.current_host()
        return current is not None and vm.host == current.name

    def vagrant_for(self, vm):
        return Vagrant(self.runner, self.root / "vm" / vm.name)

    def prepare(self, vm):
        prepare(self.root)
        write_generated(self.root, self.inventory, vm)

    def create(self, name, *, onboarding_key=""):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            self._preflight(vm.host)
            relay = onboarding_key if vm.role != "admin" else ""
            return self._remote(vm, ["create", vm.name], relay)
        self.prepare(vm)
        print(f"Creating {vm.name}.")
        vg = self.vagrant_for(vm)
        vg.up(provision_with="bootstrap")
        self._upload_pat(vm, vg)
        self._stage_if_needed(vm, vg, onboarding_key)
        vg.provision("vmboot")
        if vm.role == "admin":
            self._save_key(vm, vg)
        return 0

    def update(self, name, *, onboarding_key=""):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            self._preflight(vm.host)
            relay = onboarding_key if vm.role != "admin" else ""
            return self._remote(vm, ["update", vm.name], relay)
        self.prepare(vm)
        vg = self.vagrant_for(vm)
        if vg.status() == "not_created":
            raise VmbootError(f"{vm.name} does not exist. Run Create VM {vm.name}.")
        print(f"Updating {vm.name}.")
        vg.up(provision=False)
        if vm.sync == "copy":
            vg.rsync()
        self._upload_pat(vm, vg)
        self._ensure_image(vg)
        self._stage_if_needed(vm, vg, onboarding_key)
        vg.provision("vmboot")
        if vm.role == "admin":
            self._save_key(vm, vg)
        return 0

    def start(self, name):
        return self._power(name, "start")

    def stop(self, name):
        return self._power(name, "stop")

    def delete(self, name):
        return self._power(name, "delete")

    def create_group(self, group, *, onboarding_key=""):
        return self._group("create", group, onboarding_key)

    def update_group(self, group, *, onboarding_key=""):
        return self._group("update", group, onboarding_key)

    def start_group(self, group):
        vms = self._owned(group, "start")
        if vms is None:
            return 0
        for vm in vms:
            self.start(vm.name)
        self.sleep(5)
        self._restart_periphery(vms)
        return 0

    def stop_group(self, group):
        return self._simple_group("stop", group)

    def delete_group(self, group):
        return self._simple_group("delete", group)

    def sync_stacks(self):
        admin = self.inventory.vm(self.inventory.lab.core_vm)
        if not self.is_local(admin):
            return 0
        vg = self.vagrant_for(admin)
        if vg.status() != "running":
            print(f"{admin.name} is not running, so stacks were not synced.")
            return 0
        result = vg.ssh("sudo vmboot guest sync-stacks")
        if result.code != 0:
            detail = (result.err or result.out).strip()
            raise VmbootError(detail or "Komodo stack sync failed.")
        return 0

    def open_argv(self, name):
        vm = self.inventory.vm(name)
        inner = "cd /work/stratum-platform && exec bash -l"
        if self.is_local(vm):
            return ["vagrant", "ssh", "--", "-t", inner]
        host = self.inventory.hosts[vm.host]
        self._require_remote(host)
        directory = shlex.quote(str(self._remote_vm_dir(host, vm)))
        remote = f"cd {directory} && vagrant ssh -- -t {shlex.quote(inner)}"
        return ["ssh", "-t", host.ssh, remote]

    def open(self, name):
        vm = self.inventory.vm(name)
        argv = self.open_argv(name)
        if self.is_local(vm):
            os.chdir(self.root / "vm" / vm.name)
        os.execvp(argv[0], argv)

    def open_browser(self, name):
        vm = self.inventory.vm(name)
        if not vm.urls:
            raise VmbootError(f"No URLs for {vm.name}.")
        for url in vm.urls:
            print(url)
            self._open_url(url)
        return 0

    def view(self):
        current = self.current_host()
        print("Vagrant guests on this machine:")
        for vm in self.inventory.vms:
            if current is None or vm.host != current.name:
                continue
            try:
                status = self.vagrant_for(vm).status()
            except VmbootError as exc:
                status = str(exc)
            print(f"  {vm.name}: {status}")
        print()
        print("Create, update, start, stop, and delete them from the editor tasks.")
        return 0

    def _group(self, action, group, onboarding_key):
        vms = self._owned(group, action)
        if vms is None:
            return 0
        key = onboarding_key
        for vm in vms:
            getattr(self, action)(vm.name, onboarding_key=key if vm.role != "admin" else "")
            if vm.role == "admin" and not key:
                key = self._admin_key()
        return self.sync_stacks()

    def _simple_group(self, action, group):
        vms = self._owned(group, action)
        if vms is None:
            return 0
        for vm in vms:
            getattr(self, action)(vm.name)
        return 0

    def _owned(self, group, action):
        vms = ordered(self.inventory.group(group), action)
        if not vms:
            raise VmbootError(f"No VMs in group {group}.")
        if self.is_local(vms[0]):
            return vms
        self._preflight(vms[0].host)
        key = self._admin_key() if action in {"create", "update"} else ""
        args = [action, "--group", group]
        self._remote_host(self.inventory.hosts[vms[0].host], args, key)
        if action in {"create", "update"}:
            self.sync_stacks()
        return None

    def _power(self, name, action):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            self._preflight(vm.host)
            return self._remote(vm, [action, vm.name], "")
        vg = self.vagrant_for(vm)
        status = vg.status()
        if action == "delete":
            if status == "not_created":
                print(f"{vm.name} does not exist.")
                return 0
            print(f"Deleting {vm.name}.")
            vg.destroy()
            return 0
        if status == "not_created":
            raise VmbootError(f"{vm.name} does not exist. Run Create VM {vm.name}.")
        if action == "start":
            if status == "running":
                print(f"{vm.name} is already running.")
                return 0
            print(f"Starting {vm.name}.")
            vg.up(provision=False)
            return 0
        if status != "running":
            print(f"{vm.name} is already stopped.")
            return 0
        print(f"Stopping {vm.name}.")
        vg.halt()
        return 0

    def _restart_periphery(self, vms):
        for vm in vms:
            if vm.role == "admin" or not self.is_local(vm):
                continue
            vg = self.vagrant_for(vm)
            if vg.status() != "running":
                continue
            vg.ssh("sudo docker restart stratum-vps-periphery-1")

    def _stage_if_needed(self, vm, vg, onboarding_key):
        if vm.role == "admin":
            return
        key = onboarding_key or self._admin_key()
        if not key:
            return
        result = vg.ssh("sudo tee /run/komodo-onboarding-key >/dev/null", input=key.strip() + "\n")
        if result.code != 0:
            raise VmbootError(f"Could not stage the onboarding key on {vm.name}.")
        vg.ssh("sudo chmod 600 /run/komodo-onboarding-key")

    def _save_key(self, vm, vg):
        result = vg.ssh("sudo cat /run/komodo-onboarding-key.return")
        key = result.out.strip()
        if result.code != 0 or not key:
            return
        vg.ssh("sudo rm -f /run/komodo-onboarding-key.return")
        path = self.root / "secrets" / "vms" / vm.name / "komodo.env"
        upsert(path, "KOMODO_ONBOARDING_KEY", key)
        path.chmod(0o600)
        print(f"Saved the Komodo onboarding key to secrets/vms/{vm.name}/komodo.env.")

    def _admin_key(self):
        admin = self.inventory.vm(self.inventory.lab.core_vm)
        path = self.root / "secrets" / "vms" / admin.name / "komodo.env"
        return load(path).get("KOMODO_ONBOARDING_KEY", "")

    def _upload_pat(self, vm, vg):
        if vm.role != "admin":
            return
        pat = self.root / "secrets" / "ghcr-pat"
        if not pat.is_file():
            return
        vg.upload(pat, "/tmp/stratum-ghcr-pat")
        result = vg.ssh(
            "sudo install -m 600 -o root -g root /tmp/stratum-ghcr-pat /opt/stratum-ghcr-pat "
            "&& sudo rm -f /tmp/stratum-ghcr-pat"
        )
        if result.code != 0:
            raise VmbootError("Could not install the GHCR token on the admin VM.")

    def _ensure_image(self, vg):
        result = vg.ssh("sudo bash -lc " + shlex.quote(IMAGE_SCRIPT))
        if result.code != 0:
            detail = (result.err or result.out).strip()
            raise VmbootError(detail or "Could not prepare the vmboot image.")

    def _preflight(self, host_name):
        admin = self.inventory.vm(self.inventory.lab.core_vm)
        if host_name == admin.host or not self.is_local(admin):
            return
        result = self.runner.run(["tailscale", "status"], check=False)
        if result.code != 0 or admin.hostname not in result.out:
            raise VmbootError(
                f"{admin.hostname} is not on the tailnet. "
                f"Start {admin.name} before using the {host_name} VMs."
            )

    def _require_remote(self, host):
        if not host.ssh or not host.repo:
            raise VmbootError(
                f"Set hosts.{host.name}.ssh and hosts.{host.name}.repo in vm/inventory.toml."
            )

    def _remote_vm_dir(self, host, vm):
        return self.root.__class__(host.repo) / "vm" / vm.name

    def _remote(self, vm, args, key):
        return self._remote_host(self.inventory.hosts[vm.host], args, key)

    def _remote_host(self, host, args, key):
        self._require_remote(host)
        stdin = None
        if key:
            args = [*args, "--key-stdin"]
            stdin = key.strip() + "\n"
        print(f"Running {' '.join(args)} on {host.name}.")
        result = run_remote(self.runner, host.ssh, host.repo, args, stdin)
        if result.code != 0:
            detail = (result.err or result.out).strip()
            raise VmbootError(detail or f"{' '.join(args)} failed on {host.name}.")
        return 0

    def _open_url(self, url):
        if self.opener is not None:
            self.opener(url)
            return
        if sys.platform == "darwin":
            self.runner.run(["open", url], check=True)
            return
        self.runner.run(["xdg-open", url], check=True)
