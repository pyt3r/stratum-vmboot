"""Shared fakes and builders for the stratvm tests."""

import shutil
from pathlib import Path

from stratvm.errors import StratvmError
from stratvm.inventory import load_inventory
from stratvm.run import Result

FIXTURES = Path(__file__).resolve().parent / "fixtures"
INVENTORY = load_inventory(FIXTURES / "inventory.toml")
STAMP = "20261128130512"
SSH_CONFIG = "Host default\n  HostName 127.0.0.1\n  User vagrant\n"
REGISTRY_SERVICES = ("tailscale", "routes", "boxes", "pypi", "images", "catalog")
OK = Result(0, "", "")


def ok(out=""):
    return Result(0, out, "")


def fail(err="failed", code=1):
    return Result(code, "", err)


def status(state):
    return ok(f"1,default,state,{state}\n")


def argv(call):
    return " ".join(call["args"])


def machine(call):
    return Path(call["cwd"]).name if call["cwd"] else ""


def ssh_text(call):
    return call["args"][3] if call["args"][:3] == ["vagrant", "ssh", "-c"] else ""


def registry_lines(*, exited=False, missing=()):
    state = "Exited (0) 1 minute ago" if exited else "Up 3 seconds"
    names = [f"lab-{service}-1" for service in REGISTRY_SERVICES]
    return "".join(f"{name}\t{state}\n" for name in names if name not in missing)


class FakeRunner:
    """Records every command and answers through `handler(args, input, cwd)`."""

    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler or (lambda *_args: OK)

    def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
        self.calls.append(
            {"args": list(args), "input": input, "cwd": cwd, "env": env, "stream": stream}
        )
        result = self.handler(list(args), input, cwd)
        if check and result.code != 0:
            raise StratvmError(result.err or result.out or "failed")
        return result

    def find(self, text):
        """Calls whose joined command line contains `text`."""
        return [call for call in self.calls if text in argv(call)]

    def index(self, text):
        """Position of the first call containing `text`."""
        for position, call in enumerate(self.calls):
            if text in argv(call):
                return position
        raise AssertionError(f"no call contains {text!r}")

    def machines(self, verb):
        """Names of the machines that received `vagrant <verb>`, in order."""
        return [machine(call) for call in self.calls if call["args"][:2] == ["vagrant", verb]]

    def ssh(self, name=None):
        """Commands sent through `vagrant ssh`, optionally for one machine."""
        return [
            ssh_text(call)
            for call in self.calls
            if ssh_text(call) and (name is None or machine(call) == name)
        ]


class FakeVagrant(FakeRunner):
    """A host whose VMs keep their state across up, halt, and destroy.

    `on(text, result)` overrides any command containing `text`. The result may be a
    `Result`, an output string, or a callable `(args, input, cwd)`. The latest rule wins.
    """

    TRANSITIONS = {"up": "running", "halt": "poweroff", "destroy": "not_created"}

    def __init__(self, states=None, *, default="not_created", boxes=""):
        super().__init__(self._handle)
        self.states = dict(states or {})
        self.default = default
        self.boxes = boxes
        self.rules = []

    def on(self, text, result):
        self.rules.insert(0, (text, result))
        return self

    def state(self, name):
        return self.states.get(name, self.default)

    def _handle(self, args, input, cwd):
        line = " ".join(args)
        for text, result in self.rules:
            if text in line:
                if callable(result):
                    return result(args, input, cwd)
                return ok(result) if isinstance(result, str) else result
        if args[0] != "vagrant":
            return OK
        name = Path(cwd).name if cwd else ""
        verb = args[1]
        if verb == "status":
            return status(self.state(name))
        if verb in self.TRANSITIONS:
            self.states[name] = self.TRANSITIONS[verb]
        elif verb == "box" and args[2] == "list":
            return ok(self.boxes)
        elif verb == "ssh-config":
            return ok(SSH_CONFIG)
        elif verb == "ssh" and "docker ps" in args[3]:
            return ok(registry_lines() if ".Names" in args[3] else "Up 2 seconds\n")
        return OK


class RecordingTailnet:
    def __init__(self):
        self.calls = []

    def cleanup(self, root, vm, tailnet, *, drop_connected=False):
        self.calls.append({"vm": vm.name, "tailnet": tailnet, "drop_connected": drop_connected})


def copy_tree(root):
    vm = Path(root) / "vm"
    vm.mkdir(parents=True)
    shutil.copy(FIXTURES / "inventory.toml", vm / "inventory.toml")
    shutil.copytree(FIXTURES / "secrets-template", vm / "secrets-template")
    inventory = load_inventory(vm / "inventory.toml")
    for item in inventory.vms:
        (vm / "machines" / item.name).mkdir(parents=True)
    return inventory


def edit_inventory(root, old, new):
    path = Path(root) / "vm" / "inventory.toml"
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def switch_to_public(root):
    edit_inventory(root, 'source = "registry"', 'source = "public"')


def write_file(path, text=""):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def write_project(root, name, version):
    return write_file(
        Path(root) / "pyproject.toml", f'[project]\nname = "{name}"\nversion = "{version}"\n'
    )


def write_projects(root):
    """Create the projects that the fixture inventory publishes."""
    root = Path(root)
    write_project(root, "lab", "0.1.0")
    write_project(root / "tool-package", "tool-package", "0.1.3")
    write_project(root.parent / "apps" / "app-package", "app-package", "0.1.6")
    (root.parent / "apps" / "web" / "app").mkdir(parents=True, exist_ok=True)


def dist_names(dist, version):
    return (f"{dist}-{version}-py3-none-any.whl", f"{dist}-{version}.tar.gz")
