"""Guest-side fakes and builders for the stratvm tests."""

import json
from pathlib import Path

from helpers import FIXTURES, INVENTORY, OK, FakeRunner, fail, ok
from stratvm.guest.roles import GuestPaths
from stratvm.render import render_vm_env

REGISTRY_HOST = INVENTORY.lab.registry_host


def guest_paths(tmp_path, vm_name):
    paths = GuestPaths(
        work=tmp_path / "work",
        generated=tmp_path / "generated",
        secrets=tmp_path / "secrets",
        ghcr_token=tmp_path / "ghcr-token",
        komodo=tmp_path / "komodo",
        root=tmp_path / "root",
        stage_key=tmp_path / "stage",
        return_key=tmp_path / "return",
        slug="lab",
    )
    paths.generated.mkdir()
    paths.secrets.mkdir()
    paths.work.mkdir()
    (paths.work / "docker-admin").mkdir()
    (paths.generated / "vm.env").write_text(render_vm_env(INVENTORY, INVENTORY.vm(vm_name)))
    (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret\n")
    return paths


def set_vm_env(paths, **values):
    path = paths.generated / "vm.env"
    lines = []
    seen = set()
    for line in path.read_text().splitlines():
        key = line.split("=", 1)[0]
        if key in values:
            lines.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            lines.append(line)
    for key, value in values.items():
        if key not in seen:
            lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n")


def drop_vm_env(paths, *keys):
    path = paths.generated / "vm.env"
    kept = [line for line in path.read_text().splitlines() if line.split("=", 1)[0] not in keys]
    path.write_text("\n".join(kept) + "\n")


def write_admin_secrets(paths):
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\n"
    )


def write_stack(paths, name="app"):
    stacks = paths.work / "stacks"
    stacks.mkdir(exist_ok=True)
    (stacks / "list").write_text(f"stacks/{name}/compose.yaml\n")
    app = stacks / name
    app.mkdir(exist_ok=True)
    (app / "compose.yaml").write_text("name: hello\n")
    return app


def write_actions(paths, payload=None):
    manifest = paths.work / "komodo"
    manifest.mkdir(exist_ok=True)
    body = payload or {
        "scripts": {"run": "const command = ARGS.command;\n"},
        "actions": [
            {
                "name": "stratvm-start-dev",
                "script": "run",
                "arguments": {"server": "lab-admin", "command": "start dev"},
            }
        ],
        "procedures": [],
    }
    (manifest / "actions.json").write_text(json.dumps(body) + "\n")


def guest_handler(ps="tailscale Up\n"):
    def handle(args, _input, _cwd):
        if args[:2] == ["docker", "compose"] and "-q" in args:
            return ok("cid\n")
        if args[:4] == ["docker", "inspect", "--format", "{{.State.Pid}}"]:
            return ok("4242\n")
        if args[:2] == ["docker", "compose"] and "ps" in args:
            return ok(ps)
        return OK

    return handle


def guest_runner(ps="tailscale Up\n"):
    return FakeRunner(guest_handler(ps))


class KomodoHub:
    """Answers the Komodo Core calls an admin update makes."""

    def __init__(self, servers=None):
        self.urls = []
        self.bodies = []
        self.servers = servers or [{"name": "lab-dev", "id": "s1"}]

    def request(self, method, url, body, headers):
        self.urls.append(url)
        self.bodies.append(body)
        if url.endswith("/auth/login/LoginLocalUser"):
            return '{"jwt":"token"}'
        if url.endswith("/read/ListOnboardingKeys"):
            return "[]"
        if url.endswith("/write/CreateOnboardingKey"):
            return '{"private_key":"priv"}'
        if url.endswith("/read/ListImageRegistryAccounts"):
            return "[]"
        if url.endswith("/write/CreateImageRegistryAccount"):
            return '{"domain":"ghcr.io"}'
        if url.endswith("/write/UpdateImageRegistryAccount"):
            return '{"domain":"ghcr.io"}'
        if url.endswith("/read/ListServers"):
            return json.dumps(self.servers)
        if url.endswith("/read/GetServerState"):
            return '{"status":"Ok"}'
        if url.endswith("/read/ListStacks"):
            return "[]"
        if url.endswith("/write/CreateStack"):
            return '{"name":"hello-dev"}'
        if url.endswith("/write/UpdateStack"):
            return '{"name":"hello-dev"}'
        if "DeployStack" in url:
            return '{"success":true}'
        if url.endswith("/read/ListActions"):
            return "[]"
        if url.endswith("/write/CreateAction"):
            return '{"name":"start-dev"}'
        if url.endswith("/write/UpdateAction"):
            return '{"name":"start-dev"}'
        if url.endswith("/read/ListProcedures"):
            return "[]"
        if url.endswith("/write/CreateProcedure"):
            return '{"name":"stratvm-check-all"}'
        if url.endswith("/write/UpdateProcedure"):
            return '{"name":"stratvm-check-all"}'
        return "{}"


