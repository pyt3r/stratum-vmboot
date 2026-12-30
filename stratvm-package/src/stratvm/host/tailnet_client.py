"""Add a tailnet tag and write a guest OAuth client secret."""

import base64
import difflib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from stratvm.envfile import load
from stratvm.errors import StratvmError
from stratvm.hujson import add_tag, strip_hujson
from stratvm.inventory import find_root, load_inventory

API = "https://api.tailscale.com"
DELEGATED_SCOPES = ("auth_keys", "devices:core")
POLICY_RETRIES = 3


def provision_client(
    vm_name,
    *,
    tag="",
    provision_tag="",
    scopes="",
    like="",
    description="",
    provision_env=None,
    out=None,
    force=False,
    dry_run=False,
    http=None,
    root=None,
):
    root = Path(root or find_root())
    inventory = load_inventory(root / "vm" / "inventory.toml")
    vm = inventory.vm(vm_name)
    tag = _tag(tag) if tag else _tag(vm.tag)
    provision_tag = _tag(provision_tag or inventory.lab.provision_tag)
    like = _tag(like) if like else None
    raw_scopes = scopes or ",".join(DELEGATED_SCOPES)
    scope_list = [part.strip() for part in raw_scopes.split(",") if part.strip()]
    if not scope_list:
        raise StratvmError("--scopes is empty")
    description = description or vm.hostname
    if len(description) > 50:
        raise StratvmError("description is longer than 50 characters")
    dest = Path(out) if out else vm.secret_dir(root) / "tailscale.env"
    if not dest.is_absolute():
        dest = root / dest
    env_path = Path(provision_env) if provision_env else root / "secrets" / "tailscale.env"
    client = TailnetClient(http=http)
    if not dry_run:
        _refuse_existing_secret(dest, force)
    token, token_tags = client.authenticate(env_path, provision_tag, scope_list)
    policy, etag = client.get_policy(token)
    updated = add_tag(policy, tag, provision_tag, token_tags, like)
    diff = _diff(policy, updated)
    if diff:
        print(diff, end="" if diff.endswith("\n") else "\n")
    else:
        print(f"{tag} is already in the policy")
    if dry_run:
        return 0
    if diff:
        client.put_policy_retry(token, tag, provision_tag, token_tags, like)
    created = client.create_client(token, description, scope_list, tag)
    _write_secret(dest, tag, scope_list, created["secret"])
    client.verify(token, dest, tag, scope_list, created["id"])
    return 0


class TailnetClient:
    def __init__(self, http=None):
        self.http = http or _http

    def authenticate(self, path, provision_tag, scopes):
        values = load(path) if Path(path).is_file() else {}
        if not Path(path).is_file():
            raise StratvmError(f"missing provisioning credentials {path}")
        api_key = values.get("TS_APIKEY", "")
        if api_key:
            if not api_key.startswith("tskey-api-"):
                raise StratvmError(f"{path} TS_APIKEY must start with tskey-api-")
            return api_key, [provision_tag]
        client_id = values.get("TS_CLIENTID", "")
        client_secret = values.get("TS_AUTHKEY", "")
        if not client_id or not client_secret:
            raise StratvmError(f"{path} needs TS_APIKEY, or TS_CLIENTID and TS_AUTHKEY")
        token, granted = self._access_token(
            client_id,
            client_secret,
            ["policy_file", "oauth_keys", *scopes],
            provision_tag,
        )
        return token, granted["tags"]

    def get_policy(self, token):
        status, headers, raw = self.http(
            "GET",
            "/api/v2/tailnet/-/acl",
            token,
            accept="application/hujson",
        )
        if status != 200:
            raise StratvmError(f"GET policy failed: HTTP {status} {_message(raw)}")
        etag = _header(headers, "etag")
        if not etag:
            raise StratvmError("GET policy returned no ETag")
        text = raw.decode() if isinstance(raw, bytes) else str(raw)
        return text, etag

    def validate_policy(self, token, policy):
        status, _headers, raw = self.http(
            "POST",
            "/api/v2/tailnet/-/acl/validate",
            token,
            body=policy.encode(),
            content_type="application/hujson",
        )
        if status != 200:
            raise StratvmError(f"policy validate failed: HTTP {status} {_message(raw)}")

    def put_policy(self, token, policy, etag):
        return self.http(
            "POST",
            "/api/v2/tailnet/-/acl",
            token,
            body=policy.encode(),
            content_type="application/hujson",
            extra_headers={"If-Match": etag},
        )

    def put_policy_retry(self, token, tag, provision_tag, token_tags, like):
        last = ""
        for _ in range(POLICY_RETRIES):
            policy, etag = self.get_policy(token)
            updated = add_tag(policy, tag, provision_tag, token_tags, like)
            if updated == policy:
                return updated
            self.validate_policy(token, updated)
            status, _headers, raw = self.put_policy(token, updated, etag)
            if status in (200, 201):
                return updated
            last = f"HTTP {status} {_message(raw)}"
            if status != 412:
                raise StratvmError(f"POST policy failed: {last}")
        raise StratvmError(f"POST policy failed after a concurrent edit: {last}")

    def create_client(self, token, description, scopes, tag):
        body = json.dumps(
            {
                "keyType": "client",
                "description": description,
                "scopes": scopes,
                "tags": [tag],
            }
        ).encode()
        status, _headers, raw = self.http(
            "POST",
            "/api/v2/tailnet/-/keys",
            token,
            body=body,
            content_type="application/json",
        )
        if status not in (200, 201):
            raise StratvmError(f"create client failed: HTTP {status} {_message(raw)}")
        payload = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        secret = payload.get("key")
        client_id = payload.get("id")
        if not isinstance(secret, str) or not isinstance(client_id, str):
            raise StratvmError("create client response did not include id and key")
        return {"id": client_id, "secret": secret}

    def verify(self, token, path, tag, scopes, client_id):
        mode = path.stat().st_mode & 0o777
        if mode != 0o600:
            raise StratvmError(f"{path} mode is {oct(mode)}, expected 0600")
        saved = load(path).get("TS_AUTHKEY", "")
        if not saved.startswith("tskey-client-"):
            raise StratvmError(f"{path} TS_AUTHKEY does not start with tskey-client-")
        status, _headers, raw = self.http("GET", f"/api/v2/tailnet/-/keys/{client_id}", token)
        if status != 200:
            raise StratvmError(f"GET client failed: HTTP {status} {_message(raw)}")
        payload = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        got_scopes = payload.get("scopes") or []
        got_tags = payload.get("tags") or []
        if set(got_scopes) != set(scopes) or got_tags != [tag]:
            raise StratvmError(
                f"client {client_id} has scopes {got_scopes} tags {got_tags}, "
                f"expected scopes {scopes} tags [{tag}]"
            )
        policy, _etag = self.get_policy(token)
        owners = json.loads(strip_hujson(policy)).get("tagOwners", {}).get(tag)
        if not owners:
            raise StratvmError(f"policy is missing {tag}")
        print(
            f"wrote {path} mode 600, client {client_id}, "
            f"scopes {got_scopes}, tags {got_tags}, {tag} owners {owners}"
        )

    def _access_token(self, client_id, client_secret, scopes, provision_tag):
        fields = {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
            "scope": " ".join(scopes),
            "tags": provision_tag,
        }
        status, payload = _form(self.http, "POST", "/api/v2/oauth/token", fields)
        if status == 200 and isinstance(payload, dict) and payload.get("access_token"):
            granted_tags = (payload.get("tags") or "").split()
            granted = {"scope": payload.get("scope", ""), "tags": granted_tags}
            return payload["access_token"], granted
        plain_status, plain = _form(
            self.http,
            "POST",
            "/api/v2/oauth/token",
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "client_credentials",
            },
        )
        held = ""
        if plain_status == 200 and isinstance(plain, dict):
            held_scope = plain.get("scope") or "(none)"
            held_tags = plain.get("tags") or "(no tag)"
            held = f" This client grants {held_scope} as {held_tags}."
        message = payload.get("message") if isinstance(payload, dict) else payload
        raise StratvmError(
            "provisioning client cannot grant "
            f"{' '.join(scopes)} for {provision_tag}: {message}.{held} "
            "Put that tag and those scopes on the client in secrets/tailscale.env."
        )


