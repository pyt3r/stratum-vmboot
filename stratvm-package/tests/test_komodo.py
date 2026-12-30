import json

import pytest
from guest_helpers import Scripted
from stratvm.guest.komodo import (
    KomodoClient,
    action_body,
    api_ok,
    count_of,
    jwt_from,
    oid,
    private_key_from,
    procedure_body,
    registry_body,
    registry_id_from,
    stack_body,
    stack_plan,
)


def client(transport, attempts=1):
    komodo = KomodoClient(transport, "ghcr.io", "pyt3r", attempts=attempts)
    komodo.prefix = "lab"
    return komodo


def ensure_stacks(routes, guests, redeploy=False):
    transport = Scripted(routes)
    client(transport).ensure_stacks("jwt", ["app"], guests, "/etc/komodo/stacks", redeploy=redeploy)
    return transport


def deploy_urls(transport):
    return [url for url, _body in transport.calls if "/execute/Deploy" in url]


@pytest.mark.parametrize(
    ("payload", "token"),
    [
        ({"data": {"jwt": "abc"}}, "abc"),
        ({"jwt": "direct"}, "direct"),
        ("nope", ""),
        ({}, ""),
    ],
    ids=["nested", "direct", "not-a-dict", "empty"],
)
def test_jwt_from_reads_the_login_payload(payload, token):
    assert jwt_from(payload) == token


@pytest.mark.parametrize(
    ("payload", "key"),
    [({"private_key": "k"}, "k"), ({}, ""), ("nope", "")],
    ids=["present", "missing", "not-a-dict"],
)
def test_private_key_from_reads_the_created_key(payload, key):
    assert private_key_from(payload) == key


def test_registry_id_from_matches_domain_and_user():
    listed = {"data": {"accounts": [{"domain": "ghcr.io", "username": "pyt3r", "id": "acc"}]}}

    assert registry_id_from(listed, "ghcr.io", "pyt3r") == "acc"
    assert registry_id_from(listed, "ghcr.io", "other") == ""


def test_registry_id_from_reads_an_oid():
    listed = [{"domain": "ghcr.io", "username": "pyt3r", "_id": {"$oid": "abc"}}]

    assert registry_id_from(listed, "ghcr.io", "pyt3r") == "abc"
    assert oid({"_id": {"$oid": "abc"}}) == "abc"


def test_registry_body_includes_an_existing_account_id():
    body = registry_body("ghcr.io", "pyt3r", "token", "acc")

    assert body["id"] == "acc"
    assert body["account"]["token"] == "token"


@pytest.mark.parametrize(
    ("payload", "expect", "result"),
    [
        ({"domain": "ghcr.io"}, "domain", "ok"),
        ({"data": {"domain": "ghcr.io"}}, "domain", "ok"),
        ({"error": {"error": "nope"}}, "name", "nope"),
        ({"data": {"name": "app"}}, "name", "ok"),
        ("nope", "name", "bad"),
        ({}, "domain", "bad"),
    ],
    ids=["domain", "nested-domain", "error", "nested-name", "not-a-dict", "missing-domain"],
)
def test_api_ok_reads_the_komodo_result(payload, expect, result):
    assert api_ok(payload, expect, "ghcr.io") == result


def test_count_of_unwraps_a_data_list():
    assert count_of({"data": [{}, {}]}) == 2
    assert count_of({"data": {}}) == 0


def test_stack_plan_uses_the_hostname_suffix():
    rows = stack_plan(
        {"lab-dev": "server"},
        {},
        ["app"],
        ["lab-dev"],
        "/etc/komodo/stacks",
        prefix="lab",
    )

    assert rows == [
        (
            "app-dev",
            "",
            "server",
            "/etc/komodo/stacks/app",
            "app",
            "lab-dev",
        )
    ]


def test_stack_body_creates_or_updates():
    created = stack_body(
        "app-dev", "", "server", "/etc/komodo/stacks/app", "app", "ghcr.io", "pyt3r"
    )
    updated = stack_body(
        "app-dev",
        "id-1",
        "server",
        "/etc/komodo/stacks/app",
        "app",
        "ghcr.io",
        "pyt3r",
    )

    assert created["name"] == "app-dev"
    assert created["config"]["server_id"] == "server"
    assert updated["id"] == "id-1"
    assert "name" not in updated


