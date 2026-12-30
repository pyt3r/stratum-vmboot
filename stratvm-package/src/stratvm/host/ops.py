"""Create, update, and power the lab. Group order keeps Core first."""

import json
import os
import shlex
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from stratvm.envfile import load, upsert
from stratvm.errors import StratvmError
from stratvm.host.actions import release_names
from stratvm.host.hook import tailscale_cli
from stratvm.host.pipeline import update_local_box
from stratvm.host.registry_store import restore, snapshot
from stratvm.host.remote import run_remote
from stratvm.host.tailnet import Tailnet
from stratvm.host.vagrant import Vagrant
from stratvm.inventory import load_inventory, machine_dir
from stratvm.profile import write_builder, write_machine
from stratvm.run import Runner
from stratvm.secrets import has_token, prepare
from stratvm.urls import vm_urls

FORWARD = {"create", "update", "start"}
GATE_ACTIONS = {
    "create",
    "delete",
    "start",
    "stop",
    "restart",
    "update",
    "release",
    "refresh",
}
GATE_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
PERIPHERY_POLLS = 150
REGISTRY_READY_POLLS = 60
_QCOW_MAGIC = b"QFI\xfb"
_QCOW_BACKING_MAX = 1023


def registry_containers(inventory):
    guest = inventory.lab.guest
    return tuple(
        guest.container(name)
        for name in ("tailscale", "routes", "boxes", "pypi", "images", "catalog")
    )


def image_script(inventory):
    guest = inventory.lab.guest
    return (
        "set -eu; "
        f". {guest.generated}/bootstrap.env; "
        'if [ "$STRATVM_SOURCE" = mount ]; then '
        'docker build -t "$STRATVM_IMAGE" /opt/stratvm-src; '
        "else "
        f'if [ "$STRATVM_SOURCE" = ghcr ] && [ -s {guest.ghcr_token} ] '
        '&& [ -n "${GHCR_USER:-}" ]; then '
        f"tr -d '[:space:]' < {guest.ghcr_token} | "
        'docker login "$GHCR_DOMAIN" -u "$GHCR_USER" --password-stdin >/dev/null; '
        "fi; "
        'if ! docker pull "$STRATVM_IMAGE"; then '
        'if [ -z "${STRATVM_FALLBACK_IMAGE:-}" ]; then exit 1; fi; '
        'echo "Falling back to $STRATVM_FALLBACK_IMAGE."; '
        'docker pull "$STRATVM_FALLBACK_IMAGE"; '
        'docker tag "$STRATVM_FALLBACK_IMAGE" "$STRATVM_IMAGE"; '
        "fi; "
        "fi"
    )


def wrapper_script(inventory):
    guest = inventory.lab.guest
    return f"""#!/bin/sh
set -eu
set -a
. {guest.generated}/bootstrap.env
set +a
if [ -d {guest.overlay} ] && [ -n "$(ls -A {guest.overlay} 2>/dev/null)" ]; then
  cp -a {guest.overlay}/. {guest.work_dir}/
fi
run() {{
  exec docker run --rm -i \\
    -e STRATVM_IMAGE \\
    -e STRATVM_FALLBACK_IMAGE \\
    -e STRATVM_SOURCE \\
    -e GHCR_DOMAIN \\
    -e GHCR_USER \\
    -e STRATVM_WORK \\
    -e STRATVM_GENERATED \\
    -e STRATVM_SECRETS \\
    -e STRATVM_OVERLAY \\
    -e STRATVM_GHCR_TOKEN \\
    -e STRATVM_SLUG \\
    -e COMPOSE_PROJECT_NAME \\
    -v /var/run/docker.sock:/var/run/docker.sock \\
    -v {guest.work_dir}:{guest.work_dir} \\
    -v {guest.generated}:{guest.generated}:ro \\
    -v {guest.secrets}:{guest.secrets} \\
    -v /etc/komodo:/etc/komodo \\
    -v /run:/run \\
    -v /root/.docker:/root/.docker \\
    -w {guest.work_dir} \\
    "$@"
}}
if [ -f {guest.ghcr_token} ]; then
  run -v {guest.ghcr_token}:{guest.ghcr_token}:ro "$STRATVM_IMAGE" "$@"
fi
run "$STRATVM_IMAGE" "$@"
"""


def _guest_lacks_server_flag(result):
    text = f"{result.out}\n{result.err}"
    return "unrecognized arguments" in text and "--server" in text


