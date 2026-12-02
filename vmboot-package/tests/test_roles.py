import json
from pathlib import Path

import pytest
from vmboot.errors import VmbootError
from vmboot.guest.roles import GuestPaths, _pull_images, sync_guest_stacks, update_guest
from vmboot.guest.stack import install_stack_files
from vmboot.inventory import load_inventory
from vmboot.render import render_vm_env
from vmboot.run import Result

ROOT = Path(__file__).resolve().parents[2]


class FakeRunner:
    def __init__(self, ps="tailscale Up\n"):
        self.calls = []
        self.ps = ps

    def run(self, args, *, input=None, cwd=None, env=None, check=False):
        self.calls.append({"args": list(args), "input": input, "env": env})
        if args[:2] == ["docker", "compose"] and "-q" in args:
            result = Result(0, "cid\n", "")
        elif args[:2] == ["docker", "compose"] and "ps" in args:
            result = Result(0, self.ps, "")
        else:
            result = Result(0, "", "")
        if check and result.code != 0:
            raise VmbootError("failed")
        return result


class FakeTransport:
    def __init__(self):
        self.urls = []

    def request(self, method, url, body, headers):
        self.urls.append(url)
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
            return '[{"name":"stratum-dev-macbook","id":"s1"}]'
        if url.endswith("/read/ListStacks"):
            return "[]"
        if url.endswith("/write/CreateStack"):
            return '{"name":"hello-dev-macbook"}'
        return "{}"


def guest_paths(tmp_path, vm_name):
    inventory = load_inventory(ROOT / "vm" / "inventory.toml")
    paths = GuestPaths(
        work=tmp_path / "work",
        generated=tmp_path / "generated",
        secrets=tmp_path / "secrets",
        ghcr_pat=tmp_path / "ghcr-pat",
        komodo=tmp_path / "komodo",
        stage_key=tmp_path / "stage",
        return_key=tmp_path / "return",
    )
    paths.generated.mkdir()
    paths.secrets.mkdir()
    paths.work.mkdir()
    (paths.work / "docker-admin").mkdir()
    (paths.generated / "vm.env").write_text(render_vm_env(inventory, inventory.vm(vm_name)))
    (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=tskey-client-secret\n")
    return paths


def test_admin_update_mints_a_key_and_starts_the_hub(tmp_path):
    paths = guest_paths(tmp_path, "admin-macbook")
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\n"
    )
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/hello/compose.yaml\n")
    hello = stacks / "hello"
    hello.mkdir()
    (hello / "compose.yaml").write_text("name: hello\n")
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
    written = (paths.komodo / "stacks" / "hello" / ".env").read_text()
    assert written == "STRATUM_REGISTRY=stratum-registry-macbook.labnet-01.ts.net\n"
    assert any(url.endswith("/write/CreateOnboardingKey") for url in transport.urls)
    auth = [
        call["env"]["TS_AUTHKEY"]
        for call in runner.calls
        if call["env"] and "TS_AUTHKEY" in call["env"]
    ]
    assert auth[0] == "tskey-client-secret?ephemeral=false"


def test_dev_update_sends_a_staged_key_once(tmp_path):
    paths = guest_paths(tmp_path, "dev-macbook")
    paths.stage_key.write_text("staged-key\n")
    runner = FakeRunner()
    assert update_guest(paths, runner, attempts=1) == 0
    assert not paths.stage_key.exists()
    periphery = [call for call in runner.calls if call["args"][-1] == "periphery"]
    assert periphery[-1]["env"]["PERIPHERY_ONBOARDING_KEY"] == "staged-key"
    assert not any("--profile" in call["args"] for call in runner.calls)


def test_registry_update_starts_the_box_server(tmp_path, monkeypatch):
    monkeypatch.setenv("VMBOOT_IMAGE", "vmboot:test")
    paths = guest_paths(tmp_path, "registry-macbook")
    runner = FakeRunner()
    assert update_guest(paths, runner, attempts=1) == 0
    store = [
        call
        for call in runner.calls
        if call["args"][:2] == ["docker", "run"] and "/srv/stratum-boxes" in call["args"]
    ]
    assert store and store[0]["args"][store[0]["args"].index("--entrypoint") + 1] == "mkdir"
    assert "/srv/stratum-packages" in store[0]["args"]
    assert "/srv/stratum-images" in store[0]["args"]
    registry = [
        call
        for call in runner.calls
        if "--profile" in call["args"] and "registry" in call["args"] and "boxes" in call["args"]
    ]
    assert registry
    assert "--force-recreate" in registry[0]["args"]
    assert registry[0]["args"][-3:] == ["boxes", "pypi", "images"]
    assert any(call["args"][-1] == "periphery" for call in runner.calls)


def test_tailscale_must_stay_up(tmp_path):
    paths = guest_paths(tmp_path, "dev-macbook")
    runner = FakeRunner(ps="tailscale Restarting\n")
    with pytest.raises(VmbootError, match="Tailscale did not stay up"):
        update_guest(paths, runner, attempts=1)