def test_stack_body_leaves_the_registry_empty_without_an_account():
    created = stack_body("app-hub", "", "server", "/etc/komodo/stacks/app", "app", "", "")

    assert created["config"]["registry_provider"] == ""
    assert created["config"]["registry_account"] == ""


def test_action_body_creates_or_updates():
    arguments = {"command": "update uat", "wait": ["lab-uat"]}
    created = action_body("stratvm-update-uat", "", "let code", arguments)
    updated = action_body("stratvm-update-uat", "id-1", "let code", arguments)

    assert created == {
        "name": "stratvm-update-uat",
        "config": {
            "file_contents": "let code",
            "arguments": '{"command": "update uat", "wait": ["lab-uat"]}',
            "arguments_format": "json",
        },
    }
    assert updated["id"] == "id-1"
    assert "name" not in updated
    assert updated["config"]["arguments_format"] == "json"
    assert json.loads(updated["config"]["arguments"]) == arguments


def test_procedure_body_creates_or_updates():
    stage = {
        "name": "report",
        "enabled": True,
        "executions": [
            {
                "enabled": True,
                "execution": {"type": "RunAction", "params": {"action": "stratvm-artifacts-all"}},
            }
        ],
    }
    created = procedure_body("stratvm-check-all", "", [stage])
    updated = procedure_body("stratvm-check-all", "p1", [stage])

    assert created["name"] == "stratvm-check-all"
    assert created["config"]["stages"] == [stage]
    assert updated["id"] == "p1"
    assert "name" not in updated


def test_login_returns_the_jwt():
    transport = Scripted([("/auth/login/LoginLocalUser", '{"jwt":"token"}')])

    assert client(transport).login("admin", "pw") == "token"


def test_login_retries_until_core_answers():
    answers = iter(["{}", '{"jwt":"token"}'])
    transport = Scripted([("/auth/login/LoginLocalUser", lambda: next(answers))])
    slept = []
    komodo = client(transport, attempts=2)
    komodo.sleep = slept.append

    assert komodo.login("admin", "pw") == "token"
    assert slept == [1]


def test_login_needs_a_username_and_a_password():
    transport = Scripted([("/auth/login/LoginLocalUser", '{"jwt":"token"}')])

    assert client(transport).login("", "pw") == ""
    assert client(transport).login("admin", "") == ""
    assert transport.calls == []


def test_create_onboarding_key_needs_a_login(capsys):
    transport = Scripted([])

    assert client(transport).create_onboarding_key("", "") == ""
    assert transport.calls == []
    assert "did not accept the admin login" in capsys.readouterr().out


def test_create_onboarding_key_keeps_an_existing_key():
    transport = Scripted([("/read/ListOnboardingKeys", '[{"name":"lab-guests"}]')])

    assert client(transport).create_onboarding_key("jwt", "kept") == ""
    assert not any(url.endswith("/write/CreateOnboardingKey") for url in transport.urls())


def test_create_onboarding_key_reports_a_missing_key(capsys):
    transport = Scripted(
        [
            ("/read/ListOnboardingKeys", "[]"),
            ("/write/CreateOnboardingKey", "{}"),
        ]
    )

    assert client(transport).create_onboarding_key("jwt", "") == ""
    assert "did not return an onboarding key" in capsys.readouterr().out


def test_ensure_registry_skips_an_empty_token(capsys):
    transport = Scripted([])

    client(transport).ensure_registry("jwt", "")
    client(transport).ensure_registry("jwt", "replace-with-github-token")

    assert transport.calls == []
    assert "ghcr-token is empty" in capsys.readouterr().out


def test_ensure_registry_updates_an_existing_account():
    transport = Scripted(
        [
            (
                "/read/ListImageRegistryAccounts",
                '[{"domain":"ghcr.io","username":"pyt3r","id":"acc"}]',
            ),
            ("/write/UpdateImageRegistryAccount", '{"domain":"ghcr.io"}'),
        ]
    )

    client(transport).ensure_registry("jwt", "token")

    assert transport.calls[-1][0].endswith("/write/UpdateImageRegistryAccount")
    assert transport.calls[-1][1]["id"] == "acc"