def ordered(inventory, vms, action):
    forward = sorted(vms, key=lambda vm: (not inventory.is_core(vm), vm.order))
    if action in FORWARD:
        return forward
    return list(reversed(forward))


def _machine_hostname():
    return socket.gethostname()


class Lab:
    def __init__(
        self,
        root,
        runner=None,
        inventory=None,
        platform=None,
        sleep=None,
        opener=None,
        tailnet=None,
        http=None,
    ):
        self.root = Path(root)
        self.runner = runner or Runner()
        self.inventory = inventory or load_inventory(self.root / "vm" / "inventory.toml")
        self.platform = platform or sys.platform
        self._sleep_override = sleep is not None
        self.sleep = sleep or (lambda _seconds: None)
        self.opener = opener
        self.tailnet = tailnet or Tailnet()
        self.http = http or _http_status

    def current_host(self):
        return self.inventory.host_for_platform(self.platform, hostname=_machine_hostname())

    def is_local(self, vm):
        current = self.current_host()
        return current is not None and vm.host == current.name

    def vagrant_for(self, vm):
        write_machine(self.root, self.inventory, vm, self.http)
        return Vagrant(self.runner, machine_dir(self.root, vm.name))

    def registry(self):
        vm = self.inventory.require_registry()
        if not self.is_local(vm):
            raise StratvmError(f"{vm.name} is not on this machine.")
        vg = self.vagrant_for(vm)
        if vg.status() != "running":
            raise StratvmError(f"{vm.name} is not running. Run stratvm start {vm.name}.")
        return vg

    def prepare(self, vm):
        prepare(self.root, self.inventory)
        write_machine(self.root, self.inventory, vm, self.http)
        write_builder(self.root, self.inventory)

    def create(self, name, *, onboarding_key="", sync=True):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            return self._remote_action(vm, "create", onboarding_key, sync)
        self.require_ghcr_user(vm)
        vg = self.vagrant_for(vm)
        if vg.status() != "not_created":
            raise StratvmError(
                f"{vm.name} already exists. Run stratvm update {vm.name} or stratvm apply."
            )
        self._refresh_floating_box(vm)
        self._tailnet(vm, drop_connected=True)
        self.prepare(vm)
        vg = self.vagrant_for(vm)
        print(f"Creating {vm.name}.")
        vg.up(provision=False)
        if vm.sync == "copy":
            vg.rsync()
        self._upload_pat(vm, vg)
        if self.inventory.is_core(vm):
            self._install_inventory(vg)
        vg.provision("bootstrap")
        if self.inventory.is_registry(vm):
            restore(self, vm, vg)
        self._stage_if_needed(vm, vg, onboarding_key)
        vg.provision("stratvm")
        self._tailnet(vm, drop_connected=False)
        if self.inventory.is_core(vm):
            self._save_key(vm, vg)
        return self._sync_one(vm, sync=sync)

    def apply(self, group=None):
        from stratvm.profile import render_lab

        render_lab(self.root, self.inventory, self.http)
        current = self.current_host()
        if group:
            vms = ordered(self.inventory, self.inventory.group(group), "create")
        else:
            local = [
                vm for vm in self.inventory.vms if current is not None and vm.host == current.name
            ]
            vms = ordered(self.inventory, local, "create")
        if not vms:
            raise StratvmError("No VMs to apply on this machine.")
        for vm in vms:
            if not self.is_local(vm):
                print(f"{vm.name} is not on this machine.")
                continue
            status = self.vagrant_for(vm).status()
            if status == "not_created":
                self.create(vm.name)
            elif status == "running":
                self.update(vm.name)
            else:
                print(f"{vm.name} is {status}, so apply left it stopped.")
        return 0

    def update(self, name, *, onboarding_key="", sync=True):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            return self._remote_action(vm, "update", onboarding_key, sync)
        self.require_ghcr_user(vm)
        self.prepare(vm)
        vg = self.vagrant_for(vm)
        if vg.status() == "not_created":
            raise StratvmError(f"{vm.name} does not exist. Run stratvm create {vm.name}.")
        self._require_linked_backing(vm)
        print(f"Updating {vm.name}.")
        vg.up(provision=False)
        if vm.sync == "copy":
            vg.rsync()
        self._upload_pat(vm, vg)
        if self.inventory.is_core(vm):
            self._install_inventory(vg)
        self._ensure_image(vg)
        self._install_wrapper(vg)
        self._stage_if_needed(vm, vg, onboarding_key)
        vg.provision("stratvm")
        self._tailnet(vm, drop_connected=False)
        if self.inventory.is_core(vm):
            self._save_key(vm, vg)
        return self._sync_one(vm, sync=sync)

    def start(self, name):
        return self._power(name, "start")

    def stop(self, name):
        return self._power(name, "stop")

    def delete(self, name):
        return self._power(name, "delete")

    def restart(self, name):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            self._preflight(vm.host)
            return self._remote(vm, ["restart", vm.name], "")
        self.stop(name)
        self.start(name)
        self.sleep(5)
        self._restart_periphery([vm])
        self._wait_periphery(vm)
        return 0

    def pull_images(self, name):
        return self._guest_command(name, "pull-images")

    def update_containers(self, name):
        return self._guest_command(name, "update-containers")

    def _guest_command(self, name, command):
        vm = self.inventory.vm(name)
        if not self.is_local(vm):
            self._preflight(vm.host)
            return self._remote(vm, [command, vm.name], "")
        vg = self.vagrant_for(vm)
        state = vg.status()
        if state == "not_created":
            raise StratvmError(f"{vm.name} does not exist. Run stratvm create {vm.name}.")
        if state != "running":
            raise StratvmError(f"{vm.name} is not running. Run stratvm start {vm.name}.")
        result = vg.ssh(f"sudo stratvm guest {command}")
        if result.code != 0:
            raise StratvmError(result.detail(f"{command} failed on {vm.name}."))
        return 0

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

    def restart_group(self, group):
        vms = self.inventory.group(group)
        if not vms:
            raise StratvmError(f"No VMs in group {group}.")
        if not self.is_local(vms[0]):
            self._preflight(vms[0].host)
            return self._remote_host(
                self.inventory.hosts[vms[0].host],
                ["restart", "--group", group],
                "",
            )
        for vm in ordered(self.inventory, vms, "stop"):
            self.stop(vm.name)
        started = ordered(self.inventory, vms, "start")
        for vm in started:
            self.start(vm.name)
        self.sleep(5)
        self._restart_periphery(started)
        for vm in started:
            self._wait_periphery(vm)
        return 0

    def pull_images_group(self, group):
        return self._guest_group(group, "pull-images")

    def update_containers_group(self, group):
        return self._guest_group(group, "update-containers")

    def _guest_group(self, group, command):
        vms = ordered(self.inventory, self.inventory.group(group), "update")
        if not vms:
            raise StratvmError(f"No VMs in group {group}.")
        if not self.is_local(vms[0]):
            self._preflight(vms[0].host)
            return self._remote_host(
                self.inventory.hosts[vms[0].host],
                [command, "--group", group],
                "",
            )
        method = getattr(self, command.replace("-", "_"))
        for vm in vms:
            method(vm.name)
        return 0

    def relay_key(self, authorized_keys=None):
        admin = self.inventory.require_core()
        host = self.inventory.hosts[admin.host]
        if not host.relay:
            raise StratvmError(f"Set hosts.{host.name}.ssh in vm/inventory.toml.")
        key_dir = admin.secret_dir(self.root) / "komodo-relay"
        key_dir.mkdir(parents=True, exist_ok=True)
        private = key_dir / "id_ed25519"
        public = key_dir / "id_ed25519.pub"
        if not private.is_file():
            result = self.runner.run(
                [
                    "ssh-keygen",
                    "-t",
                    "ed25519",
                    "-N",
                    "",
                    "-f",
                    str(private),
                    "-C",
                    "komodo-relay",
                ],
                check=False,
            )
            if result.code != 0 or not public.is_file():
                raise StratvmError(result.detail("Could not generate the Komodo relay key."))
            private.chmod(0o600)
        current = self.current_host()
        known_lines = []
        reachable = set()
        for item in self.inventory.hosts.values():
            if not item.relay:
                continue
            scan_host = item.relay.split("@", 1)[1] if "@" in item.relay else item.relay
            scanned = self.runner.run(["ssh-keyscan", "-T", "5", scan_host], check=False)
            if scanned.code != 0 or not scanned.out.strip():
                if current is not None and item.name == current.name:
                    raise StratvmError(
                        scanned.detail(f"Could not collect the host key for {scan_host}.")
                    )
                print(f"Could not collect the host key for {scan_host}. Skipping {item.name}.")
                continue
            text = scanned.out if scanned.out.endswith("\n") else scanned.out + "\n"
            known_lines.append(text)
            reachable.add(item.name)
        known = key_dir / "known_hosts"
        known.write_text("".join(known_lines))
        known.chmod(0o644)
        pub = public.read_text().strip()
        root = shlex.quote(str(self.root))
        forced = f"cd {root} && PATH={GATE_PATH} .venv/bin/stratvm host gate"
        line = f'restrict,command="{forced}" {pub}'
        destination = Path(authorized_keys or Path.home() / ".ssh" / "authorized_keys")
        _install_authorized_key(destination, line, pub)
        for item in self.inventory.hosts.values():
            if not item.repo or not item.ssh:
                continue
            if current is not None and item.name == current.name:
                continue
            if item.name not in reachable:
                continue
            if not self._install_remote_key(item, pub):
                print(f"{item.name} is not reachable, so the relay key was not installed there.")
        print(f"Relay key is in {key_dir}.")
        return 0

    def _install_remote_key(self, host, pub):
        root = shlex.quote(host.repo)
        forced = f"cd {root} && PATH={GATE_PATH} .venv/bin/stratvm host gate"
        line = f'restrict,command="{forced}" {pub}'
        blob = pub.split()[1] if len(pub.split()) > 1 else pub
        script = "\n".join(
            [
                "set -eu",
                'dest="$HOME/.ssh/authorized_keys"',
                'mkdir -p "$HOME/.ssh"',
                'chmod 700 "$HOME/.ssh"',
                'touch "$dest"',
                f"line={shlex.quote(line)}",
                f"blob={shlex.quote(blob)}",
                'if grep -qxF "$line" "$dest"; then',
                '  echo "Relay key already in $dest."',
                "  exit 0",
                "fi",
                'grep -vF "$blob" "$dest" > "$dest.tmp" || true',
                'printf "%s\\n" "$line" >> "$dest.tmp"',
                'mv "$dest.tmp" "$dest"',
                'chmod 600 "$dest"',
                'echo "Installed the relay key in $dest."',
                "",
            ]
        )
        result = self.runner.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host.ssh, "bash", "-s"],
            input=script,
            check=False,
        )
        if result.code != 0:
            return False
        if result.out.strip():
            print(result.out, end="" if result.out.endswith("\n") else "\n")
        return True

    def gate(self, command=None, invoke=None):
        if command is None:
            command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
        current = self.current_host()
        if current is None:
            raise StratvmError("This machine is not an inventory host.")
        parts = accepted_gate(command, self.inventory, current.name)
        if invoke is None:
            from stratvm.cli import main

            invoke = main
        return invoke(["host", *parts])

    def sync_stacks(self, server="", redeploy=False):
        if not self.inventory.lab.core_vm:
            return 0
        admin = self.inventory.require_core()
        if not self.is_local(admin):
            return 0
        vg = self.vagrant_for(admin)
        if vg.status() != "running":
            print(f"{admin.name} is not running, so stacks were not synced.")
            return 0
        command = "sudo stratvm guest sync-stacks"
        if server:
            command += " --server " + shlex.quote(server)
        if redeploy:
            command += " --redeploy"
        result = vg.ssh(command)
        if server and result.code != 0 and _guest_lacks_server_flag(result):
            print("The guest stratvm has no --server flag, so every stack server was synced.")
            result = vg.ssh("sudo stratvm guest sync-stacks")
        if result.code != 0:
            raise StratvmError(result.detail("Komodo stack sync failed."))
        return 0

    def open_argv(self, name):
        vm = self.inventory.vm(name)
        inner = f"cd {self.inventory.lab.guest.work_dir} && exec bash -l"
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
            os.chdir(machine_dir(self.root, vm.name))
        os.execvp(argv[0], argv)

    def open_browser(self, name):
        vm = self.inventory.vm(name)
        urls = vm_urls(self.root, self.inventory, vm)
        if not urls:
            raise StratvmError(f"No URLs for {vm.name}.")
        for url in urls:
            print(url)
            self._open_url(url)
        return 0

    def box_status(self):
        current = self.current_host()
        if current is None:
            raise StratvmError("This machine is not an inventory host.")
        rows = []
        for vm in self.inventory.vms:
            if vm.host != current.name:
                continue
            meta = _read_box_meta(machine_dir(self.root, vm.name))
            rows.append(
                {
                    "name": vm.name,
                    "state": self.vagrant_for(vm).status(),
                    "box": meta.get("name") or "",
                    "version": meta.get("version") or "",
                }
            )
        print(json.dumps({"vms": rows}, indent=2))
        return 0

    def artifacts(self, name=""):
        if name:
            self.inventory.vm(name)
        admin = self.inventory.require_core()
        registry = self.inventory.require_registry()
        if not self.is_local(admin):
            self._preflight(admin.host)
            args = ["artifacts", name] if name else ["artifacts"]
            return self._remote_capture(admin.host, args)
        self.start(admin.name)
        if self.is_local(registry):
            self.start(registry.name)
        else:
            self._preflight(registry.host)
            self._remote(registry, ["start", registry.name], "")
        command = "sudo stratvm guest artifacts"
        if name:
            command += " --vm " + shlex.quote(name)
        result = self.vagrant_for(admin).ssh(command)
        if result.code != 0:
            raise StratvmError(result.detail(f"artifacts failed on {admin.name}."))
        if result.out:
            print(result.out, end="" if result.out.endswith("\n") else "\n")
        return 0

    def view(self):
        current = self.current_host()
        print("Vagrant guests on this machine:")
        for vm in self.inventory.vms:
            if current is None or vm.host != current.name:
                continue
            try:
                status = self.vagrant_for(vm).status()
            except StratvmError as exc:
                status = str(exc)
            print(f"  {vm.name}: {status}")
        return 0

    def status(self):
        current = self.current_host()
        rows = []
        apps = []
        urls = []
        peers = self._tailnet_peers()
        for vm in self.inventory.vms:
            if current is None or vm.host != current.name:
                continue
            try:
                state = self.vagrant_for(vm).status()
            except StratvmError:
                state = "unknown"
            tailscale = "--"
            if state == "running":
                tailscale = "connected" if _on_tailnet(peers, vm.hostname) else "--"
                apps.extend(self._guest_apps(vm))
                urls.extend((vm.name, url) for url in vm_urls(self.root, self.inventory, vm))
            rows.append((vm.name, state, tailscale))
        print(self.inventory.lab.title)
        print()
        _print_table(("VM", "STATE", "TAILSCALE"), rows)
        print()
        print("APPLICATIONS")
        if apps:
            _print_table(("VM", "APP", "STATE"), apps, header=False)
        else:
            print("--")
        print()
        print("URLS")
        if urls:
            _print_table(("VM", "URL"), urls, header=False)
        else:
            print("--")
        return 0

    def _tailnet_peers(self):
        cli = tailscale_cli()
        if not cli:
            return None
        result = self.runner.run([cli, "status"], check=False)
        if result.code != 0:
            return None
        return _tailnet_names(result.out)

    def _guest_apps(self, vm):
        vg = self.vagrant_for(vm)
        result = vg.ssh(
            "sudo docker ps --format "
            "'{{.Label \"com.docker.compose.service\"}}\\t{{.Names}}\\t{{.State}}'"
        )
        if result.code != 0:
            return [(vm.name, "--", "--")]
        rows = []
        for line in result.out.splitlines():
            service, _sep, rest = line.partition("\t")
            name, _sep, state = rest.partition("\t")
            app = service.strip() or name.strip()
            if not app:
                continue
            rows.append((vm.name, app, (state.strip() or "running")))
        return rows or [(vm.name, "--", "--")]

    def _group(self, action, group, onboarding_key):
        vms = self._owned(group, action)
        if vms is None:
            return 0
        key = onboarding_key
        for vm in vms:
            getattr(self, action)(
                vm.name,
                onboarding_key=key if not self.inventory.is_core(vm) else "",
                sync=False,
            )
            if self.inventory.is_core(vm) and not key:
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
        vms = ordered(self.inventory, self.inventory.group(group), action)
        if not vms:
            raise StratvmError(f"No VMs in group {group}.")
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
            else:
                print(f"Deleting {vm.name}.")
                if self.inventory.is_registry(vm):
                    snapshot(self, vm, vg, status)
                vg.destroy()
            self._tailnet(vm, drop_connected=True)
            return 0
        if status == "not_created":
            raise StratvmError(f"{vm.name} does not exist. Run stratvm create {vm.name}.")
        if action == "start":
            if status == "running":
                print(f"{vm.name} is already running.")
            else:
                self._require_linked_backing(vm)
                print(f"Starting {vm.name}.")
                vg.up(provision=False)
            if self.inventory.is_registry(vm):
                self._ensure_registry(vm, vg)
            return 0
        if status != "running":
            print(f"{vm.name} is already stopped.")
            return 0
        print(f"Stopping {vm.name}.")
        vg.halt()
        return 0

    def _restart_periphery(self, vms):
        for vm in vms:
            if self.inventory.is_core(vm) or not self.is_local(vm):
                continue
            if not self.inventory.lab.core_vm:
                continue
            vg = self.vagrant_for(vm)
            if vg.status() != "running":
                continue
            vg.ssh(f"sudo docker restart {self.inventory.lab.guest.container('periphery')}")

    def _wait_periphery(self, vm, attempts=PERIPHERY_POLLS):
        if self.inventory.is_core(vm) or not self.is_local(vm):
            return
        if not self.inventory.lab.core_vm:
            return
        vg = self.vagrant_for(vm)
        command = (
            "sudo docker ps --filter name="
            f"{self.inventory.lab.guest.container('periphery')} --format '{{{{.Status}}}}'"
        )
        for _ in range(attempts):
            result = vg.ssh(command)
            if result.code == 0 and result.out.strip().startswith("Up"):
                return
            self.sleep(2)
        raise StratvmError(f"Periphery on {vm.name} did not report Up.")

    def _stage_if_needed(self, vm, vg, onboarding_key):
        if self.inventory.is_core(vm) or not self.inventory.lab.core_vm:
            return
        key = onboarding_key or self._admin_key()
        if not key:
            return
        result = vg.ssh("sudo tee /run/komodo-onboarding-key >/dev/null", input=key.strip() + "\n")
        if result.code != 0:
            raise StratvmError(f"Could not stage the onboarding key on {vm.name}.")
        vg.ssh("sudo chmod 600 /run/komodo-onboarding-key")

    def _save_key(self, vm, vg):
        result = vg.ssh("sudo cat /run/komodo-onboarding-key.return")
        key = result.out.strip()
        if result.code != 0 or not key:
            return
        vg.ssh("sudo rm -f /run/komodo-onboarding-key.return")
        path = vm.secret_dir(self.root) / "komodo.env"
        upsert(path, "KOMODO_ONBOARDING_KEY", key)
        path.chmod(0o600)
        print(f"Saved the Komodo onboarding key to {path}.")

    def _admin_key(self):
        if not self.inventory.lab.core_vm:
            return ""
        admin = self.inventory.require_core()
        path = admin.secret_dir(self.root) / "komodo.env"
        return load(path).get("KOMODO_ONBOARDING_KEY", "")

    def require_ghcr_user(self, vm):
        lab = self.inventory.lab
        source, _image = lab.stratvm_for(vm)
        if source != "ghcr" or lab.ghcr_user:
            return
        token = lab.token_path(self.root)
        if has_token(token):
            raise StratvmError(
                f"{token} holds a token, so set {lab.key('ghcr_user')} in vm/inventory.toml."
            )

    def _upload_pat(self, vm, vg):
        source, _image = self.inventory.lab.stratvm_for(vm)
        if source != "ghcr":
            return
        pat = self.inventory.lab.token_path(self.root)
        if not has_token(pat):
            return
        token = self.inventory.lab.guest.ghcr_token
        tmp = f"/tmp/{Path(token).name}"
        vg.upload(pat, tmp)
        result = vg.ssh(f"sudo install -m 600 -o root -g root {tmp} {token} && sudo rm -f {tmp}")
        if result.code != 0:
            raise StratvmError(f"Could not install the GHCR token on {vm.name}.")

    def _install_inventory(self, vg):
        source = self.root / "vm" / "inventory.toml"
        if not source.is_file():
            raise StratvmError(f"Missing {source}.")
        work = self.inventory.lab.guest.work_dir
        command = f"sudo mkdir -p {work}/vm && sudo tee {work}/vm/inventory.toml >/dev/null"
        result = vg.ssh(command, input=source.read_text())
        if result.code != 0:
            raise StratvmError(result.detail("Could not install the inventory on the admin guest."))

    def _ensure_image(self, vg):
        result = vg.ssh("sudo bash -lc " + shlex.quote(image_script(self.inventory)))
        if result.code != 0:
            raise StratvmError(result.detail("Could not prepare the stratvm image."))

    def _install_wrapper(self, vg):
        script = wrapper_script(self.inventory)
        result = vg.ssh(
            "sudo tee /usr/local/bin/stratvm >/dev/null && sudo chmod 755 /usr/local/bin/stratvm",
            input=script,
        )
        if result.code != 0:
            raise StratvmError(result.detail("Could not install the guest stratvm wrapper."))

    def _refresh_floating_box(self, vm):
        box = self.inventory.floating_lab_box(vm)
        if box:
            update_local_box(self, vm, box)

    def _require_linked_backing(self, vm):
        missing = _missing_linked_backing(machine_dir(self.root, vm.name))
        if missing is not None:
            raise StratvmError(
                f"The backing file {missing} for {vm.name} is missing. "
                f"Run stratvm create {vm.name}."
            )

    def _preflight(self, host_name):
        if not self.inventory.lab.core_vm:
            return
        admin = self.inventory.require_core()
        if host_name == admin.host or not self.is_local(admin):
            return
        result = self.runner.run(["tailscale", "status"], check=False)
        if result.code != 0 or admin.hostname not in result.out:
            raise StratvmError(
                f"{admin.hostname} is not on the tailnet. "
                f"Start {admin.name} before using the {host_name} VMs."
            )

    def _require_remote(self, host):
        if not host.ssh or not host.repo:
            raise StratvmError(
                f"Set hosts.{host.name}.ssh and hosts.{host.name}.repo in vm/inventory.toml."
            )

    def _remote_vm_dir(self, host, vm):
        return machine_dir(self.root.__class__(host.repo), vm.name)

    def _remote_action(self, vm, action, onboarding_key, sync):
        self._preflight(vm.host)
        relay = onboarding_key if not self.inventory.is_core(vm) else ""
        self._remote(vm, [action, vm.name], relay)
        return self._sync_one(vm, sync=sync)

    def _sync_one(self, vm, *, sync):
        if not sync or self.inventory.is_core(vm) or self.inventory.is_registry(vm):
            return 0
        if not self.inventory.lab.core_vm:
            return 0
        return self.sync_stacks(server=vm.hostname)

    def _tailnet(self, vm, *, drop_connected):
        self.tailnet.cleanup(
            self.root,
            vm,
            self.inventory.lab.tailnet,
            drop_connected=drop_connected,
        )

    def _ensure_registry(self, vm, vg):
        listed = self._registry_containers(vg)
        containers = registry_containers(self.inventory)
        missing = [name for name in containers if name not in listed]
        if missing:
            names = ", ".join(missing)
            verb = "is" if len(missing) == 1 else "are"
            raise StratvmError(
                f"{names} {verb} missing on {vm.name}. Run stratvm-update-and-wait-{vm.name}."
            )
        stopped = [
            name
            for name, state in listed.items()
            if name in containers and not state.lower().startswith("up")
        ]
        if stopped:
            command = "sudo docker start " + " ".join(shlex.quote(name) for name in stopped)
            started = vg.ssh(command, check=False)
            if started.code != 0:
                raise StratvmError(started.detail("Could not start the registry containers."))
        base = self.inventory.lab.registry_url
        targets = (f"{base}/v2/", self.inventory.lab.pypi_url)
        for _ in range(REGISTRY_READY_POLLS):
            if all(self.http(url) == 200 for url in targets):
                return
            self._pause(2)
        raise StratvmError("The registry did not answer.")

    def _registry_containers(self, vg):
        command = "sudo docker ps -a --format '{{.Names}}\t{{.Status}}'"
        result = None
        for _ in range(REGISTRY_READY_POLLS):
            result = vg.ssh(command, check=False)
            if result.code == 0:
                return _container_states(result.out)
            self._pause(2)
        raise StratvmError(result.detail("Could not list registry containers."))

    def _pause(self, seconds):
        if self._sleep_override:
            self.sleep(seconds)
            return
        time.sleep(seconds)

    def _remote_capture(self, host_name, args):
        host = self.inventory.hosts[host_name]
        self._require_remote(host)
        print(f"Running {' '.join(args)} on {host.name}.")
        result = run_remote(self.runner, host.ssh, host.repo, args, None)
        if result.code != 0:
            raise StratvmError(result.detail(f"{' '.join(args)} failed on {host.name}."))
        if result.out:
            print(result.out, end="" if result.out.endswith("\n") else "\n")
        return 0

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
            raise StratvmError(result.detail(f"{' '.join(args)} failed on {host.name}."))
        return 0

    def _open_url(self, url):
        if self.opener is not None:
            self.opener(url)
            return
        if sys.platform == "darwin":
            self.runner.run(["open", url], check=True)
            return
        self.runner.run(["xdg-open", url], check=True)


