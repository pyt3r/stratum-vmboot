import json
from pathlib import Path

import pytest
from stratvm.errors import StratvmError
from stratvm.guest.roles import (
    GuestPaths,
    _pull_images,
    pull_images,
    relay,
    ssh_relay,
    sync_guest_stacks,
    update_containers,
    update_guest,
)
from stratvm.guest.stack import install_stack_files
from stratvm.inventory import load_inventory
from stratvm.render import render_vm_env
from stratvm.run import Result

ROOT = Path(__file__).resolve().parent / "fixtures"
FIXTURE = load_inventory(ROOT / "inventory.toml")
REGISTRY_HOST = FIXTURE.lab.registry_host


class FakeRunner:
    def __init__(self, ps="tailscale Up\n"):
        self.calls = []
        self.ps = ps

    def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
        self.calls.append(
            {"args": list(args), "input": input, "env": env, "cwd": cwd, "stream": stream}
        )
        if args[:2] == ["docker", "compose"] and "-q" in args:
            result = Result(0, "cid\n", "")
        elif args[:2] == ["docker", "compose"] and "ps" in args:
            result = Result(0, self.ps, "")
        else:
            result = Result(0, "", "")
        if check and result.code != 0:
            raise StratvmError("failed")
        return result


class FakeTransport:
    def __init__(self):
        self.urls = []
        self.bodies = []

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
        if url.endswith("/read/ListServers"):
            return '[{"name":"lab-dev","id":"s1"}]'
        if url.endswith("/read/ListStacks"):
            return "[]"
        if url.endswith("/write/CreateStack"):
            return '{"name":"hello-dev"}'
        if url.endswith("/read/ListActions"):
            return "[]"
        if url.endswith("/write/CreateAction"):
            return '{"name":"start-dev"}'
        return "{}"