def test_sync_stacks_is_admin_only(tmp_path):
    paths = guest_paths(tmp_path, "uat-macbook")
    with pytest.raises(VmbootError, match="admin guest"):
        sync_guest_stacks(paths, FakeRunner(), attempts=1)


def _stack_list(paths):
    (paths.secrets / "komodo.env").write_text("KOMODO_INIT_ADMIN_PASSWORD=pw\n")
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/hello/compose.yaml\n")


def test_sync_stacks_can_target_one_server(tmp_path):
    paths = guest_paths(tmp_path, "admin-macbook")
    _stack_list(paths)

    class Transport:
        def __init__(self):
            self.creates = []

        def request(self, method, url, body, headers):
            if url.endswith("/auth/login/LoginLocalUser"):
                return '{"jwt":"token"}'
            if url.endswith("/read/ListServers"):
                rows = [
                    "stratum-dev-macbook",
                    "stratum-uat-macbook",
                    "stratum-uat-desktop",
                ]
                encoded = ",".join(f'{{"name":"{name}","id":"{name}"}}' for name in rows)
                return f"[{encoded}]"
            if url.endswith("/read/ListStacks"):
                return "[]"
            if url.endswith("/write/CreateStack"):
                self.creates.append(json.loads(body)["name"])
                return '{"name":"hello"}'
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
            server="stratum-dev-macbook",
        )
        == 0
    )
    assert transport.creates == ["hello-dev-macbook"]


def test_sync_stacks_redeploy_uses_deploy_stack(tmp_path):
    paths = guest_paths(tmp_path, "admin-macbook")
    _stack_list(paths)

    class Transport:
        def __init__(self):
            self.urls = []

        def request(self, method, url, body, headers):
            self.urls.append(url)
            if url.endswith("/auth/login/LoginLocalUser"):
                return '{"jwt":"token"}'
            if url.endswith("/read/ListServers"):
                return '[{"name":"stratum-uat-macbook","id":"s1"}]'
            if url.endswith("/read/ListStacks"):
                return "[]"
            if url.endswith("/write/CreateStack"):
                return '{"name":"hello"}'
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
            server="stratum-uat-macbook",
            redeploy=True,
        )
        == 0
    )
    deploys = [url.rsplit("/", 1)[-1] for url in transport.urls if "Deploy" in url]
    assert deploys == ["DeployStack"]


def test_sync_stacks_ignores_an_unknown_server(tmp_path, capsys):
    paths = guest_paths(tmp_path, "admin-macbook")
    _stack_list(paths)
    transport = FakeTransport()
    assert (
        sync_guest_stacks(paths, FakeRunner(), transport=transport, attempts=1, server="nope") == 0
    )
    assert "not a Komodo stack server" in capsys.readouterr().out
    assert not any(url.endswith("CreateStack") for url in transport.urls)


def test_install_stack_files_writes_registry_env(tmp_path):
    work = tmp_path / "work"
    hello = work / "stacks" / "hello"
    hello.mkdir(parents=True)
    (work / "stacks" / "list").write_text("stacks/hello/compose.yaml\n")
    (hello / "compose.yaml").write_text("name: hello\n")
    names = install_stack_files(
        work,
        tmp_path / "komodo",
        {"STRATUM_REGISTRY": "stratum-registry-macbook.labnet-01.ts.net"},
    )
    assert names == ["hello"]
    env = tmp_path / "komodo" / "stacks" / "hello" / ".env"
    assert env.read_text() == "STRATUM_REGISTRY=stratum-registry-macbook.labnet-01.ts.net\n"
    assert (tmp_path / "komodo" / "stacks" / "hello" / "compose.yaml").is_file()


def test_pull_images_expands_the_registry(tmp_path):
    (tmp_path / "images").write_text("${STRATUM_REGISTRY}/stratum-platform/hello:latest\n")
    runner = FakeRunner()
    _pull_images(
        runner,
        tmp_path,
        {"STRATUM_REGISTRY": "stratum-registry-macbook.labnet-01.ts.net"},
    )
    assert runner.calls[0]["args"] == [
        "docker",
        "pull",
        "stratum-registry-macbook.labnet-01.ts.net/stratum-platform/hello:latest",
    ]


def test_pull_images_names_a_missing_variable(tmp_path):
    (tmp_path / "images").write_text("${STRATUM_REGISTRY}/stratum-platform/hello:latest\n")
    with pytest.raises(VmbootError, match="STRATUM_REGISTRY"):
        _pull_images(FakeRunner(), tmp_path, {})


def test_wrong_vm_name_is_refused(tmp_path):
    paths = guest_paths(tmp_path, "dev-macbook")
    with pytest.raises(VmbootError, match="not admin-macbook"):
        update_guest(paths, FakeRunner(), expect_vm="admin-macbook", attempts=1)