def _qcow_backing(image):
    """Backing path stored in a qcow2 header, or None when the image has none."""
    try:
        with image.open("rb") as handle:
            header = handle.read(20)
            if len(header) < 20 or header[:4] != _QCOW_MAGIC:
                return None
            offset, size = struct.unpack(">QI", header[8:20])
            if offset == 0 or size == 0 or size > _QCOW_BACKING_MAX:
                return None
            handle.seek(offset)
            raw = handle.read(size)
    except OSError:
        return None
    if len(raw) != size:
        return None
    path = Path(raw.decode("utf-8", "surrogateescape"))
    if not path.is_absolute():
        path = image.parent / path
    return path


def _missing_linked_backing(machine):
    qemu = machine / ".vagrant" / "machines" / "default" / "qemu"
    for image in sorted(qemu.glob("*/linked-box*.img")):
        backing = _qcow_backing(image)
        if backing is not None and not backing.is_file():
            return backing
    return None


def accepted_gate(command, inventory, host_name):
    try:
        parts = shlex.split(command or "")
    except ValueError as exc:
        raise StratvmError(f"Could not parse the relay command. {exc}") from exc
    key_stdin = False
    if parts[-1:] == ["--key-stdin"]:
        key_stdin = True
        parts = parts[:-1]
    if parts == ["box-status"] and not key_stdin:
        return parts
    if parts == ["registry", "backup"] and not key_stdin:
        registry = inventory.lab.registry_vm
        if not registry or inventory.vm(registry).host != host_name:
            raise StratvmError(f"Refused relay command {command!r}.")
        return parts
    if len(parts) != 2 or parts[0] not in GATE_ACTIONS:
        raise StratvmError(f"Refused relay command {command!r}.")
    if key_stdin and parts[0] not in {"create", "update"}:
        raise StratvmError(f"Refused relay command {command!r}.")
    vm = inventory.vm(parts[1])
    if inventory.is_core(vm) or vm.host != host_name:
        raise StratvmError(f"Refused relay command {command!r}.")
    if parts[0] in {"release", "refresh"} and vm.name not in release_names(inventory):
        raise StratvmError(f"Refused relay command {command!r}.")
    if key_stdin:
        return [*parts, "--key-stdin"]
    return parts


