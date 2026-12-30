import pytest
from guest_helpers import ImageRunner, drop_vm_env, guest_paths, image_guest, pulls, set_vm_env, ups
from helpers import fail, ok
from stratvm.errors import StratvmError
from stratvm.guest.roles import pull_images, update_containers
from stratvm.guest.stack import stack_images


def test_pull_images_lists_admin_then_stacks_then_overlay(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner()

    assert pull_images(paths, runner) == 0

    assert pulls(runner) == ["caddy:1", "tailscale:1", "hello:1", "extra:1"]
    config = [
        call["args"]
        for call in runner.calls
        if "config" in call["args"] and "--images" in call["args"] and "--profile" in call["args"]
    ]
    assert config and "hub" in config[0]
    assert not ups(runner)


def test_pull_images_prints_the_version_before_and_after(tmp_path, capsys):
    paths = image_guest(tmp_path)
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


def test_pull_images_prints_missing_and_unlabeled_versions(tmp_path, capsys):
    paths = image_guest(tmp_path)
    (paths.work / "images").write_text("fresh:latest\n")
    runner = ImageRunner(versions={"fresh:latest": (None, ""), "caddy:1": ("", "")})

    assert pull_images(paths, runner) == 0

    printed = capsys.readouterr().out
    assert "Pulled fresh:latest. missing -> unlabeled" in printed


def test_pull_images_reports_a_failed_ghcr_login(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GHCR_DOMAIN", "ghcr.io")
    monkeypatch.setenv("GHCR_USER", "pyt3r")
    paths = image_guest(tmp_path)
    paths.ghcr_token.write_text("token\n")
    runner = ImageRunner()
    original = runner.handler

    def handle(args, payload, cwd):
        if args[:2] == ["docker", "login"]:
            return fail("denied")
        return original(args, payload, cwd)

    runner.handler = handle
    assert pull_images(paths, runner) == 0
    assert "denied" in capsys.readouterr().out
    assert pulls(runner)


def test_pull_images_logs_in_to_ghcr(tmp_path, monkeypatch):
    monkeypatch.setenv("GHCR_DOMAIN", "ghcr.io")
    monkeypatch.setenv("GHCR_USER", "pyt3r")
    paths = image_guest(tmp_path)
    paths.ghcr_token.write_text("token\n")
    runner = ImageRunner()

    assert pull_images(paths, runner) == 0

    assert pulls(runner) == ["caddy:1", "tailscale:1", "hello:1", "extra:1"]
    logins = [call["args"] for call in runner.calls if call["args"][:2] == ["docker", "login"]]
    assert logins and logins[0][2:4] == ["ghcr.io", "-u"]
    assert not ups(runner)


def test_pull_images_stops_on_a_failed_pull(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner()
    original = runner.handler

    def handle(args, payload, cwd):
        if args[:2] == ["docker", "pull"]:
            return fail("missing")
        return original(args, payload, cwd)

    runner.handler = handle
    with pytest.raises(StratvmError, match="missing"):
        pull_images(paths, runner)


@pytest.mark.parametrize(
    ("user", "token"),
    [("", "token"), ("pyt3r", ""), ("pyt3r", None)],
    ids=["no-user", "empty-token", "missing-token"],
)
def test_pull_images_needs_a_user_and_a_token_to_log_in(tmp_path, monkeypatch, user, token):
    monkeypatch.setenv("GHCR_USER", user)
    paths = image_guest(tmp_path)
    if token is not None:
        paths.ghcr_token.write_text(token)
    runner = ImageRunner()

    assert pull_images(paths, runner) == 0

    assert not any(call["args"][:2] == ["docker", "login"] for call in runner.calls)


def test_pull_images_expands_the_registry(tmp_path):
    paths = image_guest(tmp_path)
    (paths.work / "images").write_text("${STRATVM_REGISTRY}/lab/app:latest\n")
    set_vm_env(paths, STRATVM_REGISTRY="registry.example")
    runner = ImageRunner()

    assert pull_images(paths, runner) == 0

    assert "registry.example/lab/app:latest" in pulls(runner)


def test_pull_images_names_a_missing_variable(tmp_path):
    paths = image_guest(tmp_path)
    (paths.work / "images").write_text("${STRATVM_REGISTRY}/lab/app:latest\n")
    drop_vm_env(paths, "STRATVM_REGISTRY")

    with pytest.raises(StratvmError, match="STRATVM_REGISTRY"):
        pull_images(paths, ImageRunner())


def test_pull_images_refuses_a_missing_vm_env(tmp_path):
    paths = image_guest(tmp_path)
    (paths.generated / "vm.env").unlink()

    with pytest.raises(StratvmError, match="Missing"):
        pull_images(paths, ImageRunner())


def test_pull_images_refuses_an_empty_role(tmp_path):
    paths = image_guest(tmp_path)
    set_vm_env(paths, STRATVM_ROLE="")

    with pytest.raises(StratvmError, match="STRATVM_ROLE"):
        pull_images(paths, ImageRunner())


def test_pull_images_skips_a_missing_stack_compose(tmp_path, capsys):
    paths = image_guest(tmp_path)
    (paths.work / "images").write_text("extra:1\n")
    (paths.komodo / "stacks" / "app" / "compose.yaml").unlink()
    runner = ImageRunner()

    assert pull_images(paths, runner) == 0

    assert "hello:1" not in pulls(runner)
    assert "was not updated" in capsys.readouterr().out


def test_update_containers_recreates_drifted_services_and_holds_the_plane(tmp_path, capsys):
    paths = image_guest(tmp_path)
    runner = ImageRunner(running={"routes", "tailscale"}, refresh={"caddy:1", "tailscale:1"})

    assert update_containers(paths, runner) == 0

    started = ups(runner)
    assert len(started) == 1
    assert started[0][-4:] == ["up", "-d", "--no-deps", "routes"]
    assert "Held back tailscale" in capsys.readouterr().out
    assert not any("-p" in args and "up" in args for args in started)


def test_update_containers_skips_a_stopped_stack_and_recreates_a_running_one(tmp_path):
    paths = image_guest(tmp_path)
    stopped = ImageRunner(refresh={"hello:1"})

    assert update_containers(paths, stopped) == 0
    assert not ups(stopped)

    running = ImageRunner(stack_running=True, refresh={"hello:1"})
    assert update_containers(paths, running) == 0
    started = ups(running)
    assert len(started) == 1
    assert "-p" in started[0] and "app" in started[0]
    assert started[0][-2:] == ["up", "-d"]


def test_update_containers_fails_when_recreate_fails(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner(running={"routes"}, refresh={"caddy:1"}, up=fail("compose failed"))

    with pytest.raises(StratvmError, match="compose failed"):
        update_containers(paths, runner)


def test_pull_then_update_recreates_containers_whose_image_changed(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner(running={"routes"}, stack_running=True, refresh={"caddy:1", "hello:1"})

    assert pull_images(paths, runner) == 0
    assert not ups(runner)

    runner.calls.clear()
    assert update_containers(paths, runner) == 0
    started = ups(runner)
    assert any(args[-4:] == ["up", "-d", "--no-deps", "routes"] for args in started)
    assert any("-p" in args and "app" in args and args[-2:] == ["up", "-d"] for args in started)


def test_update_containers_fails_when_a_stack_cannot_be_listed(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner()
    original = runner.handler

    def handle(args, payload, cwd):
        if "-p" in args and "ps" in args:
            return fail("ps failed")
        return original(args, payload, cwd)

    runner.handler = handle
    with pytest.raises(StratvmError, match="ps failed"):
        update_containers(paths, runner)


def test_update_containers_fails_when_a_stack_cannot_be_recreated(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner(stack_running=True, refresh={"hello:1"})
    original = runner.handler

    def handle(args, payload, cwd):
        if "-p" in args and "up" in args:
            return fail("up failed")
        return original(args, payload, cwd)

    runner.handler = handle
    with pytest.raises(StratvmError, match="up failed"):
        update_containers(paths, runner)


def test_pull_images_fails_when_compose_config_is_not_json(tmp_path):
    paths = image_guest(tmp_path)
    runner = ImageRunner()
    original = runner.handler

    def handle(args, payload, cwd):
        if "config" in args and "--format" in args:
            return ok("not-json")
        return original(args, payload, cwd)

    runner.handler = handle
    with pytest.raises(StratvmError, match="Could not read the compose config"):
        update_containers(paths, runner)


def test_stack_images_fails_when_compose_cannot_list_them(tmp_path):
    run_dir = tmp_path / "app"
    run_dir.mkdir()
    (run_dir / "compose.yaml").write_text("name: hello\n")

    class Broken:
        def run(self, args, **_kwargs):
            return fail("bad compose")

    with pytest.raises(StratvmError, match="bad compose"):
        stack_images(Broken(), run_dir, "app")


def test_pull_images_fails_when_compose_config_fails(tmp_path):
    paths = guest_paths(tmp_path, "admin")

    class Broken:
        def run(self, args, **_kwargs):
            return fail("no compose")

    with pytest.raises(StratvmError, match="no compose"):
        pull_images(paths, Broken())