def _refuse_existing_secret(path, force):
    if not path.is_file():
        return
    if load(path).get("TS_AUTHKEY") and not force:
        raise StratvmError(f"{path} already has TS_AUTHKEY; pass --force to replace it")


def _write_secret(path, tag, scopes, secret):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = (
        "# OAuth client secret for this guest only (tskey-client-...).\n"
        f"# That client has {_scope_phrase(scopes)} for {tag}, and no other tag.\n"
        "# Paste the secret only. stratvm adds ?ephemeral=false.\n"
        f"TS_AUTHKEY={secret}\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def _scope_phrase(scopes):
    names = []
    for scope in scopes:
        if scope == "auth_keys":
            names.append("auth keys")
        elif scope == "devices:core":
            names.append("devices core")
        else:
            names.append(scope)
    if len(names) == 1:
        return f"{names[0]} write"
    return " and ".join(names) + " write"


def _tag(value):
    tag = value if str(value).startswith("tag:") else f"tag:{value}"
    rest = tag[4:]
    if not rest[:1].isalpha() or not all(char.isalnum() or char == "-" for char in rest):
        raise StratvmError(f"invalid tag {tag}")
    return tag


def _diff(before, after):
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile="policy",
            tofile="policy",
        )
    )


def _header(headers, name):
    if headers is None:
        return ""
    wanted = name.lower()
    items = headers.items() if hasattr(headers, "items") else []
    for key, value in items:
        if str(key).lower() == wanted:
            return value or ""
    return ""


def _message(raw):
    text = raw.decode()[:300] if isinstance(raw, bytes) else str(raw)[:300]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(payload, dict) and "message" in payload:
        return payload["message"]
    return text


def _form(http, method, path, fields):
    status, _headers, raw = http(
        method,
        path,
        "",
        body=urllib.parse.urlencode(fields).encode(),
        content_type="application/x-www-form-urlencoded",
        auth=False,
    )
    try:
        payload = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    except json.JSONDecodeError:
        payload = raw.decode()[:300] if isinstance(raw, bytes) else str(raw)[:300]
    return status, payload


def _http(
    method,
    path,
    token,
    body=None,
    content_type=None,
    accept="application/json",
    extra_headers=None,
    auth=True,
):
    headers = {"Accept": accept}
    if auth and token:
        headers["Authorization"] = _authorization(token)
    if content_type:
        headers["Content-Type"] = content_type
    if extra_headers:
        headers.update(extra_headers)
    request = urllib.request.Request(API + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def _authorization(token):
    if token.startswith("tskey-api-"):
        encoded = base64.b64encode(f"{token}:".encode()).decode()
        return f"Basic {encoded}"
    return f"Bearer {token}"
