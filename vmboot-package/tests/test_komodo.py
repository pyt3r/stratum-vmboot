import json

from vmboot.guest.komodo import (
    KomodoClient,
    action_body,
    api_ok,
    count_of,
    jwt_from,
    private_key_from,
    registry_body,
    registry_id_from,
    stack_body,
    stack_plan,
)


def test_jwt_and_private_key():
    assert jwt_from({"data": {"jwt": "abc"}}) == "abc"
    assert jwt_from({"jwt": "direct"}) == "direct"
    assert jwt_from("nope") == ""
    assert private_key_from({"private_key": "k"}) == "k"
    assert private_key_from({}) == ""


def test_registry_and_api_ok():
    listed = {"data": {"accounts": [{"domain": "ghcr.io", "username": "pyt3r", "id": "acc"}]}}
    assert registry_id_from(listed, "ghcr.io", "pyt3r") == "acc"
    assert registry_id_from(listed, "ghcr.io", "other") == ""
    body = registry_body("ghcr.io", "pyt3r", "token", "acc")
    assert body["id"] == "acc"
    assert body["account"]["token"] == "token"
    assert api_ok({"domain": "ghcr.io"}, "domain", "ghcr.io") == "ok"
    assert api_ok({"error": {"error": "nope"}}, "name", "ghcr.io") == "nope"
    assert api_ok({"data": {"name": "hello"}}, "name", "ghcr.io") == "ok"
    assert count_of({"data": [{}, {}]}) == 2


def test_stack_plan_uses_the_hostname_suffix():
    rows = stack_plan(
        {"stratum-dev-macbook": "server"},
        {},
        ["hello"],
        ["stratum-dev-macbook"],
        "/etc/komodo/stacks",
    )
    assert rows == [
        (
            "hello-dev-macbook",
            "",
            "server",
            "/etc/komodo/stacks/hello",
            "hello",
            "stratum-dev-macbook",
        )
    ]
    created = stack_body(*rows[0][:5], "ghcr.io", "pyt3r")
    assert created["name"] == "hello-dev-macbook"
    assert created["config"]["server_id"] == "server"
    updated = stack_body(
        "hello-dev-macbook",
        "id-1",
        "server",
        "/etc/komodo/stacks/hello",
        "hello",
        "ghcr.io",
        "pyt3r",
    )
    assert updated["id"] == "id-1"
    assert "name" not in updated


class Scripted:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, body, headers):
        self.calls.append((url, json.loads(body) if body else None))
        for suffix, payload in self.routes:
            if url.endswith(suffix):
                return payload
        return "{}"


def _ensure(routes, guests, redeploy=False):
    transport = Scripted(routes)
    client = KomodoClient(transport, "ghcr.io", "pyt3r", attempts=1)
    client.ensure_stacks("jwt", ["hello"], guests, "/etc/komodo/stacks", redeploy=redeploy)
    return transport


def _deploy_urls(transport):
    return [url for url, _body in transport.calls if "/execute/Deploy" in url]


def test_action_body_creates_or_updates():
    created = action_body("start-uat-macbook", "", "let code")
    assert created == {"name": "start-uat-macbook", "config": {"file_contents": "let code"}}
    updated = action_body("start-uat-macbook", "id-1", "let code")
    assert updated == {"id": "id-1", "config": {"file_contents": "let code"}}


