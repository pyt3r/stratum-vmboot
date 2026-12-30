"""Browser URLs for each VM, derived from the Caddy routes that VM serves."""

import re
from pathlib import Path
from urllib.parse import urlsplit

from stratvm.assets import guest_assets
from stratvm.inventory import machine_dir

_HANDLE = re.compile(r"^(handle|handle_path)(?:\s+(\S+))?\s*\{$")
_SIMPLE = re.compile(r"^/[A-Za-z0-9._~/-]*\*?$")
_PROXY = re.compile(r"^reverse_proxy\s+(?:https?://)?(\S+)", re.MULTILINE)
_DEAD = re.compile(r"^(?:error|abort)\b|^respond\b.*\s[45]\d\d$")
_KOMODO = {"127.0.0.1:9120", "localhost:9120"}
_DOZZLE = {"127.0.0.1:8080", "localhost:8080"}
_REGISTRY = {"127.0.0.1:8081", "127.0.0.1:8082", "127.0.0.1:8083"}


def vm_host(inventory, vm):
    return f"{vm.hostname}.{inventory.lab.tailnet}.ts.net"


def base_url(inventory, vm):
    return f"https://{vm_host(inventory, vm)}"


def routes_file(root, inventory, vm):
    """The routes file this VM serves: its overlay, then vm/guest, then the packaged one."""
    name = "routes-registry.Caddyfile" if inventory.is_registry(vm) else "routes.Caddyfile"
    relative = Path("docker-admin") / name
    trees = [guest_assets()]
    if root is not None:
        trees = [machine_dir(root, vm.name) / "overlay", Path(root) / "vm" / "guest", *trees]
    for tree in trees:
        if (tree / relative).is_file():
            return tree / relative
    return guest_assets() / relative


def _lines(text):
    for line in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if line:
            yield line


def _blocks(text):
    """(directive, matcher, body) for each top-level handle block."""
    depth = 0
    current = None
    body = []
    for line in _lines(text):
        opens = line == "{" or line.endswith(" {")
        closes = line == "}"
        if current is not None:
            if closes and depth == 2:
                yield current[0], current[1], body
                current = None
            else:
                body.append(line)
        elif depth == 1:
            found = _HANDLE.match(line)
            if found:
                current = (found.group(1), found.group(2) or "*")
                body = []
        if opens:
            depth += 1
        elif closes:
            depth = max(depth - 1, 0)


def _path(matcher):
    if matcher in {"*", "/*", "/"}:
        return "/"
    if not _SIMPLE.match(matcher):
        return ""
    if matcher.endswith("*"):
        return matcher[:-1].rstrip("/") + "/"
    return matcher


def _kind(path, body):
    text = "\n".join(body)
    found = _PROXY.search(text)
    upstream = found.group(1) if found else ""
    if upstream in _KOMODO:
        return "hub"
    if upstream in _DOZZLE and path.rstrip("/") == "/dozzle":
        return "hub"
    if upstream in _REGISTRY or "/srv/home" in text:
        return "registry"
    return "app"


def route_paths(text, *, core=False):
    """Browsable paths in a routes file. App routes come before the built-in ones."""
    apps, builtin = [], []
    for _directive, matcher, body in _blocks(text):
        path = _path(matcher)
        if not path or path.rstrip("/") == "/v2":
            continue
        if not body or all(_DEAD.match(line) for line in body):
            continue
        kind = _kind(path, body)
        if kind == "hub" and not core:
            continue
        if kind == "hub" and path == "/dozzle/":
            path = "/dozzle"
        target = apps if kind == "app" else builtin
        if path not in apps and path not in builtin:
            target.append(path)
    builtin.sort(key=lambda path: path != "/")
    return apps + builtin


def derived_urls(root, inventory, vm):
    path = routes_file(root, inventory, vm)
    text = path.read_text(errors="replace")
    base = base_url(inventory, vm)
    return tuple(base + item for item in route_paths(text, core=inventory.is_core(vm)))


def vm_urls(root, inventory, vm):
    if vm.derive_urls:
        return derived_urls(root, inventory, vm)
    if inventory.lab.schema_version < 2:
        return vm.urls
    base = base_url(inventory, vm)
    return tuple(base + url if url.startswith("/") else url for url in vm.urls)


def stale_urls(inventory, vm):
    """Explicit tailnet URLs that name a different host than this VM."""
    expected = vm_host(inventory, vm).lower()
    stale = []
    for url in vm.urls:
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            continue
        if host.endswith(".ts.net") and host != expected:
            stale.append(url)
    return stale