def test_ensure_registry_reports_a_failed_write(capsys):
    transport = Scripted(
        [
            ("/read/ListImageRegistryAccounts", "[]"),
            ("/write/CreateImageRegistryAccount", '{"error":"nope"}'),
        ]
    )

    client(transport).ensure_registry("jwt", "token")

    assert "Could not configure the Komodo GHCR provider" in capsys.readouterr().out


def test_wait_for_servers_times_out(capsys):
    transport = Scripted([("/read/ListServers", "[]")])

    assert client(transport).wait_for_servers("jwt", ["lab-dev"]) is False
    assert "Timed out waiting for the Komodo servers." in capsys.readouterr().out


def test_ensure_actions_creates_a_missing_action():
    row = {
        "name": "stratvm-start-uat",
        "script": "run",
        "arguments": {"server": "lab-admin", "command": "start uat"},
    }
    created = Scripted(
        [
            ("/read/ListActions", "[]"),
            ("/write/CreateAction", '{"name":"stratvm-start-uat"}'),
        ]
    )

    client(created).ensure_actions("jwt", {"run": "let code"}, [row])

    assert created.calls[0] == ("http://127.0.0.1:9120/read/ListActions", {"limit": 0})
    assert created.calls[1][0].endswith("/write/CreateAction")
    assert created.calls[1][1]["name"] == "stratvm-start-uat"
    assert created.calls[1][1]["config"]["file_contents"] == "let code"
    assert created.calls[1][1]["config"]["arguments_format"] == "json"
    assert json.loads(created.calls[1][1]["config"]["arguments"]) == row["arguments"]


def test_ensure_actions_updates_an_existing_action():
    row = {
        "name": "stratvm-start-uat",
        "script": "run",
        "arguments": {"server": "lab-admin", "command": "start uat"},
    }
    updated = Scripted(
        [
            ("/read/ListActions", '[{"name":"stratvm-start-uat","id":"a1"}]'),
            ("/write/UpdateAction", '{"name":"stratvm-start-uat"}'),
        ]
    )

    client(updated).ensure_actions("jwt", {"run": "let code"}, [row])

    assert updated.calls[1][0].endswith("/write/UpdateAction")
    assert updated.calls[1][1]["id"] == "a1"
    assert updated.calls[1][1]["config"]["file_contents"] == "let code"
    assert json.loads(updated.calls[1][1]["config"]["arguments"])["command"] == "start uat"


def test_ensure_actions_skips_an_unknown_script(capsys):
    transport = Scripted(
        [
            ("/read/ListActions", "[]"),
            ("/write/CreateAction", '{"name":"stratvm-start-dev"}'),
        ]
    )

    client(transport).ensure_actions(
        "jwt",
        {"run": "let code"},
        [
            {
                "name": "stratvm-start-dev",
                "script": "run",
                "arguments": {"server": "lab-admin", "command": "start"},
            },
            {
                "name": "stratvm-wait-dev",
                "script": "missing",
                "arguments": {"server": "lab-dev"},
            },
        ],
    )

    written = [body["name"] for url, body in transport.calls if url.endswith("/write/CreateAction")]
    assert written == ["stratvm-start-dev"]
    assert "unknown script" in capsys.readouterr().out


def test_ensure_actions_deletes_stale_names():
    listed = [
        {"name": "stratvm-start-dev", "id": "keep"},
        {"name": "stratvm-start-old", "id": "stale-new"},
        {"name": "start-dev", "id": "stale-old"},
        {"name": "stop-all-macbook", "id": "stale-group"},
        {"name": "restart-uat-linux", "id": "stale-restart"},
        {"name": "update-images-admin", "id": "stale-images"},
        {"name": "hello-custom", "id": "custom"},
    ]
    transport = Scripted(
        [
            ("/read/ListActions", json.dumps(listed)),
            ("/write/UpdateAction", '{"name":"stratvm-start-dev"}'),
            ("/write/DeleteAction", '{"name":"gone"}'),
        ]
    )

    client(transport).ensure_actions(
        "jwt",
        {"run": "let code"},
        [
            {
                "name": "stratvm-start-dev",
                "script": "run",
                "arguments": {"server": "lab-admin", "command": "start dev"},
            }
        ],
    )

    deletes = [body["id"] for url, body in transport.calls if url.endswith("/write/DeleteAction")]
    assert set(deletes) == {"stale-new"}
    assert "custom" not in deletes
    assert "keep" not in deletes


