"""stratvm host, guest, and the in-network HTTP helper."""

import argparse
import sys

from stratvm.errors import StratvmError
from stratvm.guest.komodo import file_nonempty, serve_http
from stratvm.guest.roles import (
    GuestPaths,
    guest_artifacts,
    pull_images,
    relay,
    ssh_relay,
    sync_guest_stacks,
    update_containers,
    update_guest,
)
from stratvm.host.backup import Backup
from stratvm.host.boxes import Boxes
from stratvm.host.doctor import doctor, setup
from stratvm.host.hook import install_tools, session_start
from stratvm.host.ops import Lab
from stratvm.host.pipeline import Pipeline
from stratvm.host.publish import Publisher, stage_package, utc_stamp
from stratvm.host.tailnet_client import provision_client
from stratvm.host.tasks import write_tasks
from stratvm.inventory import find_root, load_inventory, validate_lab
from stratvm.profile import init_lab, render_lab
from stratvm.run import Runner

LIFECYCLE = (
    "create",
    "delete",
    "start",
    "stop",
    "update",
    "restart",
    "pull-images",
    "update-containers",
)
PUBLIC_COMMANDS = (
    "doctor",
    "setup",
    "init",
    "validate",
    "apply",
    "create",
    "delete",
    "start",
    "stop",
    "update",
    "restart",
    "pull-images",
    "update-containers",
    "open",
    "status",
    "view",
    "render",
    "tailscale-client",
)


class _Help(argparse.HelpFormatter):
    def _format_action(self, action):
        if isinstance(action, argparse._SubParsersAction):
            visible = [item for item in action._choices_actions if item.help != argparse.SUPPRESS]
            hidden = action._choices_actions
            action._choices_actions = visible
            try:
                return super()._format_action(action)
            finally:
                action._choices_actions = hidden
        if action.help == argparse.SUPPRESS:
            return ""
        return super()._format_action(action)


PUBLIC_HELP = {
    "doctor": "Check that this machine can create a VM.",
    "setup": "Install or configure host tools for this machine.",
    "init": "Write a one-VM starter inventory.",
    "validate": "Check vm/inventory.toml and report problems.",
    "apply": "Render, then create missing local VMs or update running ones.",
    "create": "Create the VM, join the tailnet, and deploy stacks.",
    "delete": "Destroy the VM.",
    "start": "Start the VM.",
    "stop": "Stop the VM.",
    "update": "Sync files and bring the guest up to date.",
    "restart": "Stop the VM, start it, and wait for Periphery.",
    "pull-images": "Pull images in a running guest.",
    "update-containers": "Pull, then recreate containers whose image id changed.",
    "open": "SSH into the guest.",
    "status": "Show VM state, Tailscale, guest apps, and URLs on this machine.",
    "view": "Show Vagrant state for VMs on this machine.",
    "render": "Rewrite profiles and assemble the guest tree.",
    "tailscale-client": "Provision that guest's Tailscale OAuth client.",
}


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
        raise StratvmError("Name a VM, or pass --group.")
    method = getattr(lab, name)
    if action in {"create", "update"}:
        return method(args.name, onboarding_key=key)
    return method(args.name)


def _add_target(parser):
    parser.add_argument("name", nargs="?")
    parser.add_argument("--group")
    parser.add_argument("--key-stdin", action="store_true")


def _ask(prompt, default=""):
    suffix = f" [{default}]" if default else ""
    raw = input(f"{prompt}{suffix}: ").strip()
    return raw or default


def _yes(prompt, default=False):
    hint = "Y/n" if default else "y/N"
    raw = input(f"{prompt} [{hint}]: ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes"}


