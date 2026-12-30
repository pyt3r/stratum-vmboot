import json

import pytest
from guest_helpers import (
    REGISTRY_HOST,
    KomodoHub,
    guest_paths,
    guest_runner,
    set_vm_env,
    write_actions,
    write_admin_secrets,
    write_stack,
)
from helpers import INVENTORY, FakeRunner, fail, ok
from stratvm.errors import StratvmError
from stratvm.guest.roles import compose_project, update_guest


def admin_ready(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    write_admin_secrets(paths)
    write_stack(paths)
    paths.ghcr_token.write_text("token\n")
    return paths


def test_admin_update_starts_the_hub(tmp_path):
    paths = admin_ready(tmp_path)
    runner = guest_runner()

    assert update_guest(paths, runner, transport=KomodoHub(), attempts=1) == 0

    hub = [
        call
        for call in runner.calls
        if "mongo" in call["args"] and "komodo" in call["args"] and "dozzle" in call["args"]
    ]
    assert hub
    assert "hub" in hub[0]["args"]


def test_admin_update_writes_the_onboarding_key(tmp_path):
    paths = admin_ready(tmp_path)
    transport = KomodoHub()

    assert update_guest(paths, guest_runner(), transport=transport, attempts=1) == 0

    assert paths.return_key.read_text().strip() == "priv"
    assert "KOMODO_ONBOARDING_KEY=priv" in (paths.secrets / "komodo.env").read_text()
    assert any(url.endswith("/write/CreateOnboardingKey") for url in transport.urls)
    assert any("ImageRegistry" in url for url in transport.urls)


def test_admin_update_installs_stack_env(tmp_path):
    paths = admin_ready(tmp_path)

    assert update_guest(paths, guest_runner(), transport=KomodoHub(), attempts=1) == 0

    written = (paths.komodo / "stacks" / "app" / ".env").read_text()
    assert written == (
        f"STRATVM_REGISTRY={REGISTRY_HOST}\n"
        f"STRATVM_IMAGE_APP={REGISTRY_HOST}/lab/app:latest\n"
        f"STRATVM_IMAGE_TOOL={REGISTRY_HOST}/lab/tool:latest\n"
    )


def test_admin_update_skips_docker_login_without_a_user(tmp_path):
    paths = admin_ready(tmp_path)
    runner = guest_runner()

    assert update_guest(paths, runner, transport=KomodoHub(), attempts=1) == 0

    assert not any(call["args"][:2] == ["docker", "login"] for call in runner.calls)


def test_admin_update_normalizes_the_tailscale_client_secret(tmp_path):
    paths = admin_ready(tmp_path)
    runner = guest_runner()

    assert update_guest(paths, runner, transport=KomodoHub(), attempts=1) == 0

    auth = [
        call["env"]["TS_AUTHKEY"]
        for call in runner.calls
        if call["env"] and "TS_AUTHKEY" in call["env"]
    ]
    assert auth[0] == "tskey-client-secret?ephemeral=false"


def test_admin_update_skips_core_when_passwords_are_missing(tmp_path, capsys):
    paths = guest_paths(tmp_path, "admin")
    runner = guest_runner()

    assert update_guest(paths, runner, transport=KomodoHub(), attempts=1) == 0

    printed = capsys.readouterr().out
    assert "Komodo Core was not started" in printed
    assert not any(
        "--profile" in call["args"] and "hub" in call["args"] and "mongo" in call["args"]
        for call in runner.calls
    )


def test_admin_update_leaves_the_guest_up_when_login_fails(tmp_path, capsys):
    paths = admin_ready(tmp_path)

    class Refused(KomodoHub):
        def request(self, method, url, body, headers):
            if url.endswith("/auth/login/LoginLocalUser"):
                return "{}"
            return super().request(method, url, body, headers)

    assert update_guest(paths, guest_runner(), transport=Refused(), attempts=1) == 0
    assert "did not accept the admin login" in capsys.readouterr().out
    assert not paths.return_key.exists()


def test_admin_update_keeps_an_existing_onboarding_key(tmp_path):
    paths = admin_ready(tmp_path)
    (paths.secrets / "komodo.env").write_text(
        "KOMODO_DATABASE_PASSWORD=db\nKOMODO_INIT_ADMIN_PASSWORD=pw\nKOMODO_ONBOARDING_KEY=kept\n"
    )

    class Existing(KomodoHub):
        def request(self, method, url, body, headers):
            if url.endswith("/read/ListOnboardingKeys"):
                self.urls.append(url)
                self.bodies.append(body)
                return '[{"name":"lab-guests"}]'
            return super().request(method, url, body, headers)

    transport = Existing()
    assert update_guest(paths, guest_runner(), transport=transport, attempts=1) == 0
    assert not any(url.endswith("/write/CreateOnboardingKey") for url in transport.urls)
    assert "KOMODO_ONBOARDING_KEY=kept" in (paths.secrets / "komodo.env").read_text()


def test_dev_update_sends_a_staged_key_once(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    paths.stage_key.write_text("staged-key\n")
    runner = guest_runner()

    assert update_guest(paths, runner, attempts=1) == 0

    assert not paths.stage_key.exists()
    periphery = [call for call in runner.calls if call["args"][-1] == "periphery"]
    assert periphery[-1]["env"]["PERIPHERY_ONBOARDING_KEY"] == "staged-key"
    assert any("--profile" in call["args"] and "managed" in call["args"] for call in runner.calls)
    assert not any("hub" in call["args"] for call in runner.calls if "--profile" in call["args"])


def test_dev_update_finds_the_periphery_key_on_disk(tmp_path, capsys):
    paths = guest_paths(tmp_path, "dev")
    key = paths.root / INVENTORY.lab.guest.volume_key().lstrip("/")
    key.parent.mkdir(parents=True)
    key.write_text("")

    update_guest(paths, guest_runner(), attempts=1)
    assert "Periphery already has a key" not in capsys.readouterr().out

    key.write_text("key")
    update_guest(paths, guest_runner(), attempts=1)
    assert "Periphery already has a key" in capsys.readouterr().out


def test_dev_update_logs_out_of_the_registry(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    runner = guest_runner()

    assert update_guest(paths, runner, attempts=1) == 0

    assert any(call["args"][:2] == ["docker", "logout"] for call in runner.calls)


def test_registry_update_reports_a_store_it_cannot_create(tmp_path):
    paths = guest_paths(tmp_path, "registry")
    paths.root.write_text("not a directory")

    with pytest.raises(StratvmError, match="Could not create /srv/lab-boxes"):
        update_guest(paths, guest_runner(), attempts=1)


def test_registry_update_starts_the_box_server(tmp_path):
    paths = guest_paths(tmp_path, "registry")
    runner = guest_runner()

    assert update_guest(paths, runner, attempts=1) == 0

    for name in ("boxes", "packages", "images"):
        assert (paths.root / "srv" / f"lab-{name}").is_dir()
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

    with pytest.raises(StratvmError, match="Tailscale did not stay up"):
        update_guest(paths, guest_runner(ps="tailscale Restarting\n"), attempts=1)


def test_admin_update_installs_actions_when_the_manifest_exists(tmp_path):
    paths = admin_ready(tmp_path)
    write_actions(paths)
    transport = KomodoHub()

    assert update_guest(paths, guest_runner(), transport=transport, attempts=1) == 0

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
    monkeypatch.setenv("GHCR_DOMAIN", "ghcr.io")
    monkeypatch.setenv("GHCR_USER", "pyt3r")
    paths = admin_ready(tmp_path)
    (paths.work / "images").write_text("${STRATVM_IMAGE_APP}\n")
    set_vm_env(paths, STRATVM_IMAGE_APP="ghcr.io/example/app:latest")
    runner = guest_runner()

    assert update_guest(paths, runner, transport=KomodoHub(), attempts=1) == 0

    kinds = [call["args"][:2] for call in runner.calls]
    login = kinds.index(["docker", "login"])
    pull = next(
        index for index, call in enumerate(runner.calls) if call["args"][:2] == ["docker", "pull"]
    )
    assert login < pull
    assert runner.calls[pull]["args"][-1] == "ghcr.io/example/app:latest"


def test_admin_update_reports_a_failed_overlay_pull(tmp_path, capsys):
    paths = admin_ready(tmp_path)
    (paths.work / "images").write_text("missing:1\n")

    def handle(args, _input, _cwd):
        if args[:2] == ["docker", "pull"]:
            return fail("no such image")
        if args[:2] == ["docker", "compose"] and "-q" in args:
            return ok("cid\n")
        if args[:2] == ["docker", "compose"] and "ps" in args:
            return ok("tailscale Up\n")
        return ok()

    assert update_guest(paths, FakeRunner(handle), transport=KomodoHub(), attempts=1) == 0
    assert "no such image" in capsys.readouterr().out


def test_wrong_vm_name_is_refused(tmp_path):
    paths = guest_paths(tmp_path, "dev")

    with pytest.raises(StratvmError, match="not admin"):
        update_guest(paths, guest_runner(), expect_vm="admin", attempts=1)


def test_core_vm_stacks_deploy_after_periphery_is_ok(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    write_admin_secrets(paths)
    write_stack(paths)
    set_vm_env(paths, KOMODO_STACK_SERVERS="lab-admin")
    order = []

    class Transport(KomodoHub):
        def request(self, method, url, body, headers):
            if url.endswith("/read/GetServerState"):
                order.append("ok")
            if url.endswith("/write/CreateStack"):
                order.append("stack")
            return super().request(method, url, body, headers)

    class Runner(FakeRunner):
        def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
            if args[-1] == "periphery":
                order.append("periphery")
            return super().run(args, input=input, cwd=cwd, env=env, check=check, stream=stream)

    transport = Transport(servers=[{"name": "lab-admin", "id": "s1"}])
    runner = Runner(guest_runner().handler)
    assert update_guest(paths, runner, transport=transport, attempts=1) == 0
    assert order[:3] == ["periphery", "ok", "stack"]
    created = next(
        json.loads(body)
        for url, body in zip(transport.urls, transport.bodies, strict=True)
        if url.endswith("/write/CreateStack")
    )
    assert created["config"]["registry_provider"] == ""
    assert created["config"]["registry_account"] == ""


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda paths: (paths.generated / "vm.env").unlink(), "Missing"),
        (lambda paths: set_vm_env(paths, STRATVM_ROLE=""), "STRATVM_ROLE or STRATVM_VM"),
        (lambda paths: (paths.secrets / "tailscale.env").unlink(), "Missing"),
        (lambda paths: (paths.secrets / "tailscale.env").write_text("TS_AUTHKEY=\n"), "TS_AUTHKEY"),
        (lambda paths: set_vm_env(paths, TS_TAG=""), "TS_TAG"),
    ],
    ids=["missing-env", "empty-role", "missing-secret", "empty-key", "empty-tag"],
)
def test_update_refuses_an_incomplete_guest(tmp_path, mutate, match):
    paths = guest_paths(tmp_path, "dev")
    mutate(paths)

    with pytest.raises(StratvmError, match=match):
        update_guest(paths, guest_runner(), attempts=1)


def test_unmanaged_guest_starts_listed_stacks(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    set_vm_env(paths, STRATVM_PROFILES="")
    write_stack(paths)
    runner = guest_runner()

    assert update_guest(paths, runner, attempts=1) == 0

    started = [
        call["args"]
        for call in runner.calls
        if (
            call["args"][:2] == ["docker", "compose"]
            and "-p" in call["args"]
            and "up" in call["args"]
        )
    ]
    assert started and started[0][-2:] == ["up", "-d"]
    assert "app" in started[0]


def test_compose_project_reads_the_compose_name(tmp_path, monkeypatch):
    paths = guest_paths(tmp_path, "dev")
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    (paths.work / "docker-admin" / "compose.yaml").write_text('name: "from-file"\n')

    assert compose_project(paths) == "from-file"


def test_compose_project_prefers_the_environment(tmp_path, monkeypatch):
    paths = guest_paths(tmp_path, "dev")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "from-env")

    assert compose_project(paths) == "from-env"


def test_unmanaged_guest_skips_a_missing_stack_compose(tmp_path, capsys):
    paths = guest_paths(tmp_path, "dev")
    set_vm_env(paths, STRATVM_PROFILES="")
    stacks = paths.work / "stacks"
    stacks.mkdir()
    (stacks / "list").write_text("stacks/app/compose.yaml\n")
    runner = guest_runner()

    assert update_guest(paths, runner, attempts=1) == 0

    assert "was not started" in capsys.readouterr().out