def test_ensure_actions_reports_a_failed_write(capsys):
    transport = Scripted(
        [
            ("/read/ListActions", "[]"),
            ("/write/CreateAction", '{"error":"nope"}'),
        ]
    )

    client(transport).ensure_actions(
        "jwt",
        {"run": "let code"},
        [{"name": "stratvm-start-dev", "script": "run", "arguments": {}}],
    )

    assert "Could not configure Komodo action stratvm-start-dev" in capsys.readouterr().out


def test_ensure_procedures_creates_a_missing_procedure():
    row = {
        "name": "stratvm-check-all",
        "stages": [{"name": "registry", "enabled": True, "executions": []}],
    }
    transport = Scripted(
        [
            ("/read/ListProcedures", "[]"),
            ("/write/CreateProcedure", '{"name":"stratvm-check-all"}'),
        ]
    )

    client(transport).ensure_procedures("jwt", [row])

    assert transport.calls[1][0].endswith("/write/CreateProcedure")
    assert transport.calls[1][1]["name"] == "stratvm-check-all"
    assert transport.calls[1][1]["config"]["stages"] == row["stages"]


def test_ensure_procedures_creates_and_deletes_stale_names():
    row = {
        "name": "stratvm-check-all",
        "stages": [{"name": "registry", "enabled": True, "executions": []}],
    }
    transport = Scripted(
        [
            (
                "/read/ListProcedures",
                '[{"name":"stratvm-check-all","id":"keep"},{"name":"stratvm-old","id":"stale"},'
                '{"name":"custom","id":"custom"}]',
            ),
            ("/write/UpdateProcedure", '{"name":"stratvm-check-all"}'),
            ("/write/DeleteProcedure", '{"name":"gone"}'),
        ]
    )

    client(transport).ensure_procedures("jwt", [row])

    assert transport.calls[0][0].endswith("/read/ListProcedures")
    assert transport.calls[1][0].endswith("/write/UpdateProcedure")
    assert transport.calls[1][1]["id"] == "keep"
    assert transport.calls[1][1]["config"]["stages"] == row["stages"]
    deletes = [
        body["id"] for url, body in transport.calls if url.endswith("/write/DeleteProcedure")
    ]
    assert deletes == ["stale"]


def test_ensure_stacks_deploys_after_create():
    created = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ],
        ["lab-dev"],
    )

    assert deploy_urls(created) == ["http://127.0.0.1:9120/execute/DeployStackIfChanged"]
    assert created.calls[-1][1] == {"stack": "app-dev"}


def test_ensure_stacks_deploys_after_update():
    updated = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", '[{"name":"app-dev","id":"stack-1"}]'),
            ("/write/UpdateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ],
        ["lab-dev"],
    )

    assert any(url.endswith("/write/UpdateStack") for url, _body in updated.calls)
    assert deploy_urls(updated) == ["http://127.0.0.1:9120/execute/DeployStackIfChanged"]


def test_ensure_stacks_does_not_deploy_a_missing_server():
    transport = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ],
        ["lab-dev", "lab-uat"],
    )

    deployed = [
        body["stack"] for url, body in transport.calls if url.endswith("DeployStackIfChanged")
    ]
    assert deployed == ["app-dev"]


def test_ensure_stacks_falls_back_when_ifchanged_is_rejected():
    rejected = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStackIfChanged", '{"error":"not found"}'),
            ("/execute/DeployStack", '{"success":true}'),
        ],
        ["lab-dev"],
    )

    assert [url.rsplit("/", 1)[-1] for url in deploy_urls(rejected)] == [
        "DeployStackIfChanged",
        "DeployStack",
    ]


