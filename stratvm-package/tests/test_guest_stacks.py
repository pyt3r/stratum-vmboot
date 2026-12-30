import json

import pytest
from guest_helpers import (
    REGISTRY_HOST,
    KomodoHub,
    guest_paths,
    guest_runner,
    set_vm_env,
    write_admin_secrets,
    write_stack,
)
from stratvm.errors import StratvmError
from stratvm.guest.roles import sync_guest_stacks
from stratvm.guest.stack import install_stack_files


def stack_admin(tmp_path):
    paths = guest_paths(tmp_path, "admin")
    write_admin_secrets(paths)
    write_stack(paths)
    return paths


def test_sync_stacks_is_admin_only(tmp_path):
    paths = guest_paths(tmp_path, "uat")

    with pytest.raises(StratvmError, match="admin guest"):
        sync_guest_stacks(paths, guest_runner(), attempts=1)


def test_sync_stacks_can_target_one_server(tmp_path):
    paths = stack_admin(tmp_path)
    creates = []

    class Transport:
        def request(self, method, url, body, headers):
            if url.endswith("/auth/login/LoginLocalUser"):
                return '{"jwt":"token"}'
            if url.endswith("/read/ListServers"):
                rows = ["lab-dev", "lab-uat", "lab-uat-linux"]
                encoded = ",".join(f'{{"name":"{name}","id":"{name}"}}' for name in rows)
                return f"[{encoded}]"
            if url.endswith("/read/ListStacks"):
                return "[]"
            if url.endswith("/write/CreateStack"):
                creates.append(json.loads(body)["name"])
                return '{"name":"app"}'
            if "DeployStack" in url:
                return '{"success":true}'
            return "{}"

    assert (
        sync_guest_stacks(
            paths, guest_runner(), transport=Transport(), attempts=1, server="lab-dev"
        )
        == 0
    )
    assert creates == ["app-dev"]


def test_sync_stacks_redeploy_uses_deploy_stack(tmp_path):
    paths = stack_admin(tmp_path)
    urls = []

    class Transport:
        def request(self, method, url, body, headers):
            urls.append(url)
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

    assert (
        sync_guest_stacks(
            paths,
            guest_runner(),
            transport=Transport(),
            attempts=1,
            server="lab-uat",
            redeploy=True,
        )
        == 0
    )
    deploys = [url.rsplit("/", 1)[-1] for url in urls if "Deploy" in url]
    assert deploys == ["DeployStack"]


def test_sync_stacks_ignores_an_unknown_server(tmp_path, capsys):
    paths = stack_admin(tmp_path)
    transport = KomodoHub()

    assert (
        sync_guest_stacks(paths, guest_runner(), transport=transport, attempts=1, server="nope")
        == 0
    )
    assert "not a Komodo stack server" in capsys.readouterr().out
    assert not any(url.endswith("CreateStack") for url in transport.urls)


def test_sync_stacks_refuses_a_failed_login(tmp_path):
    paths = stack_admin(tmp_path)

    class Refused:
        def request(self, method, url, body, headers):
            return "{}"

    with pytest.raises(StratvmError, match="did not accept the admin login"):
        sync_guest_stacks(paths, guest_runner(), transport=Refused(), attempts=1)


def test_sync_stacks_waits_for_the_core_server(tmp_path):
    paths = stack_admin(tmp_path)
    set_vm_env(paths, KOMODO_STACK_SERVERS="lab-admin")
    urls = []

    class Transport(KomodoHub):
        def request(self, method, url, body, headers):
            urls.append(url)
            return super().request(method, url, body, headers)

    transport = Transport(servers=[{"name": "lab-admin", "id": "s1"}])
    assert (
        sync_guest_stacks(
            paths, guest_runner(), transport=transport, attempts=1, server="lab-admin"
        )
        == 0
    )
    assert any(url.endswith("/read/GetServerState") for url in urls)


def test_sync_stacks_refuses_invalid_actions_json(tmp_path):
    paths = stack_admin(tmp_path)
    manifest = paths.work / "komodo"
    manifest.mkdir()
    (manifest / "actions.json").write_text("{")

    with pytest.raises(StratvmError, match="Could not read"):
        sync_guest_stacks(paths, guest_runner(), transport=KomodoHub(), attempts=1)


def test_sync_stacks_refuses_an_incomplete_actions_manifest(tmp_path):
    paths = stack_admin(tmp_path)
    manifest = paths.work / "komodo"
    manifest.mkdir()
    (manifest / "actions.json").write_text('{"scripts":{},"actions":[],"procedures":[]}\n')

    with pytest.raises(StratvmError, match="scripts map"):
        sync_guest_stacks(paths, guest_runner(), transport=KomodoHub(), attempts=1)


def test_install_stack_files_writes_registry_env(tmp_path):
    work = tmp_path / "work"
    hello = work / "stacks" / "app"
    hello.mkdir(parents=True)
    (work / "stacks" / "list").write_text("stacks/app/compose.yaml\n")
    (hello / "compose.yaml").write_text("name: hello\n")

    names = install_stack_files(work, tmp_path / "komodo", {"STRATVM_REGISTRY": REGISTRY_HOST})

    assert names == ["app"]
    env = tmp_path / "komodo" / "stacks" / "app" / ".env"
    assert env.read_text() == f"STRATVM_REGISTRY={REGISTRY_HOST}\n"
    assert (tmp_path / "komodo" / "stacks" / "app" / "compose.yaml").is_file()


def test_install_stack_files_writes_image_refs(tmp_path):
    work = tmp_path / "work"
    hello = work / "stacks" / "app"
    hello.mkdir(parents=True)
    (work / "stacks" / "list").write_text("stacks/app/compose.yaml\n")
    (hello / "compose.yaml").write_text("name: hello\n")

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


def test_install_stack_files_skips_a_missing_compose(tmp_path, capsys):
    work = tmp_path / "work"
    (work / "stacks").mkdir(parents=True)
    (work / "stacks" / "list").write_text("stacks/app/compose.yaml\n")

    names = install_stack_files(work, tmp_path / "komodo", {"STRATVM_REGISTRY": REGISTRY_HOST})

    assert names == []
    assert "was not copied" in capsys.readouterr().out