def _init_from_args(args):
    interactive = sys.stdin.isatty() and not args.yes
    tailnet = args.tailnet
    platform = args.platform
    vm = args.vm
    host = args.host
    core = args.core
    if interactive:
        if not tailnet:
            tailnet = _ask("Tailnet name", "replace-with-tailnet")
        if not vm:
            vm = _ask("VM name", "dev")
        if core is None:
            core = _yes("Does this lab have a Komodo core?", False)
    if core is None:
        core = False
    path = init_lab(
        platform=platform or None,
        host=host or None,
        vm=vm or "dev",
        tailnet=None if not tailnet or tailnet == "replace-with-tailnet" else tailnet,
        core=bool(core),
    )
    print(path)
    return 0


def _add_init_flags(parser):
    parser.add_argument("--tailnet", default="")
    parser.add_argument("--platform", default="")
    parser.add_argument("--vm", default="")
    parser.add_argument("--host", default="")
    core = parser.add_mutually_exclusive_group()
    core.add_argument("--core", dest="core", action="store_true")
    core.add_argument("--no-core", dest="core", action="store_false")
    parser.set_defaults(core=None)
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip prompts and use flags or defaults.",
    )


def _add_tailscale_flags(parser):
    parser.add_argument("name")
    parser.add_argument("--tag")
    parser.add_argument("--provision-tag", default="")
    parser.add_argument("--scopes", default="")
    parser.add_argument("--like")
    parser.add_argument("--description")
    parser.add_argument("--provision-env")
    parser.add_argument("--out")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")


def _add_public_host_commands(commands):
    commands.add_parser("doctor", help=PUBLIC_HELP["doctor"])
    setup_parser = commands.add_parser("setup", help=PUBLIC_HELP["setup"])
    setup_parser.add_argument("target", nargs="?", default="")
    init = commands.add_parser("init", help=PUBLIC_HELP["init"])
    _add_init_flags(init)
    commands.add_parser("validate", help=PUBLIC_HELP["validate"])
    apply = commands.add_parser("apply", help=PUBLIC_HELP["apply"])
    apply.add_argument("--group")
    for name in LIFECYCLE:
        _add_target(commands.add_parser(name, help=PUBLIC_HELP.get(name)))
    commands.add_parser("open", help=PUBLIC_HELP["open"]).add_argument("name")
    commands.add_parser("status", help=PUBLIC_HELP["status"])
    commands.add_parser("view", help=PUBLIC_HELP["view"])
    commands.add_parser("render", help=PUBLIC_HELP["render"])
    tailscale = commands.add_parser("tailscale-client", help=PUBLIC_HELP["tailscale-client"])
    _add_tailscale_flags(tailscale)