def test_ensure_stacks_does_not_fall_back_on_a_compose_failure():
    failed = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStackIfChanged", '{"error":"compose failed"}'),
        ],
        ["lab-dev"],
    )

    assert [url.rsplit("/", 1)[-1] for url in deploy_urls(failed)] == ["DeployStackIfChanged"]


def test_ensure_stacks_redeploy_calls_deploy_stack():
    transport = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", '[{"name":"app-dev","id":"stack-1"}]'),
            ("/write/UpdateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStack", '{"success":true}'),
        ],
        ["lab-dev"],
        redeploy=True,
    )

    assert deploy_urls(transport) == ["http://127.0.0.1:9120/execute/DeployStack"]


def test_ensure_stacks_reports_a_failed_redeploy(capsys):
    transport = ensure_stacks(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", '[{"name":"app-dev","id":"stack-1"}]'),
            ("/write/UpdateStack", '{"name":"app-dev"}'),
            ("/execute/DeployStack", '{"error":"compose failed"}'),
        ],
        ["lab-dev"],
        redeploy=True,
    )

    assert deploy_urls(transport) == ["http://127.0.0.1:9120/execute/DeployStack"]
    assert "Could not deploy Komodo stack app-dev" in capsys.readouterr().out


def test_ensure_stacks_omits_the_registry_account_when_asked():
    transport = Scripted(
        [
            ("/read/ListServers", '[{"name":"lab-hub","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"app-hub"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ]
    )

    client(transport).ensure_stacks(
        "jwt", ["app"], ["lab-hub"], "/etc/komodo/stacks", account=False
    )

    created = next(body for url, body in transport.calls if url.endswith("/write/CreateStack"))
    assert created["config"]["registry_provider"] == ""
    assert created["config"]["registry_account"] == ""


def test_ensure_stacks_reports_a_failed_create(capsys):
    transport = Scripted(
        [
            ("/read/ListServers", '[{"name":"lab-dev","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"error":"nope"}'),
        ]
    )

    client(transport).ensure_stacks("jwt", ["app"], ["lab-dev"], "/etc/komodo/stacks")

    assert "Could not configure Komodo stack app-dev" in capsys.readouterr().out
    assert not deploy_urls(transport)


def test_wait_for_ok_reads_server_state():
    transport = Scripted([("/read/GetServerState", '{"status":"Ok"}')])

    assert client(transport).wait_for_ok("jwt", ["lab-hub"]) is True


def test_wait_for_ok_times_out_when_the_server_is_not_ok(capsys):
    waiting = Scripted([("/read/GetServerState", '{"status":"NotOk"}')])

    assert client(waiting).wait_for_ok("jwt", ["lab-hub"]) is False
    assert "Timed out waiting for the Komodo servers to report Ok." in capsys.readouterr().out


def test_serve_http_writes_the_status_and_body(monkeypatch, capfd):
    from stratvm.guest.komodo import serve_http

    class Response:
        status = 200
        headers = {"ETag": "1"}

        def read(self):
            return b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda _req: Response())

    assert serve_http('{"url":"http://127.0.0.1/","method":"GET","response_headers":true}') == 0
    out = capfd.readouterr().out
    assert out.startswith("200\n")
    assert '"etag": "1"' in out
    assert out.endswith("ok")


def test_serve_http_returns_an_http_error_status(monkeypatch, capfd):
    import urllib.error

    from stratvm.guest.komodo import serve_http

    error = urllib.error.HTTPError("http://127.0.0.1/", 404, "missing", {"ETag": "2"}, None)
    error.read = lambda: b"gone"
    monkeypatch.setattr("urllib.request.urlopen", lambda _req: (_ for _ in ()).throw(error))

    assert serve_http('{"url":"http://127.0.0.1/"}') == 0
    assert capfd.readouterr().out.startswith("404\n")


def test_serve_http_fails_when_the_host_is_unreachable(monkeypatch):
    import urllib.error

    from stratvm.guest.komodo import serve_http

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda _req: (_ for _ in ()).throw(urllib.error.URLError("down")),
    )

    assert serve_http('{"url":"http://127.0.0.1/"}') == 1