def test_ensure_actions_creates_then_updates():
    created = Scripted(
        [
            ("/read/ListActions", "[]"),
            ("/write/CreateAction", '{"name":"start-uat-macbook"}'),
        ]
    )
    KomodoClient(created, "ghcr.io", "pyt3r", attempts=1).ensure_actions(
        "jwt",
        [{"name": "start-uat-macbook", "file_contents": "code"}],
    )
    assert created.calls[0] == ("http://127.0.0.1:9120/read/ListActions", {"limit": 0})
    assert created.calls[1][0].endswith("/write/CreateAction")
    assert created.calls[1][1] == {
        "name": "start-uat-macbook",
        "config": {"file_contents": "code"},
    }
    updated = Scripted(
        [
            ("/read/ListActions", '[{"name":"start-uat-macbook","id":"a1"}]'),
            ("/write/UpdateAction", '{"name":"start-uat-macbook"}'),
        ]
    )
    KomodoClient(updated, "ghcr.io", "pyt3r", attempts=1).ensure_actions(
        "jwt",
        [{"name": "start-uat-macbook", "file_contents": "code"}],
    )
    assert updated.calls[1][0].endswith("/write/UpdateAction")
    assert updated.calls[1][1]["id"] == "a1"
    assert updated.calls[1][1]["config"]["file_contents"] == "code"


def test_ensure_stacks_deploys_after_create_or_update():
    created = _ensure(
        [
            ("/read/ListServers", '[{"name":"stratum-dev-macbook","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"hello-dev-macbook"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ],
        ["stratum-dev-macbook"],
    )
    assert _deploy_urls(created) == ["http://127.0.0.1:9120/execute/DeployStackIfChanged"]
    assert created.calls[-1][1] == {"stack": "hello-dev-macbook"}
    updated = _ensure(
        [
            ("/read/ListServers", '[{"name":"stratum-dev-macbook","id":"s1"}]'),
            ("/read/ListStacks", '[{"name":"hello-dev-macbook","id":"stack-1"}]'),
            ("/write/UpdateStack", '{"name":"hello-dev-macbook"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ],
        ["stratum-dev-macbook"],
    )
    assert any(url.endswith("/write/UpdateStack") for url, _body in updated.calls)
    assert _deploy_urls(updated) == ["http://127.0.0.1:9120/execute/DeployStackIfChanged"]


def test_ensure_stacks_does_not_deploy_a_missing_server():
    transport = _ensure(
        [
            ("/read/ListServers", '[{"name":"stratum-dev-macbook","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"hello-dev-macbook"}'),
            ("/execute/DeployStackIfChanged", '{"success":true}'),
        ],
        ["stratum-dev-macbook", "stratum-uat-macbook"],
    )
    deployed = [
        body["stack"] for url, body in transport.calls if url.endswith("DeployStackIfChanged")
    ]
    assert deployed == ["hello-dev-macbook"]


def test_ensure_stacks_falls_back_when_ifchanged_is_rejected():
    rejected = _ensure(
        [
            ("/read/ListServers", '[{"name":"stratum-dev-macbook","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"hello-dev-macbook"}'),
            ("/execute/DeployStackIfChanged", '{"error":"not found"}'),
            ("/execute/DeployStack", '{"success":true}'),
        ],
        ["stratum-dev-macbook"],
    )
    assert [url.rsplit("/", 1)[-1] for url in _deploy_urls(rejected)] == [
        "DeployStackIfChanged",
        "DeployStack",
    ]
    failed = _ensure(
        [
            ("/read/ListServers", '[{"name":"stratum-dev-macbook","id":"s1"}]'),
            ("/read/ListStacks", "[]"),
            ("/write/CreateStack", '{"name":"hello-dev-macbook"}'),
            ("/execute/DeployStackIfChanged", '{"error":"compose failed"}'),
        ],
        ["stratum-dev-macbook"],
    )
    assert [url.rsplit("/", 1)[-1] for url in _deploy_urls(failed)] == ["DeployStackIfChanged"]


def test_ensure_stacks_redeploy_calls_deploy_stack():
    transport = _ensure(
        [
            ("/read/ListServers", '[{"name":"stratum-dev-macbook","id":"s1"}]'),
            ("/read/ListStacks", '[{"name":"hello-dev-macbook","id":"stack-1"}]'),
            ("/write/UpdateStack", '{"name":"hello-dev-macbook"}'),
            ("/execute/DeployStack", '{"success":true}'),
        ],
        ["stratum-dev-macbook"],
        redeploy=True,
    )
    assert _deploy_urls(transport) == ["http://127.0.0.1:9120/execute/DeployStack"]
