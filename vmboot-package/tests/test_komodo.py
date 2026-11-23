from vmboot.guest.komodo import (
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