def _add_lab_host_commands(commands):
    hidden = argparse.SUPPRESS
    commands.add_parser("relay-key", help=hidden)
    commands.add_parser("gate", help=hidden)
    commands.add_parser("box-status", help=hidden)
    artifacts = commands.add_parser("artifacts", help=hidden)
    artifacts.add_argument("name", nargs="?")
    open_browser = commands.add_parser("open-browser", help=hidden)
    open_browser.add_argument("name")
    commands.add_parser("install-tools", help=hidden)
    for name in ("release", "refresh"):
        sub = commands.add_parser(name, help=hidden)
        sub.add_argument("name")
    sync_host = commands.add_parser("sync-stacks", help=hidden)
    sync_host.add_argument("--server", default="")
    sync_host.add_argument("--redeploy", action="store_true")
    hook = commands.add_parser("hook", help=hidden)
    hook.add_argument("hook_name")
    tasks = commands.add_parser("tasks", help=hidden)
    tasks.add_argument("tasks_command")
    tasks.add_argument("--check", action="store_true")
    publish = commands.add_parser("publish", help=hidden)
    publish_commands = publish.add_subparsers(dest="publish_command", required=True)
    for name in ("python", "image"):
        sub = publish_commands.add_parser(name)
        sub.add_argument("name", nargs="?")
    registry = commands.add_parser("registry", help=hidden)
    registry_commands = registry.add_subparsers(dest="registry_command", required=True)
    registry_commands.add_parser("backup")
    box = commands.add_parser("box", help=hidden)
    box_commands = box.add_subparsers(dest="box_command", required=True)
    box_commands.add_parser("mirror-base")
    package = box_commands.add_parser("package")
    package.add_argument("layer")
    build = box_commands.add_parser("build", help="Build a box file without a registry VM.")
    build.add_argument("layer", choices=("base", "agent"))
    build.add_argument("--version", required=True)
    build.add_argument("--output", required=True)
    build.add_argument("--parent", default="", help="Parent .box file. The agent requires it.")
    build.add_argument("--image", default="", help="stratvm image to pull into the box.")


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="stratvm",
        description="Create and update a small lab of Vagrant VMs from one inventory file.",
        formatter_class=_Help,
    )
    public_metavar = "{" + ",".join((*PUBLIC_COMMANDS, "host", "guest")) + "}"
    commands = parser.add_subparsers(dest="command", required=True, metavar=public_metavar)
    _add_public_host_commands(commands)

    host = commands.add_parser(
        "host",
        help="Host commands. Public verbs also work without host.",
        formatter_class=_Help,
    )
    host_commands = host.add_subparsers(
        dest="host_command",
        required=True,
        metavar="{" + ",".join(PUBLIC_COMMANDS) + "}",
    )
    _add_public_host_commands(host_commands)
    _add_lab_host_commands(host_commands)

    guest = commands.add_parser("guest", help="Guest commands. These run inside a VM.")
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

    stage = commands.add_parser("stage", help=argparse.SUPPRESS)
    stage.add_argument("package")
    stage.add_argument("--stamp", default="")

    internal = commands.add_parser("internal", help=argparse.SUPPRESS)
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
    except StratvmError as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1


def _host_command(args):
    if args.command == "host":
        return args.host_command
    if args.command in {
        "doctor",
        "setup",
        "init",
        "validate",
        "apply",
        "open",
        "status",
        "view",
        "render",
        "tailscale-client",
        *LIFECYCLE,
    }:
        return args.command
    return ""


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
    command = _host_command(args)
    if command == "doctor":
        return doctor()
    if command == "setup":
        return setup(target=args.target or "")
    if command == "init":
        return _init_from_args(args)
    if command == "validate":
        return validate_lab(find_root())
    lab = _lab()
    if command in LIFECYCLE:
        return _target(lab, command, args)
    if command == "apply":
        return lab.apply(args.group)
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
    if command == "status":
        return lab.status()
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
            raise StratvmError(f"Unknown hook {args.hook_name}.")
        return session_start(lab)
    if command == "tasks":
        if args.tasks_command != "write":
            raise StratvmError(f"Unknown tasks command {args.tasks_command}.")
        root = find_root()
        write_tasks(root, load_inventory(root / "vm" / "inventory.toml"), check=args.check)
        return 0
    if command == "registry":
        if args.registry_command == "backup":
            return Backup(lab).run()
        raise StratvmError(f"Unknown registry command {args.registry_command}.")
    if command == "publish":
        publisher = Publisher(lab)
        if args.publish_command == "python":
            return publisher.python(args.name or "")
        if args.publish_command == "image":
            return publisher.image(args.name or "")
        raise StratvmError(f"Unknown publish command {args.publish_command}.")
    if command == "box":
        boxes = Boxes(lab)
        if args.box_command == "mirror-base":
            return boxes.mirror_base()
        if args.box_command == "package":
            if args.layer not in {"base", "agent"}:
                raise StratvmError("Package base or agent.")
            return boxes.package(args.layer)
        if args.box_command == "build":
            return boxes.build(
                args.layer,
                args.version,
                args.output,
                parent_file=args.parent,
                image=args.image,
            )
        raise StratvmError(f"Unknown box command {args.box_command}.")
    raise StratvmError(f"Unknown command {command or args.command}.")


if __name__ == "__main__":
    raise SystemExit(main())
