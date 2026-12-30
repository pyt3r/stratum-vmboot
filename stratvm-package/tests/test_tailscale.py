import json
from pathlib import Path

from stratvm.host.tailnet_client import provision_client
from stratvm.hujson import add_tag, strip_hujson
from stratvm.inventory import load_inventory

ROOT = Path(__file__).resolve().parent / "fixtures"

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


def test_add_tag_keeps_comments_after_the_last_owner():
    updated = add_tag(POLICY, "tag:lab-dev", "tag:cli-provisioned", ["tag:cli-provisioned"], None)
    assert '"tag:lab-dev"' in updated
    assert "// keep this owner comment" in updated
    owners = updated.split('"tagOwners"', 1)[1]
    assert owners.index('"tag:lab-dev"') < owners.index("// keep this owner comment")


def test_add_tag_keeps_a_trailing_comma_on_the_last_owner():
    policy = """{
  "tagOwners": {
    "tag:cli-provisioned": ["autogroup:admin"],
    "tag:lab-admin": ["tag:cli-provisioned"],
  },
  "grants": []
}
"""
    updated = add_tag(policy, "tag:lab-dev", "tag:cli-provisioned", ["tag:cli-provisioned"], None)
    parsed = json.loads(strip_hujson(updated))
    assert parsed["tagOwners"]["tag:lab-dev"]
    owners = updated.split('"tagOwners"', 1)[1]
    admin = owners.index('"tag:lab-admin"')
    comma = owners.index(",", admin)
    added = owners.index('"tag:lab-dev"')
    assert comma < added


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
        if path == "/api/v2/oauth/token":
            payload = {
                "access_token": "tok",
                "scope": "policy_file oauth_keys auth_keys devices:core",
                "tags": "tag:cli-provisioned",
            }
            return 200, {}, json.dumps(payload).encode()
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


def _lab(tmp_path):
    vm = tmp_path / "vm"
    vm.mkdir()
    (vm / "inventory.toml").write_text((ROOT / "inventory.toml").read_text())
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "tailscale.env").write_text("TS_APIKEY=tskey-api-secret\n")
    return tmp_path


def test_tailscale_dry_run_prints_the_policy_diff(tmp_path, capsys):
    root = _lab(tmp_path)
    http = FakeHttp()
    assert provision_client("uat", dry_run=True, http=http, root=root) == 0
    out = capsys.readouterr().out
    assert "tag:lab-uat" in out
    assert http.puts == 0
    assert not (root / "secrets" / "vms" / "uat" / "tailscale.env").exists()


def test_tailscale_refetches_after_a_conflict(tmp_path):
    root = _lab(tmp_path)
    http = FakeHttp()
    http.conflict_once = True
    assert provision_client("uat", http=http, root=root) == 0
    assert http.puts == 2
    assert "tag:other" in http.policy
    assert "tag:lab-uat" in http.policy
    secret = root / "secrets" / "vms" / "uat" / "tailscale.env"
    assert secret.is_file()
    assert "tskey-client-kNEW-secret" in secret.read_text()
    inventory = load_inventory(root / "vm" / "inventory.toml")
    assert inventory.vm("uat").tag == "lab-uat"
