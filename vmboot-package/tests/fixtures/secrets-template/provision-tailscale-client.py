#!/usr/bin/env python3
"""Add a tailnet tag and write a guest OAuth client secret.

secrets/tailscale.env may hold TS_APIKEY (a tskey-api- access token, used as
the user) or an OAuth client in TS_CLIENTID and TS_AUTHKEY. An OAuth client
must be able to grant --provision-tag plus policy_file, oauth_keys, and every
scope delegated to the new client. The new secret is written to the guest env
file and is not printed.

    python3 vm/secrets-template/provision-tailscale-client.py --vm registry-macbook
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API = "https://api.tailscale.com"
DELEGATED_SCOPES = ("auth_keys", "devices:core")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vm", required=True, help="guest directory under secrets/vms/")
    parser.add_argument(
        "--tag",
        help="tag to add (default: tag:stratum-<role> from vm/inventory.toml)",
    )
    parser.add_argument(
        "--provision-tag",
        default="tag:cli-provisioned",
        help="tag the provisioning token must carry, and an owner of the new tag",
    )
    parser.add_argument(
        "--scopes",
        default=",".join(DELEGATED_SCOPES),
        help="comma-separated write scopes for the new client",
    )
    parser.add_argument(
        "--like",
        help="copy this tag's owners, and add the new tag beside it in grants and acls",
    )
    parser.add_argument("--description", help="OAuth client description (default: stratum-<vm>)")
    parser.add_argument(
        "--provision-env",
        type=Path,
        default=ROOT / "secrets" / "tailscale.env",
    )
    parser.add_argument("--out", type=Path, help="default: secrets/vms/<vm>/tailscale.env")
    parser.add_argument("--force", action="store_true", help="replace an existing TS_AUTHKEY")
    parser.add_argument("--dry-run", action="store_true", help="print the policy diff and stop")
    args = parser.parse_args()

    tag = _tag(args.tag) if args.tag else _inventory_tag(args.vm)
    provision_tag = _tag(args.provision_tag)
    like = _tag(args.like) if args.like else None
    scopes = [part.strip() for part in args.scopes.split(",") if part.strip()]
    if not scopes:
        raise SystemExit("--scopes is empty")
    description = args.description or f"stratum-{args.vm}"
    if len(description) > 50:
        raise SystemExit("description is longer than 50 characters")
    out = args.out or (ROOT / "secrets" / "vms" / args.vm / "tailscale.env")
    if not out.is_absolute():
        out = ROOT / out

    _refuse_existing_secret(out, args.force)
    token, token_tags = _authenticate(args.provision_env, provision_tag, scopes)
    policy, etag = _get_policy(token)
    updated = add_tag(policy, tag, provision_tag, token_tags, like)
    diff = _diff(policy, updated)
    if diff:
        print(diff, end="" if diff.endswith("\n") else "\n")
    else:
        print(f"{tag} is already in the policy")
    if args.dry_run:
        return
    if diff:
        _validate_policy(token, updated)
        _put_policy(token, updated, etag)
    created = _create_client(token, description, scopes, tag)
    _write_secret(out, tag, scopes, created["secret"])
    _verify(token, out, tag, scopes, created["id"])


def add_tag(policy, tag, provision_tag, token_tags, like):
    """Return policy HuJSON with tag owned by the provisioning tag."""
    parsed = json.loads(strip_hujson(policy))
    if not isinstance(parsed, dict):
        raise SystemExit("policy file is not a JSON object")
    owners = _owners(parsed, tag, provision_tag, token_tags, like)
    text = _ensure_owner_entry(policy, tag, owners)
    if like:
        text = _add_beside(text, like, tag)
    return text


def strip_hujson(text):
    return _strip_trailing_commas(_strip_comments(text))


def _owners(parsed, tag, provision_tag, token_tags, like):
    tag_owners = parsed.get("tagOwners") or {}
    if not isinstance(tag_owners, dict):
        raise SystemExit("tagOwners is not an object")
    merged = []
    sources = [tag_owners.get(tag) or []]
    if like:
        if like not in tag_owners:
            raise SystemExit(f"--like {like} is not in tagOwners")
        sources.append(tag_owners[like])
    elif provision_tag in tag_owners:
        sources.append(tag_owners[provision_tag])
    sources.append(token_tags)
    for source in sources:
        for owner in source:
            if owner not in merged:
                merged.append(owner)
    if provision_tag not in merged:
        raise SystemExit(f"token is not tagged {provision_tag}; it has {token_tags}")
    return merged


def _ensure_owner_entry(text, tag, owners):
    parsed = json.loads(strip_hujson(text))
    tag_owners = parsed.get("tagOwners")
    if not isinstance(tag_owners, dict):
        value = f"{{\n    {json.dumps(tag)}: {json.dumps(owners)}\n  }}"
        return _insert_property(text, _root_brace(text), "tagOwners", value)
    brace = _object_brace(text, "tagOwners")
    existing = tag_owners.get(tag)
    rendered = json.dumps(owners)
    if existing is None:
        return _insert_property(text, brace, tag, rendered)
    if list(existing) == owners:
        return text
    return _replace_property_value(text, brace, tag, rendered)


def _add_beside(text, like, tag):
    parsed = json.loads(strip_hujson(text))
    for section in ("grants", "acls"):
        rules = parsed.get(section)
        if not isinstance(rules, list):
            continue
        if [_beside_rule(rule, like, tag) for rule in rules] == rules:
            continue
        start, end = _array_span(text, section)
        text = text[:start] + _insert_beside_text(text[start:end], like, tag) + text[end:]
    return text


def _insert_beside_text(region, like, tag):
    inserts = []
    index = 0
    length = len(region)
    while index < length:
        index = _skip_noise(region, index)
        if index >= length:
            break
        if region[index] != '"':
            index += 1
            continue
        content, end = _parse_string(region, index)
        after = _skip_noise(region, end)
        if after < length and region[after] == ":":
            index = end
            continue
        if _previous_structural(region, index) not in "[,":
            index = end
            continue
        extra = _beside_name(content, like, tag)
        if extra and _next_string(region, after) != extra:
            inserts.append((end, f", {json.dumps(extra)}"))
        index = end
    if not inserts:
        return region
    chunks = []
    prev = 0
    for pos, chunk in inserts:
        chunks.append(region[prev:pos])
        chunks.append(chunk)
        prev = pos
    chunks.append(region[prev:])
    return "".join(chunks)


def _beside_name(content, like, tag):
    if content == like:
        return tag
    if content.startswith(like + ":"):
        return tag + content[len(like) :]
    return None


def _previous_structural(text, index):
    index -= 1
    while index >= 0:
        char = text[index]
        if char in " \t\r\n":
            index -= 1
            continue
        if char == "/" and index > 0 and text[index - 1] == "/":
            index -= 2
            while index >= 0 and text[index] != "\n":
                index -= 1
            continue
        if char == "/" and index > 0 and text[index - 1] == "*":
            index -= 2
            while index > 0 and not (text[index] == "*" and text[index - 1] == "/"):
                index -= 1
            index -= 2
            continue
        return char
    return ""


def _next_string(text, index):
    if index < len(text) and text[index] == ",":
        index = _skip_noise(text, index + 1)
    if index < len(text) and text[index] == '"':
        content, _end = _parse_string(text, index)
        return content
    return None


def _beside_rule(rule, like, tag):
    if not isinstance(rule, dict):
        return rule
    updated = dict(rule)
    for key in ("src", "dst", "users", "ports"):
        if key in updated:
            updated[key] = _beside_value(updated[key], like, tag)
    return updated


def _beside_value(value, like, tag):
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return value
    out = list(value)
    for item in value:
        if not isinstance(item, str):
            continue
        extra = None
        if item == like:
            extra = tag
        elif item.startswith(like + ":"):
            extra = tag + item[len(like) :]
        if extra and extra not in out:
            out.append(extra)
    return out


def _insert_property(text, brace, key, json_value):
    close, pairs = _parse_object(text, brace)
    line = f"{json.dumps(key)}: {json_value}"
    indent = _property_indent(text, pairs, brace)
    close_indent = _line_indent(text, close)
    if not pairs:
        return text[: brace + 1] + f"\n{indent}{line}\n{close_indent}" + text[close:]
    last_end = pairs[-1][2]
    return text[:last_end] + f",\n{indent}{line}\n{close_indent}" + text[close:]


def _replace_property_value(text, brace, key, json_value):
    _close, pairs = _parse_object(text, brace)
    for name, start, end in pairs:
        if name == key:
            return text[:start] + json_value + text[end:]
    raise SystemExit(f"did not find {key} while updating tagOwners")


def _array_span(text, key):
    root = _root_brace(text)
    _close, pairs = _parse_object(text, root)
    for name, start, end in pairs:
        if name == key:
            return start, end
    raise SystemExit(f"policy has no {key} array")


def _root_brace(text):
    index = _skip_noise(text, 0)
    if index >= len(text) or text[index] != "{":
        raise SystemExit("policy file does not start with an object")
    return index


def _object_brace(text, key):
    root = _root_brace(text)
    _close, pairs = _parse_object(text, root)
    for name, start, _end in pairs:
        if name == key:
            if text[_skip_noise(text, start)] != "{":
                raise SystemExit(f"{key} is not an object")
            return _skip_noise(text, start)
    raise SystemExit(f"policy has no {key} object")


def _property_indent(text, pairs, brace):
    if pairs:
        line_start = text.rfind("\n", 0, pairs[-1][1])
        if line_start != -1:
            raw = text[line_start + 1 : pairs[-1][1]]
            return raw[: len(raw) - len(raw.lstrip(" \t"))]
    line_start = text.rfind("\n", 0, brace)
    base = ""
    if line_start != -1:
        raw = text[line_start + 1 : brace]
        base = raw[: len(raw) - len(raw.lstrip(" \t"))]
    return base + "  "


def _line_indent(text, index):
    line_start = text.rfind("\n", 0, index)
    if line_start == -1:
        return ""
    raw = text[line_start + 1 : index]
    return raw[: len(raw) - len(raw.lstrip(" \t"))]


def _parse_object(text, brace):
    if text[brace] != "{":
        raise SystemExit("expected an object")
    pairs = []
    index = _skip_noise(text, brace + 1)
    if index < len(text) and text[index] == "}":
        return index, pairs
    while index < len(text):
        if text[index] != '"':
            raise SystemExit("expected an object key in the policy file")
        name, index = _parse_string(text, index)
        index = _skip_noise(text, index)
        if index >= len(text) or text[index] != ":":
            raise SystemExit("expected ':' after a policy key")
        index = _skip_noise(text, index + 1)
        start = index
        index = _skip_value(text, index)
        pairs.append((name, start, index))
        index = _skip_noise(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_noise(text, index + 1)
            if index < len(text) and text[index] == "}":
                return index, pairs
            continue
        if index < len(text) and text[index] == "}":
            return index, pairs
        raise SystemExit("expected ',' or '}' in the policy file")
    raise SystemExit("policy object is missing a closing brace")


def _skip_value(text, index):
    index = _skip_noise(text, index)
    if index >= len(text):
        raise SystemExit("policy value is missing")
    char = text[index]
    if char == '"':
        _value, end = _parse_string(text, index)
        return end
    if char == "{":
        close, _pairs = _parse_object(text, index)
        return close + 1
    if char == "[":
        return _skip_array(text, index)
    while index < len(text) and text[index] not in ",}]":
        index = _skip_noise(text, index)
        if index < len(text) and text[index] in ",}]":
            break
        index += 1
    return index


def _skip_array(text, brace):
    index = _skip_noise(text, brace + 1)
    if index < len(text) and text[index] == "]":
        return index + 1
    while index < len(text):
        index = _skip_value(text, index)
        index = _skip_noise(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_noise(text, index + 1)
            if index < len(text) and text[index] == "]":
                return index + 1
            continue
        if index < len(text) and text[index] == "]":
            return index + 1
        raise SystemExit("expected ',' or ']' in the policy file")
    raise SystemExit("policy array is missing a closing bracket")


def _parse_string(text, index):
    if text[index] != '"':
        raise SystemExit("expected a string")
    index += 1
    chars = []
    while index < len(text):
        char = text[index]
        if char == "\\":
            chars.append(text[index : index + 2])
            index += 2
            continue
        if char == '"':
            return "".join(chars), index + 1
        chars.append(char)
        index += 1
    raise SystemExit("policy string is missing a closing quote")


def _skip_noise(text, index):
    length = len(text)
    while index < length:
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index = min(index + 2, length)
            continue
        break
    return index


def _strip_comments(text):
    out = []
    index = 0
    length = len(text)
    in_string = False
    escape = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "/":
            index += 2
            while index < length and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            index += 2
            while index + 1 < length and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            index = min(index + 2, length)
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _strip_trailing_commas(text):
    out = []
    index = 0
    length = len(text)
    in_string = False
    escape = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ",":
            look = index + 1
            while look < length and text[look] in " \t\r\n":
                look += 1
            if look < length and text[look] in "}]":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def _inventory_tag(vm):
    """Match vmboot.inventory.Vm.tag: stratum-<role>, not the guest directory name."""
    inventory = ROOT / "vm" / "inventory.toml"
    if not inventory.is_file():
        raise SystemExit(f"missing {inventory}")
    current = None
    role = ""
    for line in inventory.read_text().splitlines():
        if line.strip() == "[[vms]]":
            if current == vm:
                break
            current = None
            role = ""
            continue
        name = _toml_string(line, "name")
        if name is not None:
            current = name
            continue
        if current != vm:
            continue
        found = _toml_string(line, "role")
        if found is not None:
            role = found
    if current != vm:
        raise SystemExit(f"{vm} is not a guest in {inventory}")
    if not role:
        raise SystemExit(f"{vm} has no role in {inventory}")
    return _tag(f"stratum-{role}")


def _toml_string(line, key):
    body = line.split("#", 1)[0].strip()
    if "=" not in body:
        return None
    left, right = body.split("=", 1)
    if left.strip() != key:
        return None
    value = right.strip()
    if len(value) < 2 or value[0] != '"' or value[-1] != '"':
        raise SystemExit(f"expected a quoted {key} in {line.strip()}")
    return value[1:-1]


def _tag(value):
    tag = value if value.startswith("tag:") else f"tag:{value}"
    rest = tag[4:]
    if not rest[:1].isalpha() or not all(char.isalnum() or char == "-" for char in rest):
        raise SystemExit(f"invalid tag {tag}")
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


def _authenticate(path, provision_tag, scopes):
    values = _env_values(path)
    api_key = values.get("TS_APIKEY", "")
    if api_key:
        if not api_key.startswith("tskey-api-"):
            raise SystemExit(f"{path} TS_APIKEY must start with tskey-api-")
        return api_key, [provision_tag]
    client_id = values.get("TS_CLIENTID", "")
    client_secret = values.get("TS_AUTHKEY", "")
    if not client_id or not client_secret:
        raise SystemExit(f"{path} needs TS_APIKEY, or TS_CLIENTID and TS_AUTHKEY")
    token, granted = _access_token(
        client_id,
        client_secret,
        ["policy_file", "oauth_keys", *scopes],
        provision_tag,
    )
    return token, granted["tags"]


def _env_values(path):
    if not path.is_file():
        raise SystemExit(f"missing provisioning credentials {path}")
    values = {}
    for line in path.read_text().splitlines():
        body = line.split("#", 1)[0].strip()
        if "=" not in body:
            continue
        key, value = body.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _refuse_existing_secret(path, force):
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        body = line.split("#", 1)[0].strip()
        if body.startswith("TS_AUTHKEY=") and body.split("=", 1)[1].strip():
            if not force:
                raise SystemExit(f"{path} already has TS_AUTHKEY; pass --force to replace it")
            return


def _access_token(client_id, client_secret, scopes, provision_tag):
    fields = {
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "client_credentials",
        "scope": " ".join(scopes),
        "tags": provision_tag,
    }
    status, payload = _form("POST", "/api/v2/oauth/token", fields)
    if status == 200 and payload.get("access_token"):
        granted_tags = (payload.get("tags") or "").split()
        return payload["access_token"], {"scope": payload.get("scope", ""), "tags": granted_tags}
    plain_status, plain = _form(
        "POST",
        "/api/v2/oauth/token",
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        },
    )
    held = ""
    if plain_status == 200:
        held_scope = plain.get("scope") or "(none)"
        held_tags = plain.get("tags") or "(no tag)"
        held = f" This client grants {held_scope} as {held_tags}."
    message = payload.get("message") if isinstance(payload, dict) else payload
    raise SystemExit(
        "provisioning client cannot grant "
        f"{' '.join(scopes)} for {provision_tag}: {message}.{held} "
        "Put that tag and those scopes on the client in secrets/tailscale.env."
    )


def _get_policy(token):
    status, headers, raw = _request(
        "GET",
        "/api/v2/tailnet/-/acl",
        token,
        accept="application/hujson",
    )
    if status != 200:
        raise SystemExit(f"GET policy failed: HTTP {status} {_message(raw)}")
    etag = headers.get("ETag") or headers.get("Etag")
    if not etag:
        raise SystemExit("GET policy returned no ETag")
    return raw.decode(), etag


def _validate_policy(token, policy):
    status, _headers, raw = _request(
        "POST",
        "/api/v2/tailnet/-/acl/validate",
        token,
        body=policy.encode(),
        content_type="application/hujson",
    )
    if status != 200:
        raise SystemExit(f"policy validate failed: HTTP {status} {_message(raw)}")


def _put_policy(token, policy, etag):
    status, _headers, raw = _request(
        "POST",
        "/api/v2/tailnet/-/acl",
        token,
        body=policy.encode(),
        content_type="application/hujson",
        extra_headers={"If-Match": etag},
    )
    if status == 412:
        _current, new_etag = _get_policy(token)
        status, _headers, raw = _request(
            "POST",
            "/api/v2/tailnet/-/acl",
            token,
            body=policy.encode(),
            content_type="application/hujson",
            extra_headers={"If-Match": new_etag},
        )
    if status not in (200, 201):
        raise SystemExit(f"POST policy failed: HTTP {status} {_message(raw)}")


def _create_client(token, description, scopes, tag):
    body = json.dumps(
        {
            "keyType": "client",
            "description": description,
            "scopes": scopes,
            "tags": [tag],
        }
    ).encode()
    status, _headers, raw = _request(
        "POST",
        "/api/v2/tailnet/-/keys",
        token,
        body=body,
        content_type="application/json",
    )
    if status not in (200, 201):
        raise SystemExit(f"create client failed: HTTP {status} {_message(raw)}")
    payload = json.loads(raw.decode())
    secret = payload.get("key")
    client_id = payload.get("id")
    if not isinstance(secret, str) or not isinstance(client_id, str):
        raise SystemExit("create client response did not include id and key")
    return {"id": client_id, "secret": secret}


def _write_secret(path, tag, scopes, secret):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = (
        "# OAuth client secret for this guest only (tskey-client-...).\n"
        f"# That client has {_scope_phrase(scopes)} for {tag}, and no other tag.\n"
        "# Paste the secret only. vmboot adds ?ephemeral=false.\n"
        f"TS_AUTHKEY={secret}\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def _verify(token, path, tag, scopes, client_id):
    mode = path.stat().st_mode & 0o777
    if mode != 0o600:
        raise SystemExit(f"{path} mode is {oct(mode)}, expected 0600")
    saved = ""
    for line in path.read_text().splitlines():
        body = line.split("#", 1)[0].strip()
        if body.startswith("TS_AUTHKEY="):
            saved = body.split("=", 1)[1].strip()
    if not saved.startswith("tskey-client-"):
        raise SystemExit(f"{path} TS_AUTHKEY does not start with tskey-client-")
    status, _headers, raw = _request("GET", f"/api/v2/tailnet/-/keys/{client_id}", token)
    if status != 200:
        raise SystemExit(f"GET client failed: HTTP {status} {_message(raw)}")
    payload = json.loads(raw.decode())
    got_scopes = payload.get("scopes") or []
    got_tags = payload.get("tags") or []
    if set(got_scopes) != set(scopes) or got_tags != [tag]:
        raise SystemExit(
            f"client {client_id} has scopes {got_scopes} tags {got_tags}, "
            f"expected scopes {scopes} tags [{tag}]"
        )
    policy, _etag = _get_policy(token)
    owners = json.loads(strip_hujson(policy)).get("tagOwners", {}).get(tag)
    if not owners:
        raise SystemExit(f"policy is missing {tag}")
    print(
        f"wrote {path} mode 600, client {client_id}, "
        f"scopes {got_scopes}, tags {got_tags}, {tag} owners {owners}"
    )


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


def _form(method, path, fields):
    request = urllib.request.Request(
        API + path,
        data=urllib.parse.urlencode(fields).encode(),
        method=method,
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw.decode())
        except json.JSONDecodeError:
            payload = raw.decode()[:300]
        return error.code, payload


def _request(
    method,
    path,
    token,
    body=None,
    content_type=None,
    accept="application/json",
    extra_headers=None,
):
    headers = {"Authorization": _authorization(token), "Accept": accept}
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


def _message(raw):
    text = raw.decode()[:300]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(payload, dict) and "message" in payload:
        return payload["message"]
    return text


if __name__ == "__main__":
    try:
        main()
    except urllib.error.URLError as error:
        raise SystemExit(f"Tailscale API request failed: {error.reason}") from error