def _http_status(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except OSError:
        return 0


def _container_states(text):
    found = {}
    for line in text.splitlines():
        name, sep, status = line.strip().partition("\t")
        if sep and name:
            found[name] = status.strip()
    return found


def _read_box_meta(machine):
    root = Path(machine) / ".vagrant" / "machines" / "default"
    if not root.is_dir():
        return {}
    for path in sorted(root.glob("*/box_meta")):
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            return {"name": data.get("name") or "", "version": data.get("version") or ""}
    return {}


def _install_authorized_key(path, line, pub):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text() if path.is_file() else ""
    if line in text.splitlines():
        print(f"Relay key already in {path}.")
        return
    blob = pub.split()[1] if len(pub.split()) > 1 else pub
    kept = [item for item in text.splitlines() if blob not in item]
    kept.append(line)
    path.write_text("\n".join(kept) + "\n")
    path.chmod(0o600)
    print(f"Installed the relay key in {path}.")


def _print_table(headers, rows, *, header=True):
    widths = [len(item) for item in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    if header:
        print("  ".join(item.ljust(widths[index]) for index, item in enumerate(headers)).rstrip())
    for row in rows:
        print("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)).rstrip())


def _tailnet_names(text):
    names = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        host = parts[1].split(".", 1)[0]
        offline = any(part.lower() == "offline" for part in parts[2:])
        if host and not offline:
            names.add(host)
    return names


def _on_tailnet(peers, hostname):
    if not peers:
        return False
    if hostname in peers:
        return True
    prefix = f"{hostname}-"
    return any(name.startswith(prefix) and name[len(prefix) :].isdigit() for name in peers)