class Scripted:
    def __init__(self, routes):
        self.routes = list(routes)
        self.calls = []

    def request(self, method, url, body, headers):
        self.calls.append((url, json.loads(body) if body else None))
        for suffix, payload in self.routes:
            if url.endswith(suffix):
                return payload() if callable(payload) else payload
        return "{}"

    def urls(self):
        return [url for url, _body in self.calls]


def image_guest(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")
    run_dir = paths.komodo / "stacks" / "app"
    run_dir.mkdir(parents=True)
    (run_dir / "compose.yaml").write_text("name: hello\n")
    (run_dir / ".env").write_text("STRATVM_REGISTRY=registry.example\n")
    (paths.work / "images").write_text("hello:1\nextra:1\n")
    return paths


class ImageRunner(FakeRunner):
    def __init__(self, *, running=(), stack_running=False, refresh=(), versions=None, up=OK):
        super().__init__(self._handle)
        self.running = set(running)
        self.stack_running = stack_running
        self.refresh = set(refresh)
        self.pulled = set()
        self.versions = dict(versions or {})
        self.up = up

    def _version(self, image):
        pair = self.versions.get(image)
        if not pair:
            return ok("<no value>\n")
        before, after = pair
        chosen = after if image in self.pulled else before
        if chosen is None:
            return fail("missing")
        return ok(chosen + "\n")

    def _local(self, image):
        if image in self.pulled and image in self.refresh:
            return "new"
        if image in self.refresh:
            return "old"
        return "same"

    def _running(self, image):
        if image in self.refresh:
            return "old"
        return "same"

    def _image_for(self, container_id):
        if container_id == "cid-routes":
            return "caddy:1"
        if container_id == "cid-tailscale":
            return "tailscale:1"
        if container_id == "stack-hello":
            return "hello:1"
        return ""

    def _handle(self, args, _input, cwd):
        if args[:3] == ["docker", "image", "inspect"]:
            template = args[args.index("--format") + 1] if "--format" in args else ""
            if "image.version" in template:
                return self._version(args[-1])
            return ok(self._local(args[-1]) + "\n")
        if args[:2] == ["docker", "inspect"]:
            image = self._image_for(args[-1])
            if not image:
                return fail("missing")
            template = args[args.index("--format") + 1]
            if "Config.Image" in template:
                return ok(image + "\n")
            return ok(self._running(image) + "\n")
        if args[:2] == ["docker", "pull"]:
            self.pulled.add(args[-1])
            return OK
        if args[:2] == ["docker", "login"]:
            return OK
        if "config" in args and "--images" in args:
            if cwd and str(cwd).endswith("app"):
                return ok("hello:1\ncaddy:1\n")
            return ok("caddy:1\ntailscale:1\n")
        if "config" in args and "--format" in args:
            body = {
                "services": {
                    "tailscale": {"image": "tailscale:1"},
                    "routes": {"image": "caddy:1"},
                }
            }
            return ok(json.dumps(body))
        if "-q" in args and "ps" in args:
            if "-p" in args:
                return ok("stack-hello\n" if self.stack_running else "")
            service = args[-1]
            return ok(f"cid-{service}\n" if service in self.running else "")
        if "up" in args:
            return self.up
        return OK


def pulls(runner):
    return [call["args"][-1] for call in runner.calls if call["args"][:2] == ["docker", "pull"]]


def ups(runner):
    return [call["args"] for call in runner.calls if "up" in call["args"]]


def copy_inventory(paths):
    dest = Path(paths.work) / "vm"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "inventory.toml").write_text((FIXTURES / "inventory.toml").read_text())
