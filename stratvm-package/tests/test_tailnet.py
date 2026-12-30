import io
import json
import urllib.error
from urllib.parse import parse_qs

import pytest
from helpers import INVENTORY, write_file
from stratvm.host.tailnet import Tailnet, client_id_from, same_machine
from stratvm.inventory import load_inventory

TAILNET = INVENTORY.lab.tailnet
HOSTNAME = "lab-uat"


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        if self.payload is None:
            return b""
        if isinstance(self.payload, bytes):
            return self.payload
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeTailscale:
    def __init__(self, devices=None, *, token=None, devices_payload=None):
        self.devices = devices if devices is not None else []
        self.token = {"access_token": "token"} if token is None else token
        self.devices_payload = devices_payload
        self.calls = []

    def __call__(self, request):
        body = request.data.decode() if request.data else ""
        self.calls.append((request.method, request.full_url, body))
        if request.full_url.endswith("/oauth/token"):
            return _Response(self.token)
        if request.full_url.endswith("/devices"):
            if self.devices_payload is not None:
                return _Response(self.devices_payload)
            return _Response({"devices": self.devices})
        return _Response({})


def _secret(root, text):
    write_file(root / "secrets" / "vms" / "uat" / "tailscale.env", text)


def _vm(root):
    return load_inventory(root / "vm" / "inventory.toml").vm("uat")


def _uat_devices():
    return [
        {
            "id": "offline",
            "hostname": HOSTNAME,
            "name": f"{HOSTNAME}.{TAILNET}.ts.net",
            "connectedToControl": False,
        },
        {
            "id": "numbered",
            "hostname": f"{HOSTNAME}-2",
            "name": f"{HOSTNAME}-2.{TAILNET}.ts.net",
            "connectedToControl": False,
        },
        {
            "id": "suffix",
            "hostname": HOSTNAME,
            "name": f"{HOSTNAME}-1.{TAILNET}.ts.net",
            "connectedToControl": True,
        },
        {
            "id": "other",
            "hostname": "lab-dev",
            "name": f"lab-dev.{TAILNET}.ts.net",
            "connectedToControl": False,
        },
    ]


def _calls(api, method=None, suffix=""):
    found = []
    for call_method, url, body in api.calls:
        if method and call_method != method:
            continue
        if suffix and not url.endswith(suffix):
            continue
        found.append((url, body))
    return found


def _deleted(api):
    return [url.rsplit("/", 1)[-1] for url, _body in _calls(api, method="DELETE")]


@pytest.mark.parametrize(
    ("secret", "client_id"),
    [
        ("tskey-client-k123-secret", "k123"),
        ("tskey-auth-abc", ""),
        ("tskey-client-k123", ""),
        ("tskey-client--secret", ""),
    ],
    ids=["client-secret", "auth-key", "missing-secret", "empty-id"],
)
def test_client_id_is_the_middle_segment(secret, client_id):
    assert client_id_from(secret) == client_id


@pytest.mark.parametrize(
    ("device", "matches"),
    [
        ({"hostname": HOSTNAME, "name": f"{HOSTNAME}.{TAILNET}.ts.net"}, True),
        ({"hostname": f"{HOSTNAME}-2", "name": "other"}, True),
        ({"hostname": "wrong", "name": f"{HOSTNAME}.{TAILNET}.ts.net"}, True),
        ({"hostname": "wrong", "name": f"{HOSTNAME}-1.{TAILNET}.ts.net"}, True),
        ({"hostname": "lab-dev", "name": f"lab-dev.{TAILNET}.ts.net"}, False),
        ({"hostname": "wrong", "name": "wrong.example.com"}, False),
        ({"hostname": f"{HOSTNAME}x", "name": f"{HOSTNAME}x.{TAILNET}.ts.net"}, False),
    ],
    ids=[
        "hostname",
        "numbered-hostname",
        "dns-name",
        "numbered-dns",
        "other-vm",
        "foreign-dns",
        "prefix-without-number",
    ],
)
def test_same_machine_matches_hostname_or_numbered_dns(device, matches):
    assert same_machine(device, HOSTNAME, TAILNET) is matches


def test_cleanup_deletes_offline_matches_and_renames_a_suffix(lab_root):
    _secret(lab_root, "TS_CLIENTID=override-id\nTS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(_uat_devices())

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    fields = parse_qs(_calls(api, suffix="/oauth/token")[0][1])
    assert fields["client_id"] == ["override-id"]
    assert fields["scope"] == ["devices:core"]
    assert fields["tags"] == ["tag:lab-uat"]
    assert _deleted(api) == ["offline", "numbered"]
    renames = _calls(api, suffix="/name")
    assert len(renames) == 1
    assert renames[0][0].endswith("/device/suffix/name")
    assert json.loads(renames[0][1]) == {"name": HOSTNAME}
    assert not any(url.endswith("/device/other") for _method, url, _body in api.calls)


def test_cleanup_drops_a_connected_node_before_create(lab_root):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(_uat_devices())

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET, drop_connected=True)

    assert _deleted(api) == ["offline", "numbered", "suffix"]
    assert _calls(api, suffix="/name") == []
    token = parse_qs(_calls(api, suffix="/oauth/token")[0][1])
    assert token["client_id"] == ["k123"]


