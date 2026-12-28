"""vmboot host, guest, and the in-network HTTP helper."""

import argparse
import sys

from vmboot.errors import VmbootError
from vmboot.guest.komodo import file_nonempty, serve_http
from vmboot.guest.roles import (
    GuestPaths,
    guest_artifacts,
    pull_images,
    relay,
    ssh_relay,
    sync_guest_stacks,
    update_containers,
    update_guest,
)
from vmboot.host.backup import Backup
from vmboot.host.boxes import Boxes
from vmboot.host.hook import install_tools, session_start
from vmboot.host.ops import Lab
from vmboot.host.pipeline import Pipeline
from vmboot.host.publish import Publisher, stage_package, utc_stamp
from vmboot.host.tailnet_client import provision_client
from vmboot.host.tasks import write_tasks
from vmboot.inventory import find_root, load_inventory
from vmboot.profile import init_lab, render_lab
from vmboot.run import Runner


def _lab():
    return Lab(find_root())


def _key_from_stdin(enabled):
    if not enabled:
        return ""
    return sys.stdin.read().strip()


def _method(action):
    return action.replace("-", "_")


def _target(lab, action, args):
    key = _key_from_stdin(args.key_stdin)
    name = _method(action)
    if args.group:
        method = getattr(lab, f"{name}_group")
        if action in {"create", "update"}:
            return method(args.group, onboarding_key=key)
        return method(args.group)
    if not args.name:
        raise VmbootError("Name a VM, or pass --group.")
    method = getattr(lab, name)
    if action in {"create", "update"}:
        return method(args.name, onboarding_key=key)
    return method(args.name)


def _add_target(parser):
    parser.add_argument("name", nargs="?")
    parser.add_argument("--group")
    parser.add_argument("--key-stdin", action="store_true")


def _build_parser():
    parser = argparse.ArgumentParser(prog="vmboot")
    commands = parser.add_subparsers(dest="command", required=True)

    host = commands.add_parser("host")
    host_commands = host.add_subparsers(dest="host_command", required=True)
    host_help = {
        "create": "Create the VM, join the tailnet, and deploy stacks.",
        "update": "Sync files and bring the guest up to date.",
    }
    for name in (
        "create",
        "delete",
        "start",
        "stop",
        "update",
        "restart",
        "pull-images",
        "update-containers",
    ):
        _add_target(host_commands.add_parser(name, help=host_help.get(name)))
    host_commands.add_parser("relay-key")
    host_commands.add_parser("gate")
    host_commands.add_parser("box-status")
    artifacts = host_commands.add_parser("artifacts")
    artifacts.add_argument("name", nargs="?")
    host_commands.add_parser("open", help="SSH into the guest.").add_argument("name")
    open_browser = host_commands.add_parser("open-browser")
    open_browser.add_argument("name")
    host_commands.add_parser("view", help="Show Vagrant state for VMs on this machine.")
    host_commands.add_parser("install-tools")
    host_commands.add_parser("render")
    host_commands.add_parser("init", help="Write a one-VM starter inventory.")
    tailscale = host_commands.add_parser("tailscale-client")
    tailscale.add_argument("name")
    tailscale.add_argument("--tag")
    tailscale.add_argument("--provision-tag", default="")
    tailscale.add_argument("--scopes", default="")
    tailscale.add_argument("--like")
    tailscale.add_argument("--description")
    tailscale.add_argument("--provision-env")
    tailscale.add_argument("--out")
    tailscale.add_argument("--force", action="store_true")
    tailscale.add_argument("--dry-run", action="store_true")
    for name in ("release", "refresh"):
        sub = host_commands.add_parser(name)
        sub.add_argument("name")
    sync_host = host_commands.add_parser("sync-stacks")
    sync_host.add_argument("--server", default="")
    sync_host.add_argument("--redeploy", action="store_true")
    hook = host_commands.add_parser("hook")
    hook.add_argument("hook_name")
    tasks = host_commands.add_parser("tasks")
    tasks.add_argument("tasks_command")
    tasks.add_argument("--check", action="store_true")
    publish = host_commands.add_parser("publish")
    publish_commands = publish.add_subparsers(dest="publish_command", required=True)
    for name in ("python", "image"):
        sub = publish_commands.add_parser(name)
        sub.add_argument("name", nargs="?")
    registry = host_commands.add_parser("registry")
    registry_commands = registry.add_subparsers(dest="registry_command", required=True)
    registry_commands.add_parser("backup")
    box = host_commands.add_parser("box")
    box_commands = box.add_subparsers(dest="box_command", required=True)
    box_commands.add_parser("mirror-base")
    package = box_commands.add_parser("package")
    package.add_argument("layer")
    build = box_commands.add_parser("build", help="Build a box file without a registry VM.")
    build.add_argument("layer", choices=("base", "agent"))
    build.add_argument("--version", required=True)
    build.add_argument("--output", required=True)
    build.add_argument("--parent", default="", help="Parent .box file. The agent requires it.")
    build.add_argument("--image", default="", help="vmboot image to pull into the box.")

    guest = commands.add_parser("guest")
    guest_commands = guest.add_subparsers(dest="guest_command", required=True)
    update = guest_commands.add_parser("update")
    update.add_argument("--vm", required=True)
    guest_commands.add_parser("pull-images")
    guest_commands.add_parser("update-containers")
    report = guest_commands.add_parser("artifacts")
    report.add_argument("--vm", default="")
    report.add_argument("--json", action="store_true", dest="as_json")
    relay_guest = guest_commands.add_parser("relay")
    relay_guest.add_argument("relay_args", nargs=argparse.REMAINDER)
    sync_guest = guest_commands.add_parser("sync-stacks")
    sync_guest.add_argument("--server", default="")
    sync_guest.add_argument("--redeploy", action="store_true")

    stage = commands.add_parser("stage")
    stage.add_argument("package")
    stage.add_argument("--stamp", default="")

    internal = commands.add_parser("internal")
    internal_commands = internal.add_subparsers(dest="internal_command", required=True)
    internal_commands.add_parser("http")
    ssh = internal_commands.add_parser("ssh")
    ssh.add_argument("ssh_args", nargs=argparse.REMAINDER)
    nonempty = internal_commands.add_parser("nonempty")
    nonempty.add_argument("path")
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except VmbootError as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1


