"""Remove stale Tailscale nodes so a guest can keep its hostname.

Tailscale appends -1, -2, or -N when that hostname is already on the tailnet.
Delete removes every matching node, including one that is still connected.
Create runs that delete first. After the guest joins, create and update remove
only offline matches and rename a connected -N node back.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from vmboot.envfile import load

API = "https://api.tailscale.com"


def client_id_from(secret):
    prefix = "tskey-client-"
    if not secret.startswith(prefix):
        return ""
    client_id, separator, _rest = secret[len(prefix) :].partition("-")
    if not separator or not client_id:
        return ""
    return client_id


def same_machine(device, hostname, tailnet):
    reported = str(device.get("hostname") or "")
    if reported == hostname or _numbered(reported, hostname):
        return True
    dns = str(device.get("name") or "")
    suffix = f".{tailnet}.ts.net"
    if not dns.endswith(suffix):
        return False
    short = dns[: -len(suffix)]
    return short == hostname or _numbered(short, hostname)


def _numbered(value, hostname):
    prefix = f"{hostname}-"
    if not value.startswith(prefix):
        return False
    return value[len(prefix) :].isdigit()


def _clean(value):
    return value.strip().strip('"').strip("'").split("?", 1)[0].strip()


def _label(device, hostname):
    short = str(device.get("name") or "").split(".", 1)[0]
    return short or str(device.get("hostname") or "") or hostname


def _snippet(raw):
    text = raw.decode(errors="replace")[:300] if isinstance(raw, bytes) else str(raw)[:300]
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text.strip()
    if isinstance(payload, dict):
        message = payload.get("message") or payload.get("error") or ""
        return str(message)[:300]
    return text.strip()


class Tailnet:
    def __init__(self, opener=None, timeout=30):
        self.timeout = timeout
        self.opener = opener or self._open

    def _open(self, request):
        return urllib.request.urlopen(request, timeout=self.timeout)

    def cleanup(self, root, vm, tailnet, *, drop_connected=False):
        try:
            self._cleanup(root, vm, tailnet, drop_connected)
        except Exception as exc:
            print(f"Tailscale cleanup for {vm.hostname} did not finish. {exc}")

    def _cleanup(self, root, vm, tailnet, drop_connected):
        secret, client_id = self._client(root, vm)
        if not secret:
            return
        token = self._token(client_id, secret, vm.tag)
        devices = self._devices(token)
        matched = [device for device in devices if same_machine(device, vm.hostname, tailnet)]
        if drop_connected:
            if not matched:
                print(f"No Tailscale node named {vm.hostname}.")
                return
            for device in matched:
                self._delete(token, device, vm.hostname)
            return
        for device in matched:
            if not device.get("connectedToControl"):
                self._delete(token, device, vm.hostname)
        connected = [device for device in matched if device.get("connectedToControl")]
        if len(connected) != 1:
            return
        device = connected[0]
        if device.get("name") == f"{vm.hostname}.{tailnet}.ts.net":
            return
        self._rename(token, device, vm.hostname)

    def _client(self, root, vm):
        values = load(Path(root) / "secrets" / "vms" / vm.name / "tailscale.env")
        secret = _clean(values.get("TS_AUTHKEY", ""))
        client_id = _clean(values.get("TS_CLIENTID", "")) or client_id_from(secret)
        if secret.startswith("tskey-client-") and client_id:
            return secret, client_id
        print(f"No Tailscale OAuth client for {vm.name}, so its tailnet node was not removed.")
        return "", ""

    def _token(self, client_id, secret, tag):
        payload = self._json(
            "POST",
            "/api/v2/oauth/token",
            form={
                "client_id": client_id,
                "client_secret": secret,
                "grant_type": "client_credentials",
                "scope": "devices:core",
                "tags": f"tag:{tag}",
            },
        )
        token = payload.get("access_token") if isinstance(payload, dict) else ""
        if not token:
            raise RuntimeError("Tailscale did not return an access token.")
        return token

    def _devices(self, token):
        payload = self._json("GET", "/api/v2/tailnet/-/devices", token=token)
        devices = payload.get("devices") if isinstance(payload, dict) else None
        if not isinstance(devices, list):
            raise RuntimeError("Tailscale did not return a device list.")
        return devices

    def _delete(self, token, device, hostname):
        print(f"Deleting Tailscale node {_label(device, hostname)}.")
        self._json("DELETE", f"/api/v2/device/{_device_id(device)}", token=token)

    def _rename(self, token, device, hostname):
        print(f"Renaming Tailscale node {_label(device, hostname)} to {hostname}.")
        self._json(
            "POST",
            f"/api/v2/device/{_device_id(device)}/name",
            token=token,
            body={"name": hostname},
        )

    def _json(self, method, path, *, token="", body=None, form=None):
        headers = {}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(API + path, data=data, headers=headers, method=method)
        try:
            with self.opener(request) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = _snippet(exc.read())
            raise RuntimeError(f"HTTP {exc.code} {detail}".strip()) from exc
        if not raw or not raw.strip():
            return {}
        try:
            return json.loads(raw.decode())
        except json.JSONDecodeError as exc:
            raise RuntimeError("Tailscale returned a response that was not JSON.") from exc


def _device_id(device):
    device_id = device.get("id") or device.get("nodeId") or ""
    if not device_id:
        raise RuntimeError("Tailscale device is missing an id.")
    return device_id