def test_cleanup_matches_a_node_by_dns_name_when_hostname_differs(lab_root):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(
        [
            {
                "id": "dns-only",
                "hostname": "stale-name",
                "name": f"{HOSTNAME}.{TAILNET}.ts.net",
                "connectedToControl": False,
            }
        ]
    )

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert _deleted(api) == ["dns-only"]


def test_cleanup_uses_node_id_when_id_is_missing(lab_root):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(
        [
            {
                "nodeId": "n-offline",
                "hostname": HOSTNAME,
                "name": f"{HOSTNAME}.{TAILNET}.ts.net",
                "connectedToControl": False,
            }
        ]
    )

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert _deleted(api) == ["n-offline"]


def test_cleanup_strips_quotes_and_query_from_the_client_secret(lab_root):
    _secret(lab_root, 'TS_AUTHKEY="tskey-client-k123-secret?ephemeral=false"\n')
    api = FakeTailscale([])

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    fields = parse_qs(_calls(api, suffix="/oauth/token")[0][1])
    assert fields["client_id"] == ["k123"]
    assert fields["client_secret"] == ["tskey-client-k123-secret"]


def test_cleanup_leaves_a_connected_node_that_already_has_the_hostname(lab_root):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(
        [
            {
                "id": "live",
                "hostname": HOSTNAME,
                "name": f"{HOSTNAME}.{TAILNET}.ts.net",
                "connectedToControl": True,
            }
        ]
    )

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert _deleted(api) == []
    assert _calls(api, suffix="/name") == []


def test_cleanup_does_not_rename_when_two_nodes_are_connected(lab_root):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(
        [
            {
                "id": "one",
                "hostname": HOSTNAME,
                "name": f"{HOSTNAME}-1.{TAILNET}.ts.net",
                "connectedToControl": True,
            },
            {
                "id": "two",
                "hostname": HOSTNAME,
                "name": f"{HOSTNAME}-2.{TAILNET}.ts.net",
                "connectedToControl": True,
            },
        ]
    )

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert _deleted(api) == []
    assert _calls(api, suffix="/name") == []


def test_cleanup_reports_when_create_finds_no_matching_node(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(
        [{"id": "other", "hostname": "lab-dev", "name": f"lab-dev.{TAILNET}.ts.net"}]
    )

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET, drop_connected=True)

    assert _deleted(api) == []
    assert f"No Tailscale node named {HOSTNAME}." in capsys.readouterr().out


def test_cleanup_api_error_does_not_raise(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")

    def explode(_request):
        raise urllib.error.URLError("down")

    Tailnet(opener=explode).cleanup(lab_root, _vm(lab_root), TAILNET, drop_connected=True)

    assert "Tailscale cleanup for lab-uat did not finish." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (b'{"message":"denied"}', "HTTP 403 denied"),
        (b'{"error":"nope"}', "HTTP 403 nope"),
        (b"plain failure", "HTTP 403 plain failure"),
        (b'["not","an","object"]', 'HTTP 403 ["not","an","object"]'),
    ],
    ids=["message", "error-field", "plain-text", "json-array"],
)
def test_cleanup_prints_an_http_error_without_raising(lab_root, capsys, body, detail):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")

    def explode(request):
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "denied",
            hdrs=None,
            fp=io.BytesIO(body),
        )

    Tailnet(opener=explode).cleanup(lab_root, _vm(lab_root), TAILNET)

    out = capsys.readouterr().out
    assert "Tailscale cleanup for lab-uat did not finish." in out
    assert detail in out


def test_cleanup_prints_when_the_token_response_is_empty(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")

    def opener(_request):
        return _Response(None)

    Tailnet(opener=opener).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert "Tailscale did not return an access token." in capsys.readouterr().out


def test_cleanup_prints_when_the_token_response_has_no_access_token(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(token={})

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert "Tailscale did not return an access token." in capsys.readouterr().out
    assert _calls(api, suffix="/devices") == []


def test_cleanup_prints_when_the_device_list_is_missing(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(devices_payload={"devices": None})

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert "Tailscale did not return a device list." in capsys.readouterr().out


def test_cleanup_prints_when_a_response_is_not_json(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")

    def opener(_request):
        return _Response(b"not-json")

    Tailnet(opener=opener).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert "Tailscale returned a response that was not JSON." in capsys.readouterr().out


def test_cleanup_prints_when_a_device_has_no_id(lab_root, capsys):
    _secret(lab_root, "TS_AUTHKEY=tskey-client-k123-secret\n")
    api = FakeTailscale(
        [
            {
                "hostname": HOSTNAME,
                "name": f"{HOSTNAME}.{TAILNET}.ts.net",
                "connectedToControl": False,
            }
        ]
    )

    Tailnet(opener=api).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert "Tailscale device is missing an id." in capsys.readouterr().out


def test_cleanup_without_a_client_secret_does_not_call_the_api(lab_root, capsys):
    called = []

    Tailnet(opener=lambda request: called.append(request)).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert called == []
    assert "No Tailscale OAuth client for uat" in capsys.readouterr().out


def test_cleanup_ignores_an_auth_key_that_is_not_a_client_secret(lab_root):
    _secret(lab_root, "TS_AUTHKEY=tskey-auth-abc\n")
    called = []

    Tailnet(opener=lambda request: called.append(request)).cleanup(lab_root, _vm(lab_root), TAILNET)

    assert called == []