def _dispatch(args):
    if args.command == "internal":
        if args.internal_command == "http":
            return serve_http(sys.stdin.read())
        if args.internal_command == "ssh":
            return ssh_relay(args.ssh_args)
        return file_nonempty(args.path)
    if args.command == "guest":
        paths = GuestPaths()
        runner = Runner()
        if args.guest_command == "update":
            return update_guest(paths, runner, expect_vm=args.vm)
        if args.guest_command == "pull-images":
            return pull_images(paths, runner)
        if args.guest_command == "update-containers":
            return update_containers(paths, runner)
        if args.guest_command == "artifacts":
            return guest_artifacts(paths, runner, vm=args.vm, as_json=args.as_json)
        if args.guest_command == "relay":
            return relay(paths, runner, args.relay_args)
        return sync_guest_stacks(paths, runner, server=args.server, redeploy=args.redeploy)
    if args.command == "stage":
        root = find_root()
        inventory = load_inventory(root / "vm" / "inventory.toml")
        source = inventory.package_dir(root, args.package)
        _dest, version = stage_package(root, args.package, source, args.stamp or utc_stamp())
        print(version)
        return 0
    if args.command == "host" and args.host_command == "init":
        path = init_lab()
        print(path)
        return 0
    lab = _lab()
    command = args.host_command
    if command in {
        "create",
        "delete",
        "start",
        "stop",
        "update",
        "restart",
        "pull-images",
        "update-containers",
    }:
        return _target(lab, command, args)
    if command == "relay-key":
        return lab.relay_key()
    if command == "gate":
        return lab.gate()
    if command == "box-status":
        return lab.box_status()
    if command == "artifacts":
        return lab.artifacts(args.name or "")
    if command == "open":
        return lab.open(args.name)
    if command == "open-browser":
        return lab.open_browser(args.name)
    if command == "view":
        return lab.view()
    if command == "install-tools":
        return install_tools(lab.runner)
    if command == "render":
        return render_lab(lab.root, lab.inventory)
    if command == "tailscale-client":
        return provision_client(
            args.name,
            tag=args.tag or "",
            provision_tag=args.provision_tag,
            scopes=args.scopes,
            like=args.like or "",
            description=args.description or "",
            provision_env=args.provision_env,
            out=args.out,
            force=args.force,
            dry_run=args.dry_run,
            root=lab.root,
        )
    if command == "sync-stacks":
        return lab.sync_stacks(server=args.server, redeploy=args.redeploy)
    if command == "release":
        return Pipeline(lab).release(args.name)
    if command == "refresh":
        return Pipeline(lab).refresh(args.name)
    if command == "hook":
        if args.hook_name != "session-start":
            raise VmbootError(f"Unknown hook {args.hook_name}.")
        return session_start(lab)
    if command == "tasks":
        if args.tasks_command != "write":
            raise VmbootError(f"Unknown tasks command {args.tasks_command}.")
        root = find_root()
        write_tasks(root, load_inventory(root / "vm" / "inventory.toml"), check=args.check)
        return 0
    if command == "registry":
        if args.registry_command == "backup":
            return Backup(lab).run()
        raise VmbootError(f"Unknown registry command {args.registry_command}.")
    if command == "publish":
        publisher = Publisher(lab)
        if args.publish_command == "python":
            return publisher.python(args.name or "")
        if args.publish_command == "image":
            return publisher.image(args.name or "")
        raise VmbootError(f"Unknown publish command {args.publish_command}.")
    if command == "box":
        boxes = Boxes(lab)
        if args.box_command == "mirror-base":
            return boxes.mirror_base()
        if args.box_command == "package":
            if args.layer not in {"base", "agent"}:
                raise VmbootError("Package base or agent.")
            return boxes.package(args.layer)
        if args.box_command == "build":
            return boxes.build(
                args.layer,
                args.version,
                args.output,
                parent_file=args.parent,
                image=args.image,
            )
        raise VmbootError(f"Unknown box command {args.box_command}.")
    raise VmbootError(f"Unknown command {command}.")


if __name__ == "__main__":
    raise SystemExit(main())
