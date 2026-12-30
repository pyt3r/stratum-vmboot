import json

import pytest
from guest_helpers import copy_inventory, guest_paths, guest_runner, write_admin_secrets
from helpers import FakeRunner, ok
from stratvm.errors import StratvmError
from stratvm.guest.roles import guest_artifacts, relay


def test_relay_runs_ssh_in_the_tailscale_network(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    runner = guest_runner()

    assert relay(paths, runner, ["macbook", "restart", "uat"]) == 0

    assert ["docker", "inspect", "--format", "{{.State.Pid}}", "cid"] in [
        call["args"] for call in runner.calls
    ]
    ssh = [call for call in runner.calls if call["args"][0] == "nsenter"]
    assert ssh[0]["stream"] is True
    assert ssh[0]["input"] is None
    assert ssh[0]["args"] == [
        "nsenter",
        "--net=/proc/4242/ns/net",
        "ssh",
        "-i",
        f"{paths.secrets}/komodo-relay/id_ed25519",
        "-o",
        f"UserKnownHostsFile={paths.secrets}/komodo-relay/known_hosts",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "lab@lab-mac",
        "restart",
        "uat",
    ]


def test_relay_sends_the_onboarding_key_for_the_named_host(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    (paths.secrets / "komodo.env").write_text("KOMODO_ONBOARDING_KEY=relay-key\n")
    runner = guest_runner()

    assert relay(paths, runner, ["desktop", "create", "uat-linux"]) == 0

    ssh = [call for call in runner.calls if call["args"][0] == "nsenter"]
    assert ssh[0]["input"] == "relay-key\n"
    assert ssh[0]["args"][-4:] == ["desktop", "create", "uat-linux", "--key-stdin"]


def test_relay_refuses_an_unknown_host(tmp_path):
    paths = guest_paths(tmp_path, "admin")

    with pytest.raises(StratvmError, match="RELAY_SSH_MISSING"):
        relay(paths, guest_runner(), ["missing", "start", "uat-linux"])


def test_relay_can_capture_the_remote_output(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    runner = guest_runner()

    result = relay(paths, runner, ["macbook", "box-status"], capture=True)

    assert result.code == 0
    ssh = [call for call in runner.calls if call["args"][0] == "nsenter"]
    assert ssh[0]["stream"] is False
    assert ssh[0]["args"][-2:] == ["lab@lab-mac", "box-status"]


def test_relay_strips_a_leading_separator(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    runner = guest_runner()

    assert relay(paths, runner, ["--", "macbook", "box-status"], capture=True).code == 0

    ssh = [call for call in runner.calls if call["args"][0] == "nsenter"]
    assert ssh[0]["args"][-2:] == ["lab@lab-mac", "box-status"]


def test_relay_runs_only_on_the_admin_guest(tmp_path):
    paths = guest_paths(tmp_path, "dev")

    with pytest.raises(StratvmError, match="admin guest"):
        relay(paths, guest_runner(), ["macbook", "restart", "uat"])


@pytest.mark.parametrize(
    "args",
    [[], ["macbook"]],
    ids=["empty", "host-only"],
)
def test_relay_needs_a_host_and_a_command(tmp_path, args):
    paths = guest_paths(tmp_path, "admin")

    with pytest.raises(StratvmError, match="Name a host and a host command"):
        relay(paths, guest_runner(), args)


def test_relay_refuses_an_empty_onboarding_key(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    (paths.secrets / "komodo.env").write_text("KOMODO_ONBOARDING_KEY=\n")

    with pytest.raises(StratvmError, match="KOMODO_ONBOARDING_KEY"):
        relay(paths, guest_runner(), ["macbook", "create", "uat"])


def test_relay_refuses_when_tailscale_is_down(tmp_path):
    paths = guest_paths(tmp_path, "admin")

    def handle(args, _input, _cwd):
        if args[:2] == ["docker", "compose"] and "-q" in args:
            return ok("")
        return ok()

    with pytest.raises(StratvmError, match="tailscale container is not running"):
        relay(paths, FakeRunner(handle), ["macbook", "restart", "uat"])


def test_relay_refuses_a_missing_vm_env(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    (paths.generated / "vm.env").unlink()

    with pytest.raises(StratvmError, match="Missing"):
        relay(paths, guest_runner(), ["macbook", "restart", "uat"])


def artifact_paths(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    copy_inventory(paths)
    write_admin_secrets(paths)
    return paths


def test_guest_artifacts_prints_the_report(tmp_path, capsys):
    paths = artifact_paths(tmp_path)

    assert (
        guest_artifacts(
            paths,
            None,
            fetch=lambda _path, headers=None: (200, {}, "{}"),
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, '{"vms":[]}'),
        )
        == 0
    )
    assert "VM" in capsys.readouterr().out


def test_guest_artifacts_can_print_json(tmp_path, capsys):
    paths = artifact_paths(tmp_path)

    assert (
        guest_artifacts(
            paths,
            None,
            as_json=True,
            fetch=lambda _path, headers=None: (200, {}, "{}"),
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, '{"vms":[]}'),
        )
        == 0
    )
    assert capsys.readouterr().out.lstrip().startswith("[")


def test_guest_artifacts_runs_only_on_the_admin_guest(tmp_path):
    paths = guest_paths(tmp_path, "dev")
    copy_inventory(paths)

    with pytest.raises(StratvmError, match="admin guest"):
        guest_artifacts(paths, guest_runner())


def test_guest_artifacts_refuses_an_unknown_vm(tmp_path):
    paths = artifact_paths(tmp_path)

    with pytest.raises(StratvmError, match="Unknown VM"):
        guest_artifacts(
            paths,
            None,
            vm="nope",
            fetch=lambda _path, headers=None: (200, {}, "{}"),
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, ""),
        )


def test_guest_artifacts_names_the_check_for_one_vm(tmp_path):
    paths = artifact_paths(tmp_path)

    with pytest.raises(StratvmError, match="stratvm-check-dev"):
        guest_artifacts(
            paths,
            None,
            vm="dev",
            fetch=lambda _path, headers=None: (503, {}, ""),
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, ""),
        )


def test_guest_artifacts_needs_the_tailscale_container(tmp_path):
    paths = artifact_paths(tmp_path)

    def handle(args, _input, _cwd):
        if args[:2] == ["docker", "compose"] and "-q" in args:
            return ok("")
        return ok()

    with pytest.raises(StratvmError, match="tailscale container is not running"):
        guest_artifacts(
            paths,
            FakeRunner(handle),
            read=lambda _method, _params: [],
            box_status=lambda _host: (0, ""),
        )


def test_guest_artifacts_needs_the_komodo_container(tmp_path):
    paths = artifact_paths(tmp_path)

    def handle(args, _input, _cwd):
        if args[:2] == ["docker", "compose"] and "-q" in args:
            service = args[-1]
            return ok("cid\n" if service == "tailscale" else "")
        return ok()

    with pytest.raises(StratvmError, match="komodo container is not running"):
        guest_artifacts(
            paths,
            FakeRunner(handle),
            fetch=lambda _path, headers=None: (200, {}, "{}"),
            box_status=lambda _host: (0, '{"vms":[]}'),
        )


def test_guest_artifacts_refuses_a_failed_komodo_login(tmp_path):
    paths = artifact_paths(tmp_path)

    def handle(args, payload, _cwd):
        if args[:2] == ["docker", "compose"] and "-q" in args:
            return ok("cid\n")
        if args[:4] == ["docker", "inspect", "--format", "{{.State.Pid}}"]:
            return ok("4242\n")
        if args and args[0] == "nsenter":
            return ok("200\n{}")
        return ok()

    with pytest.raises(StratvmError, match="did not accept the admin login"):
        guest_artifacts(
            paths,
            FakeRunner(handle),
            fetch=lambda _path, headers=None: (200, {}, "{}"),
            box_status=lambda _host: (0, '{"vms":[]}'),
        )


def test_guest_artifacts_reads_the_registry_and_hosts(tmp_path, capsys):
    paths = artifact_paths(tmp_path)

    def handle(args, payload, _cwd):
        if args[:2] == ["docker", "compose"] and "-q" in args:
            return ok("cid\n")
        if args[:4] == ["docker", "inspect", "--format", "{{.State.Pid}}"]:
            return ok("4242\n")
        if args and args[0] == "nsenter" and "ssh" in args:
            return ok('{"vms":[]}')
        if args and args[0] == "nsenter":
            request = json.loads(payload)
            url = request["url"]
            if url.endswith("/v2/"):
                return ok("200\n{}\n{}")
            if "LoginLocalUser" in url:
                return ok('200\n{"jwt":"token"}')
            if "ListServers" in url:
                return ok("200\n[]")
            return ok("200\n{}")
        return ok()

    runner = FakeRunner(handle)
    assert guest_artifacts(paths, runner, vm="admin") == 0
    assert "VM" in capsys.readouterr().out
    http = [call for call in runner.calls if call["args"][:1] == ["nsenter"] and call["input"]]
    assert any("/v2/" in (call["input"] or "") for call in http)
    ssh = [
        call for call in runner.calls if call["args"][:1] == ["nsenter"] and "ssh" in call["args"]
    ]
    assert ssh