def guest_paths(tmp_path, vm_name):
    inventory = load_inventory(ROOT / "inventory.toml")
    paths = GuestPaths(
        work=tmp_path / "work",
        generated=tmp_path / "generated",
        secrets=tmp_path / "secrets",
        ghcr_token=tmp_path / "ghcr-token",
        komodo=tmp_path / "komodo",
        stage_key=tmp_path / "stage",
        return_key=tmp_path / "return",
        slug="lab",
    )
    paths.generated.mkdir()
    paths.secrets.mkdir()
    paths.work.mkdir()
    (paths.work / "docker-admin").mkdir()
    (paths.generated / "vm.env").write_text(render_vm_env(inventory, inventory.vm(vm_name)))
    (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret\n")
    return paths


def test_admin_update_mints_a_key_and_starts_the_hub(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\n"
    )
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")
    hello = stacks / "app"
    hello.mkdir()
    (hello / "compose.yaml").write_text("name: hello\n")
    paths.ghcr_token.write_text("token\n")
    runner = FakeRunner()
    transport = FakeTransport()
    assert update_guest(paths, runner, transport=transport, attempts=1) == 0
    hub = [
        call
        for call in runner.calls
        if call["args"][:2] == ["docker", "compose"] and "--profile" in call["args"]
    ]
    assert hub and "hub" in hub[0]["args"]
    assert paths.return_key.read_text().strip() == "priv"
    assert "KOMODO_ONBOARDING_KEY=priv" in (paths.secrets / "komodo.env").read_text()
    written = (paths.komodo / "stacks" / "app" / ".env").read_text()
    assert written == (
        f"STRATVM_REGISTRY={REGISTRY_HOST}\n"
        f"STRATVM_IMAGE_APP={REGISTRY_HOST}/lab/app:latest\n"
        f"STRATVM_IMAGE_STRATVM={REGISTRY_HOST}/lab/stratvm:latest\n"
    )
    assert any(url.endswith("/write/CreateOnboardingKey") for url in transport.urls)
    assert any("ImageRegistry" in url for url in transport.urls)
    assert not any(call["args"][:2] == ["docker", "login"] for call in runner.calls)
    auth = [
        call["env"]["TS_AUTHKEY"]
        for call in runner.calls
        if call["env"] and "TS_AUTHKEY" in call["env"]
    ]
    assert auth[0] == "tskey-client-secret?ephemeral=false"


def test_dev_update_sends_a_staged_key_once(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    paths.stage_key.write_text("staged-key\n")
    runner = FakeRunner()
    assert update_guest(paths, runner, attempts=1) == 0
    assert not paths.stage_key.exists()
    periphery = [call for call in runner.calls if call["args"][-1] == "periphery"]
    assert periphery[-1]["env"]["PERIPHERY_ONBOARDING_KEY"] == "staged-key"
    assert any("--profile" in call["args"] and "managed" in call["args"] for call in runner.calls)
    assert not any("hub" in call["args"] for call in runner.calls if "--profile" in call["args"])


def test_registry_update_starts_the_box_server(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_IMAGE", "stratvm:test")
    paths = guest_paths(tmp_path, "registry")
    runner = FakeRunner()
    assert update_guest(paths, runner, attempts=1) == 0
    store = [
        call
        for call in runner.calls
        if call["args"][:2] == ["docker", "run"] and "/srv/lab-boxes" in call["args"]
    ]
    assert store and store[0]["args"][store[0]["args"].index("--entrypoint") + 1] == "mkdir"
    assert "/srv/lab-packages" in store[0]["args"]
    assert "/srv/lab-images" in store[0]["args"]
    registry = [
        call
        for call in runner.calls
        if "--profile" in call["args"] and "registry" in call["args"] and "boxes" in call["args"]
    ]
    assert registry
    assert "--force-recreate" in registry[0]["args"]
    assert registry[0]["args"][-4:] == ["boxes", "pypi", "images", "catalog"]
    assert any(call["args"][-1] == "periphery" for call in runner.calls)


def test_tailscale_must_stay_up(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    runner = FakeRunner(ps="tailscale Restarting\n")
    with pytest.raises(StratvmError, match="Tailscale did not stay up"):
        update_guest(paths, runner, attempts=1)


def test_sync_stacks_is_admin_only(tmp_path):
    paths = guest_paths(tmp_path, "uat")
    with pytest.raises(StratvmError, match="admin guest"):
        sync_guest_stacks(paths, FakeRunner(), attempts=1)


def _stack_list(paths):
    (paths.secrets / "komodo.env").write_text("KOMODO_INIT_ADMIN_PASSWORD=pw\n")
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")


def test_sync_stacks_can_target_one_server(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    _stack_list(paths)

    class Transport:
        def __init__(self):
            self.creates = []

        def request(self, method, url, body, headers):
            if url.endswith("/auth/login/LoginLocalUser"):
                return '{"jwt":"token"}'
            if url.endswith("/read/ListServers"):
                rows = [
                    "lab-dev",
                    "lab-uat",
                    "lab-uat-linux",
                ]
                encoded = ",".join(f'{{"name":"{name}","id":"{name}"}}' for name in rows)
                return f"[{encoded}]"
            if url.endswith("/read/ListStacks"):
                return "[]"
            if url.endswith("/write/CreateStack"):
                self.creates.append(json.loads(body)["name"])
                return '{"name":"app"}'
            if "DeployStack" in url:
                return '{"success":true}'
            return "{}"

    transport = Transport()
    assert (
        sync_guest_stacks(
            paths,
            FakeRunner(),
            transport=transport,
            attempts=1,
            server="lab-dev",
        )
        == 0
    )
    assert transport.creates == ["app-dev"]


def test_sync_stacks_redeploy_uses_deploy_stack(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    _stack_list(paths)

    class Transport:
        def __init__(self):
            self.urls = []

        def request(self, method, url, body, headers):
            self.urls.append(url)
            if url.endswith("/auth/login/LoginLocalUser"):
                return '{"jwt":"token"}'
            if url.endswith("/read/ListServers"):
                return '[{"name":"lab-uat","id":"s1"}]'
            if url.endswith("/read/ListStacks"):
                return "[]"
            if url.endswith("/write/CreateStack"):
                return '{"name":"app"}'
            if "DeployStack" in url:
                return '{"success":true}'
            return "{}"

    transport = Transport()
    assert (
        sync_guest_stacks(
            paths,
            FakeRunner(),
            transport=transport,
            attempts=1,
            server="lab-uat",
            redeploy=True,
        )
        == 0
    )
    deploys = [url.rsplit("/", 1)[-1] for url in transport.urls if "Deploy" in url]
    assert deploys == ["DeployStack"]


def test_sync_stacks_ignores_an_unknown_server(tmp_path, capsys):
    paths = guest_paths(tmp_path, "admin")
    _stack_list(paths)
    transport = FakeTransport()
    assert (
        sync_guest_stacks(paths, FakeRunner(), transport=transport, attempts=1, server="nope") == 0
    )
    assert "not a Komodo stack server" in capsys.readouterr().out
    assert not any(url.endswith("CreateStack") for url in transport.urls)


def test_install_stack_files_writes_registry_env(tmp_path):
    work = tmp_path / "work"
    hello = work / "stacks" / "app"
    hello.mkdir(parents=True)
    (work / "stacks" / "list").write_text("stacks/app/compose.yaml\n")
    (hello / "compose.yaml").write_text("name: hello\n")
    names = install_stack_files(
        work,
        tmp_path / "komodo",
        {"STRATVM_REGISTRY": REGISTRY_HOST},
    )
    assert names == ["app"]
    env = tmp_path / "komodo" / "stacks" / "app" / ".env"
    assert env.read_text() == f"STRATVM_REGISTRY={REGISTRY_HOST}\n"
    assert (tmp_path / "komodo" / "stacks" / "app" / "compose.yaml").is_file()
    names = install_stack_files(
        work,
        tmp_path / "komodo-images",
        {
            "STRATVM_REGISTRY": REGISTRY_HOST,
            "STRATVM_IMAGE_APP": "ghcr.io/example/app:latest",
        },
    )
    assert names == ["app"]
    written = (tmp_path / "komodo-images" / "stacks" / "app" / ".env").read_text()
    assert "STRATVM_IMAGE_APP=ghcr.io/example/app:latest" in written


def test_pull_images_expands_the_registry(tmp_path):
    (tmp_path / "images").write_text("${STRATVM_REGISTRY}/lab/app:latest\n")
    runner = FakeRunner()
    _pull_images(
        runner,
        tmp_path,
        {"STRATVM_REGISTRY": REGISTRY_HOST},
    )
    assert runner.calls[0]["args"] == [
        "docker",
        "pull",
        f"{REGISTRY_HOST}/lab/app:latest",
    ]


def test_pull_images_names_a_missing_variable(tmp_path):
    (tmp_path / "images").write_text("${STRATVM_REGISTRY}/lab/app:latest\n")
    with pytest.raises(StratvmError, match="STRATVM_REGISTRY"):
        _pull_images(FakeRunner(), tmp_path, {})


class ImageRunner:
    def __init__(self, *, running=(), stack_running=False, refresh=(), versions=None):
        self.calls = []
        self.running = set(running)
        self.stack_running = stack_running
        self.refresh = set(refresh)
        self.pulled = set()
        self.versions = dict(versions or {})

    def _version(self, image):
        pair = self.versions.get(image)
        if not pair:
            return Result(0, "<no value>\n", "")
        before, after = pair
        chosen = after if image in self.pulled else before
        if chosen is None:
            return Result(1, "", "missing")
        return Result(0, chosen + "\n", "")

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

    def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
        self.calls.append(list(args))
        if args[:3] == ["docker", "image", "inspect"]:
            template = args[args.index("--format") + 1] if "--format" in args else ""
            if "image.version" in template:
                return self._version(args[-1])
            return Result(0, self._local(args[-1]) + "\n", "")
        if args[:2] == ["docker", "inspect"]:
            image = self._image_for(args[-1])
            if not image:
                return Result(1, "", "missing")
            template = args[args.index("--format") + 1]
            if "Config.Image" in template:
                return Result(0, image + "\n", "")
            return Result(0, self._running(image) + "\n", "")
        if args[:2] == ["docker", "pull"]:
            self.pulled.add(args[-1])
            return Result(0, "", "")
        if args[:2] == ["docker", "login"]:
            return Result(0, "", "")
        if "config" in args and "--images" in args:
            if cwd and str(cwd).endswith("app"):
                return Result(0, "hello:1\ncaddy:1\n", "")
            return Result(0, "caddy:1\ntailscale:1\n", "")
        if "config" in args and "--format" in args:
            body = {
                "services": {
                    "tailscale": {"image": "tailscale:1"},
                    "routes": {"image": "caddy:1"},
                }
            }
            return Result(0, json.dumps(body), "")
        if "-q" in args and "ps" in args:
            if "-p" in args:
                return Result(0, "stack-hello\n" if self.stack_running else "", "")
            service = args[-1]
            return Result(0, f"cid-{service}\n" if service in self.running else "", "")
        return Result(0, "", "")


def _image_guest(tmp_path):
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


def test_pull_images_lists_admin_then_stacks_then_overlay(tmp_path):
    paths = _image_guest(tmp_path)
    runner = ImageRunner()
    assert pull_images(paths, runner) == 0
    pulls = [args[-1] for args in runner.calls if args[:2] == ["docker", "pull"]]
    assert pulls == ["caddy:1", "tailscale:1", "hello:1", "extra:1"]
    config = [
        args
        for args in runner.calls
        if "config" in args and "--images" in args and "--profile" in args
    ]
    assert config and "hub" in config[0]
    assert not any("up" in args for args in runner.calls)


def test_pull_images_prints_the_version_before_and_after(tmp_path, capsys):
    paths = _image_guest(tmp_path)
    (paths.work / "images").write_text("registry.example/lab/app:latest\n")
    runner = ImageRunner(
        versions={
            "registry.example/lab/app:latest": (
                "0.1.20260101000000",
                "0.1.20260201000000",
            ),
            "caddy:1": ("", ""),
        }
    )
    assert pull_images(paths, runner) == 0
    printed = capsys.readouterr().out
    assert (
        "Pulled registry.example/lab/app:latest. 0.1.20260101000000 -> 0.1.20260201000000"
    ) in printed
    assert "Pulled caddy:1. 1 -> 1" in printed


def test_pull_images_adds_stratvm_and_logs_in_to_ghcr(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_SOURCE", "ghcr")
    monkeypatch.setenv("STRATVM_IMAGE", "ghcr.io/example/stratvm:latest")
    monkeypatch.setenv("GHCR_DOMAIN", "ghcr.io")
    monkeypatch.setenv("GHCR_USER", "pyt3r")
    paths = _image_guest(tmp_path)
    paths.ghcr_token.write_text("token\n")
    runner = ImageRunner()
    assert pull_images(paths, runner) == 0
    pulls = [args[-1] for args in runner.calls if args[:2] == ["docker", "pull"]]
    assert pulls[-1] == "ghcr.io/example/stratvm:latest"
    logins = [args for args in runner.calls if args[:2] == ["docker", "login"]]
    assert logins and logins[0][2:4] == ["ghcr.io", "-u"]
    assert not any("up" in args for args in runner.calls)


def test_pull_images_falls_back_to_the_registry_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_SOURCE", "ghcr")
    monkeypatch.setenv("STRATVM_IMAGE", "pyt3r/stratvm:latest")
    monkeypatch.setenv("STRATVM_FALLBACK_IMAGE", "registry.example/lab/stratvm:latest")
    paths = _image_guest(tmp_path)
    runner = ImageRunner()
    original = runner.run

    def run(args, **kwargs):
        if args[:2] == ["docker", "pull"] and args[-1] == "pyt3r/stratvm:latest":
            runner.calls.append(list(args))
            return Result(1, "", "missing")
        return original(args, **kwargs)

    runner.run = run
    assert pull_images(paths, runner) == 0
    pulls = [args[-1] for args in runner.calls if args[:2] == ["docker", "pull"]]
    assert "pyt3r/stratvm:latest" in pulls
    assert "registry.example/lab/stratvm:latest" in pulls
    assert ["docker", "tag", "registry.example/lab/stratvm:latest", "pyt3r/stratvm:latest"] in [
        list(args) for args in runner.calls
    ]


def test_pull_images_skips_stratvm_when_the_source_is_a_mount(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_SOURCE", "mount")
    monkeypatch.setenv("STRATVM_IMAGE", "stratvm:local")
    paths = _image_guest(tmp_path)
    runner = ImageRunner()
    assert pull_images(paths, runner) == 0
    pulls = [args[-1] for args in runner.calls if args[:2] == ["docker", "pull"]]
    assert "stratvm:local" not in pulls
    assert not any(args[:2] == ["docker", "login"] for args in runner.calls)


def test_update_containers_recreates_drifted_services_and_holds_the_plane(tmp_path, capsys):
    paths = _image_guest(tmp_path)
    runner = ImageRunner(running={"routes", "tailscale"}, refresh={"caddy:1", "tailscale:1"})
    assert update_containers(paths, runner) == 0
    ups = [args for args in runner.calls if "up" in args]
    assert len(ups) == 1
    assert ups[0][-4:] == ["up", "-d", "--no-deps", "routes"]
    assert "Held back tailscale" in capsys.readouterr().out
    assert not any("-p" in args and "up" in args for args in runner.calls)


def test_update_containers_skips_a_stopped_stack_and_recreates_a_running_one(tmp_path):
    paths = _image_guest(tmp_path)
    stopped = ImageRunner(refresh={"hello:1"})
    assert update_containers(paths, stopped) == 0
    assert not any("up" in args for args in stopped.calls)
    running = ImageRunner(stack_running=True, refresh={"hello:1"})
    assert update_containers(paths, running) == 0
    ups = [args for args in running.calls if "up" in args]
    assert len(ups) == 1
    assert "-p" in ups[0] and "app" in ups[0]
    assert ups[0][-2:] == ["up", "-d"]


def test_pull_then_update_recreates_containers_whose_image_changed(tmp_path):
    paths = _image_guest(tmp_path)
    runner = ImageRunner(running={"routes"}, stack_running=True, refresh={"caddy:1", "hello:1"})
    assert pull_images(paths, runner) == 0
    assert not any("up" in args for args in runner.calls)
    runner.calls.clear()
    assert update_containers(paths, runner) == 0
    ups = [args for args in runner.calls if "up" in args]
    assert any(args[-4:] == ["up", "-d", "--no-deps", "routes"] for args in ups)
    assert any("-p" in args and "app" in args and args[-2:] == ["up", "-d"] for args in ups)


def test_relay_uses_the_tailscale_network(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_IMAGE", "stratvm:test")
    paths = guest_paths(tmp_path, "admin")
    runner = FakeRunner()
    assert relay(paths, runner, ["macbook", "restart", "uat"]) == 0
    docker = [call for call in runner.calls if call["args"][:2] == ["docker", "run"]]
    assert docker[0]["stream"] is True
    assert docker[0]["input"] is None
    assert docker[0]["args"] == [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network=container:cid",
        "-v",
        f"{paths.secrets}/komodo-relay:/opt/komodo-relay:ro",
        "-e",
        "RELAY_SSH=lab@lab-mac",
        "stratvm:test",
        "internal",
        "ssh",
        "restart",
        "uat",
    ]


def test_relay_sends_the_onboarding_key_for_the_named_host(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_IMAGE", "stratvm:test")
    paths = guest_paths(tmp_path, "admin")
    (paths.secrets / "komodo.env").write_text("KOMODO_ONBOARDING_KEY=relay-key\n")
    runner = FakeRunner()
    assert relay(paths, runner, ["desktop", "create", "uat-linux"]) == 0
    docker = [call for call in runner.calls if call["args"][:2] == ["docker", "run"]]
    assert docker[0]["input"] == "relay-key\n"
    assert docker[0]["args"][-4:] == ["ssh", "create", "uat-linux", "--key-stdin"]
    assert "RELAY_SSH=desktop" in docker[0]["args"]
    with pytest.raises(StratvmError, match="RELAY_SSH_MISSING"):
        relay(paths, runner, ["missing", "start", "uat-linux"])


def test_relay_can_capture_the_remote_output(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_IMAGE", "stratvm:test")
    paths = guest_paths(tmp_path, "admin")
    runner = FakeRunner()
    result = relay(paths, runner, ["macbook", "box-status"], capture=True)
    assert result.code == 0
    docker = [call for call in runner.calls if call["args"][:2] == ["docker", "run"]]
    assert docker[0]["stream"] is False
    assert docker[0]["args"][-2:] == ["ssh", "box-status"]


def test_ssh_relay_pins_the_known_hosts():
    seen = {}

    class Recorder:
        def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
            seen["args"] = list(args)
            seen["stream"] = stream
            return Result(0, "", "")

    assert (
        ssh_relay(
            ["restart", "uat"],
            runner=Recorder(),
            environ={"RELAY_SSH": "lab@lab-mac"},
        )
        == 0
    )
    assert seen["stream"] is True
    assert seen["args"] == [
        "ssh",
        "-i",
        "/opt/komodo-relay/id_ed25519",
        "-o",
        "UserKnownHostsFile=/opt/komodo-relay/known_hosts",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "lab@lab-mac",
        "restart",
        "uat",
    ]


def test_admin_update_installs_actions_when_the_manifest_exists(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\n"
    )
    manifest = paths.work / "komodo"
    manifest.mkdir()
    (manifest / "actions.json").write_text(
        json.dumps(
            {
                "scripts": {"run": "const command = ARGS.command;\n"},
                "actions": [
                    {
                        "name": "stratvm-start-dev",
                        "script": "run",
                        "arguments": {
                            "server": "lab-admin",
                            "command": "start dev",
                        },
                    }
                ],
                "procedures": [],
            }
        )
        + "\n"
    )
    transport = FakeTransport()
    assert update_guest(paths, FakeRunner(), transport=transport, attempts=1) == 0
    created = [
        json.loads(body)
        for url, body in zip(transport.urls, transport.bodies, strict=True)
        if url.endswith("/write/CreateAction")
    ]
    assert created
    assert created[0]["config"]["file_contents"] == "const command = ARGS.command;\n"
    assert created[0]["config"]["arguments_format"] == "json"
    assert json.loads(created[0]["config"]["arguments"])["command"] == "start dev"
    assert any(url.endswith("/read/ListProcedures") for url in transport.urls)


def test_admin_update_logs_in_before_the_overlay_pull(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATVM_SOURCE", "ghcr")
    monkeypatch.setenv("GHCR_DOMAIN", "ghcr.io")
    monkeypatch.setenv("GHCR_USER", "pyt3r")
    paths = guest_paths(tmp_path, "admin")
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\n"
    )
    (paths.work / "images").write_text("${STRATVM_IMAGE_APP}\n")
    paths.generated.joinpath("vm.env").write_text(
        paths.generated.joinpath("vm.env").read_text()
        + "STRATVM_IMAGE_APP=ghcr.io/example/app:latest\n"
    )
    paths.ghcr_token.write_text("token\n")
    runner = FakeRunner()
    transport = FakeTransport()
    assert update_guest(paths, runner, transport=transport, attempts=1) == 0
    kinds = [call["args"][:2] for call in runner.calls]
    login = kinds.index(["docker", "login"])
    pull = next(
        index for index, call in enumerate(runner.calls) if call["args"][:2] == ["docker", "pull"]
    )
    assert login < pull
    assert runner.calls[pull]["args"][-1] == "ghcr.io/example/app:latest"


def test_wrong_vm_name_is_refused(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    with pytest.raises(StratvmError, match="not admin"):
        update_guest(paths, FakeRunner(), expect_vm="admin", attempts=1)


def test_core_vm_stacks_deploy_after_periphery_is_ok(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    env = paths.generated.joinpath("vm.env").read_text()
    env = "\n".join(
        "KOMODO_STACK_SERVERS=lab-admin" if line.startswith("KOMODO_STACK_SERVERS=") else line
        for line in env.splitlines()
    )
    paths.generated.joinpath("vm.env").write_text(env + "\n")
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\n"
    )
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")
    app = stacks / "app"
    app.mkdir()
    (app / "compose.yaml").write_text("name: hello\n")

    class Transport:
        def __init__(self):
            self.urls = []
            self.bodies = []
            self.order = []

        def request(self, method, url, body, headers):
            self.urls.append(url)
            self.bodies.append(body)
            if url.endswith("/auth/login/LoginLocalUser"):
                return '{"jwt":"token"}'
            if url.endswith("/read/ListOnboardingKeys"):
                return "[]"
            if url.endswith("/write/CreateOnboardingKey"):
                return '{"private_key":"priv"}'
            if url.endswith("/read/ListServers"):
                return '[{"name":"lab-admin","id":"s1"}]'
            if url.endswith("/read/GetServerState"):
                self.order.append("ok")
                return '{"status":"Ok"}'
            if url.endswith("/read/ListStacks"):
                return "[]"
            if url.endswith("/write/CreateStack"):
                self.order.append("stack")
                return '{"name":"app-admin"}'
            if "DeployStack" in url:
                return '{"success":true}'
            if url.endswith("/read/ListActions"):
                return "[]"
            if url.endswith("/read/ListProcedures"):
                return "[]"
            return "{}"

    class Runner(FakeRunner):
        def __init__(self, transport):
            super().__init__()
            self.transport = transport

        def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
            if args[-1] == "periphery":
                self.transport.order.append("periphery")
            return super().run(args, input=input, cwd=cwd, env=env, check=check, stream=stream)

    transport = Transport()
    runner = Runner(transport)
    assert update_guest(paths, runner, transport=transport, attempts=1) == 0
    assert transport.order[:3] == ["periphery", "ok", "stack"]
    created = next(
        json.loads(body)
        for url, body in zip(transport.urls, transport.bodies, strict=True)
        if url.endswith("/write/CreateStack")
    )
    assert created["config"]["registry_provider"] == ""
    assert created["config"]["registry_account"] == ""
