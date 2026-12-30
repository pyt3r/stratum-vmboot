import json

from helpers import write_file
from stratvm.host.tailnet_client import provision_client

POLICY = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"]
    // keep this owner comment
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


class FakeHttp:
    def __init__(self):
        self.policy = POLICY
        self.etag = '"v1"'
        self.puts = 0
        self.conflict_once = False
        self.client_id = "kNEW"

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
        if path == "/api/v2/tailnet/-/acl" and method == "GET":
            return 200, {"ETag": self.etag}, self.policy.encode()
        if path == "/api/v2/tailnet/-/acl/validate":
            return 200, {}, b"{}"
        if path == "/api/v2/tailnet/-/acl" and method == "POST":
            self.puts += 1
            if self.conflict_once and self.puts == 1:
                self.policy = POLICY.replace(
                    '"tag:lab-admin": ["tag:cli-provisioned"]',
                    '"tag:lab-admin": ["tag:cli-provisioned"],\n'
                    '    "tag:other": ["autogroup:admin"]',
                )
                self.etag = '"v2"'
                return 412, {}, b'{"message":"conflict"}'
            self.policy = body.decode()
            self.etag = '"v3"'
            return 200, {}, b"{}"
        if path == "/api/v2/tailnet/-/keys" and method == "POST":
            payload = {"id": self.client_id, "key": "tskey-client-kNEW-secret"}
            return 200, {}, json.dumps(payload).encode()
        if path == f"/api/v2/tailnet/-/keys/{self.client_id}":
            payload = {"scopes": ["auth_keys", "devices:core"], "tags": ["tag:lab-uat"]}
            return 200, {}, json.dumps(payload).encode()
        return 404, {}, b'{"message":"missing"}'


def _provision_lab(lab_root):
    write_file(lab_root / "secrets" / "tailscale.env", "TS_APIKEY=tskey-api-secret\n")
    return lab_root


def test_tailscale_dry_run_prints_the_policy_diff(lab_root, capsys):
    root = _provision_lab(lab_root)
    http = FakeHttp()

    assert provision_client("uat", dry_run=True, http=http, root=root) == 0

    out = capsys.readouterr().out
    assert "tag:lab-uat" in out
    assert http.puts == 0
    assert not (root / "secrets" / "vms" / "uat" / "tailscale.env").exists()


def test_tailscale_refetches_after_a_conflict(lab_root):
    root = _provision_lab(lab_root)
    http = FakeHttp()
    http.conflict_once = True

    assert provision_client("uat", http=http, root=root) == 0

    assert http.puts == 2
    assert "tag:other" in http.policy
    assert "tag:lab-uat" in http.policy
    secret = root / "secrets" / "vms" / "uat" / "tailscale.env"
    assert secret.is_file()
    assert "tskey-client-kNEW-secret" in secret.read_text()
    assert secret.stat().st_mode & 0o777 == 0o600
