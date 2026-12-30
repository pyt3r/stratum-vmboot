import json
from urllib.parse import parse_qs

import pytest
from helpers import write_file
from stratvm.errors import StratvmError
from stratvm.host.tailnet_client import provision_client
from stratvm.hujson import strip_hujson

POLICY = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"]
  },
  "grants": [
    {
      "src": ["tag:lab-admin"],
      "dst": ["tag:lab-admin"],
      "ip": ["*"]
    }
  ]
}
"""

OAUTH_ENV = "TS_CLIENTID=kPROV\nTS_AUTHKEY=tskey-client-kPROV-secret\n"
TOKEN_OK = {
    "access_token": "tok",
    "scope": "policy_file oauth_keys auth_keys devices:core",
    "tags": "tag:cli-provisioned",
}


class FakeHttp:
    def __init__(self):
        self.policy = POLICY
        self.etag = '"v1"'
        self.puts = 0
        self.client_id = "kNEW"
        self.token_calls = []
        self.refuse_token = False
        self.missing_scopes = False
        self.policy_status = 200
        self.policy_headers = None
        self.put_status = 200
        self.put_always_conflict = False
        self.create_status = 200
        self.create_payload = None
        self.key_payload = {"scopes": ["auth_keys", "devices:core"], "tags": ["tag:lab-uat"]}
        self.validate_status = 200
        self.get_client_status = 200
        self.gets = 0
        self.policy_on_retry = None
        self.headers_none = False
        self.token_raw = None
        self.drop_tag_after_put = False

    def __call__(
        self,
        method,
        path,
        token,
        body=None,
        content_type=None,
        accept="application/json",
        extra_headers=None,
        auth=True,
    ):
        if path == "/api/v2/oauth/token":
            self.token_calls.append(body.decode() if body else "")
            fields = parse_qs(body.decode() if body else "")
            if self.token_raw is not None:
                return 401, {}, self.token_raw
            if self.refuse_token:
                return 401, {}, b'{"message":"invalid_client"}'
            if self.missing_scopes and "scope" in fields:
                return 400, {}, b'{"message":"invalid_scope"}'
            payload = dict(TOKEN_OK)
            if self.missing_scopes:
                payload = {
                    "access_token": "tok",
                    "scope": "auth_keys",
                    "tags": "tag:other",
                }
            return 200, {}, json.dumps(payload).encode()
        if path == "/api/v2/tailnet/-/acl" and method == "GET":
            self.gets += 1
            headers = {"ETag": self.etag} if self.policy_headers is None else self.policy_headers
            if self.headers_none:
                headers = None
            policy = self.policy
            if self.policy_on_retry is not None and self.gets > 1:
                policy = self.policy_on_retry
            if self.drop_tag_after_put and self.puts:
                policy = POLICY
            return self.policy_status, headers, policy.encode()
        if path == "/api/v2/tailnet/-/acl/validate":
            return self.validate_status, {}, b'{"message":"invalid"}'
        if path == "/api/v2/tailnet/-/acl" and method == "POST":
            self.puts += 1
            if self.put_always_conflict:
                return 412, {}, b'{"message":"conflict"}'
            if self.put_status != 200:
                return self.put_status, {}, b'{"message":"nope"}'
            self.policy = body.decode()
            self.etag = '"v3"'
            return 200, {}, b"{}"
        if path == "/api/v2/tailnet/-/keys" and method == "POST":
            if self.create_status != 200:
                return self.create_status, {}, b'{"message":"create failed"}'
            payload = self.create_payload or {
                "id": self.client_id,
                "key": "tskey-client-kNEW-secret",
            }
            return 200, {}, json.dumps(payload).encode()
        if path == f"/api/v2/tailnet/-/keys/{self.client_id}":
            if self.get_client_status != 200:
                return self.get_client_status, {}, b"client missing"
            return 200, {}, json.dumps(self.key_payload).encode()
        return 404, {}, b'{"message":"missing"}'


def _api_lab(lab_root, text="TS_APIKEY=tskey-api-secret\n"):
    write_file(lab_root / "secrets" / "tailscale.env", text)
    return lab_root


def _secret_path(root):
    return root / "secrets" / "vms" / "uat" / "tailscale.env"


def test_oauth_client_login_requests_policy_and_delegated_scopes(lab_root):
    root = _api_lab(lab_root, OAUTH_ENV)
    http = FakeHttp()

    assert provision_client("uat", http=http, root=root) == 0

    assert len(http.token_calls) == 1
    fields = parse_qs(http.token_calls[0])
    assert fields["client_id"] == ["kPROV"]
    assert fields["client_secret"] == ["tskey-client-kPROV-secret"]
    assert fields["grant_type"] == ["client_credentials"]
    assert "policy_file" in fields["scope"][0]
    assert "oauth_keys" in fields["scope"][0]
    assert "auth_keys" in fields["scope"][0]
    assert "devices:core" in fields["scope"][0]
    assert fields["tags"] == ["tag:cli-provisioned"]
    assert _secret_path(root).is_file()


def test_oauth_login_reports_missing_scopes(lab_root):
    root = _api_lab(lab_root, OAUTH_ENV)
    http = FakeHttp()
    http.missing_scopes = True

    with pytest.raises(StratvmError, match="This client grants auth_keys as tag:other"):
        provision_client("uat", http=http, root=root)

    assert len(http.token_calls) == 2
    assert "scope" in parse_qs(http.token_calls[0])
    assert "scope" not in parse_qs(http.token_calls[1])
    assert not _secret_path(root).exists()


def test_oauth_login_reports_refused_credentials(lab_root):
    root = _api_lab(lab_root, OAUTH_ENV)
    http = FakeHttp()
    http.refuse_token = True

    with pytest.raises(StratvmError, match="invalid_client"):
        provision_client("uat", http=http, root=root)

    assert len(http.token_calls) == 2
    assert not _secret_path(root).exists()


def test_existing_secret_is_kept_without_force(lab_root):
    root = _api_lab(lab_root)
    dest = write_file(_secret_path(root), "TS_AUTHKEY=tskey-client-old-secret\n")
    http = FakeHttp()

    with pytest.raises(StratvmError, match="already has TS_AUTHKEY"):
        provision_client("uat", http=http, root=root)

    assert dest.read_text() == "TS_AUTHKEY=tskey-client-old-secret\n"
    assert http.puts == 0
    assert http.token_calls == []


def test_force_replaces_an_existing_secret(lab_root):
    root = _api_lab(lab_root)
    write_file(_secret_path(root), "TS_AUTHKEY=tskey-client-old-secret\n")
    http = FakeHttp()

    assert provision_client("uat", force=True, http=http, root=root) == 0

    assert "tskey-client-kNEW-secret" in _secret_path(root).read_text()
    assert "tskey-client-old-secret" not in _secret_path(root).read_text()


def test_missing_provisioning_credentials_are_rejected(lab_root):
    http = FakeHttp()

    with pytest.raises(StratvmError, match="missing provisioning credentials"):
        provision_client("uat", http=http, root=lab_root)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("TS_APIKEY=not-a-key\n", "TS_APIKEY must start with tskey-api-"),
        ("TS_CLIENTID=kPROV\n", "needs TS_APIKEY, or TS_CLIENTID and TS_AUTHKEY"),
        (
            "TS_AUTHKEY=tskey-client-kPROV-secret\n",
            "needs TS_APIKEY, or TS_CLIENTID and TS_AUTHKEY",
        ),
    ],
    ids=["bad-api-key", "client-id-only", "client-secret-only"],
)
def test_incomplete_provisioning_credentials_are_rejected(lab_root, text, match):
    root = _api_lab(lab_root, text)

    with pytest.raises(StratvmError, match=match):
        provision_client("uat", http=FakeHttp(), root=root)


def test_policy_already_containing_the_tag_still_writes_the_secret(lab_root, capsys):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.policy = POLICY.replace(
        '"tag:lab-admin": ["tag:cli-provisioned"]',
        '"tag:lab-admin": ["tag:cli-provisioned"],\n'
        '    "tag:lab-uat": ["tag:cli-provisioned", "autogroup:admin"]',
    )

    assert provision_client("uat", http=http, root=root) == 0

    assert "tag:lab-uat is already in the policy" in capsys.readouterr().out
    assert http.puts == 0
    assert _secret_path(root).is_file()


def test_like_copies_grants_from_another_tag(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()

    assert provision_client("uat", like="lab-admin", http=http, root=root) == 0

    parsed = json.loads(strip_hujson(http.policy))
    assert parsed["grants"][0]["src"] == ["tag:lab-admin", "tag:lab-uat"]
    assert parsed["tagOwners"]["tag:lab-uat"] == ["tag:cli-provisioned"]


def test_custom_out_path_receives_the_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    dest = root / "out" / "guest.env"

    assert provision_client("uat", out=dest, http=http, root=root) == 0

    assert dest.is_file()
    assert not _secret_path(root).exists()
    assert "devices core" in dest.read_text()


def test_relative_out_path_is_resolved_against_the_lab_root(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()

    assert provision_client("uat", out="secrets/custom.env", http=http, root=root) == 0

    dest = root / "secrets" / "custom.env"
    assert dest.is_file()
    assert "tskey-client-kNEW-secret" in dest.read_text()


def test_custom_scopes_are_written_into_the_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.key_payload = {"scopes": ["dns"], "tags": ["tag:lab-uat"]}

    assert provision_client("uat", scopes="dns", http=http, root=root) == 0

    assert "dns write" in _secret_path(root).read_text()


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"tag": "1bad"}, "invalid tag"),
        ({"description": "x" * 51}, "description is longer than 50 characters"),
        ({"scopes": ","}, "--scopes is empty"),
    ],
    ids=["invalid-tag", "long-description", "empty-scopes"],
)
def test_provision_rejects_invalid_input(lab_root, kwargs, match):
    root = _api_lab(lab_root)

    with pytest.raises(StratvmError, match=match):
        provision_client("uat", http=FakeHttp(), root=root, **kwargs)


def test_get_policy_failure_does_not_write_a_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.policy_status = 500

    with pytest.raises(StratvmError, match="GET policy failed"):
        provision_client("uat", http=http, root=root)

    assert not _secret_path(root).exists()


def test_get_policy_with_no_headers_does_not_write_a_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.headers_none = True

    with pytest.raises(StratvmError, match="GET policy returned no ETag"):
        provision_client("uat", http=http, root=root)

    assert not _secret_path(root).exists()


def test_oauth_login_reports_a_non_json_token_error(lab_root):
    root = _api_lab(lab_root, OAUTH_ENV)
    http = FakeHttp()
    http.token_raw = b"upstream unavailable"

    with pytest.raises(StratvmError, match="upstream unavailable"):
        provision_client("uat", http=http, root=root)

    assert not _secret_path(root).exists()


def test_get_policy_without_an_etag_does_not_write_a_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.policy_headers = {}

    with pytest.raises(StratvmError, match="GET policy returned no ETag"):
        provision_client("uat", http=http, root=root)

    assert not _secret_path(root).exists()


def test_validate_failure_does_not_write_a_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.validate_status = 400

    with pytest.raises(StratvmError, match="policy validate failed"):
        provision_client("uat", http=http, root=root)

    assert http.puts == 0
    assert not _secret_path(root).exists()


def test_retry_stops_when_another_writer_already_added_the_tag(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.policy_on_retry = POLICY.replace(
        '"tag:lab-admin": ["tag:cli-provisioned"]',
        '"tag:lab-admin": ["tag:cli-provisioned"],\n'
        '    "tag:lab-uat": ["tag:cli-provisioned", "autogroup:admin"]',
    )

    assert provision_client("uat", http=http, root=root) == 0

    assert http.puts == 0
    assert _secret_path(root).is_file()


def test_put_policy_conflict_retries_are_bounded(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.put_always_conflict = True

    with pytest.raises(StratvmError, match="POST policy failed after a concurrent edit"):
        provision_client("uat", http=http, root=root)

    assert http.puts == 3
    assert not _secret_path(root).exists()


def test_put_policy_failure_other_than_conflict_stops(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.put_status = 500

    with pytest.raises(StratvmError, match="POST policy failed"):
        provision_client("uat", http=http, root=root)

    assert http.puts == 1
    assert not _secret_path(root).exists()


def test_create_client_failure_does_not_write_a_secret(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.create_status = 500

    with pytest.raises(StratvmError, match="create client failed"):
        provision_client("uat", http=http, root=root)

    assert not _secret_path(root).exists()


def test_create_client_without_id_and_key_is_rejected(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.create_payload = {"id": "kNEW"}

    with pytest.raises(StratvmError, match="did not include id and key"):
        provision_client("uat", http=http, root=root)


def test_verify_reports_a_missing_created_client(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.get_client_status = 404

    with pytest.raises(StratvmError, match="GET client failed: HTTP 404 client missing"):
        provision_client("uat", http=http, root=root)


def test_verify_rejects_a_policy_that_lost_the_new_tag(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.drop_tag_after_put = True

    with pytest.raises(StratvmError, match="policy is missing tag:lab-uat"):
        provision_client("uat", http=http, root=root)


def test_verify_rejects_a_client_with_the_wrong_scopes(lab_root):
    root = _api_lab(lab_root)
    http = FakeHttp()
    http.key_payload = {"scopes": ["auth_keys"], "tags": ["tag:lab-uat"]}

    with pytest.raises(StratvmError, match="expected scopes"):
        provision_client("uat", http=http, root=root)
