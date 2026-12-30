"""Komodo Core client. HTTP goes through the caller's transport."""

import json
import os
import urllib.error
import urllib.request

from stratvm.errors import StratvmError
from stratvm.guest.launch import self_command

KOMODO_URL = "http://127.0.0.1:9120"


def unwrap(obj):
    if isinstance(obj, dict) and "data" in obj:
        return obj["data"]
    return obj


def as_list(obj):
    obj = unwrap(obj)
    if isinstance(obj, dict):
        obj = obj.get("accounts") or [obj]
    if not isinstance(obj, list):
        return []
    return obj


def oid(item):
    if not isinstance(item, dict):
        return ""
    for key in ("id", "_id"):
        value = item.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict) and value.get("$oid"):
            return value["$oid"]
    return ""


def error_text(obj):
    if not isinstance(obj, dict):
        return "bad"
    err = obj.get("error")
    if isinstance(err, dict):
        return err.get("error") or "bad"
    return err or "bad"


def jwt_from(obj):
    if not isinstance(obj, dict):
        return ""
    data = obj.get("data") if isinstance(obj.get("data"), dict) else None
    if obj.get("jwt"):
        return obj["jwt"]
    if data:
        return data.get("jwt", "") or ""
    return ""


def private_key_from(obj):
    if isinstance(obj, dict):
        return obj.get("private_key") or ""
    return ""


def registry_id_from(obj, domain, user):
    for item in as_list(obj):
        if isinstance(item, dict) and item.get("domain") == domain and item.get("username") == user:
            return oid(item)
    return ""


def registry_body(domain, user, token, account_id):
    account = {"domain": domain, "username": user, "token": token}
    if account_id:
        return {"id": account_id, "account": account}
    return {"account": account}


def api_ok(obj, expect, domain):
    if not isinstance(obj, dict):
        return "bad"
    if obj.get("error"):
        return error_text(obj)
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    if expect == "domain":
        if obj.get("domain") == domain or data.get("domain") == domain:
            return "ok"
        return "bad"
    if obj.get("name") or data.get("name"):
        return "ok"
    return "bad"


def _endpoint_missing(obj):
    if not isinstance(obj, dict):
        return True
    if not obj.get("error"):
        return False
    text = error_text(obj).lower()
    return "not found" in text or "unknown" in text


def _call_failure(obj):
    if not isinstance(obj, dict):
        return "bad"
    if obj.get("error"):
        return error_text(obj)
    return ""


def count_of(obj):
    obj = unwrap(obj)
    if isinstance(obj, list):
        return len(obj)
    return 0


def names_of(obj):
    found = {}
    for item in as_list(obj):
        if isinstance(item, dict) and item.get("name"):
            found[item["name"]] = item.get("id") or ""
    return found


def stack_plan(servers, stacks, stack_names, guests, root, prefix=""):
    rows = []
    for guest in guests:
        server_id = servers.get(guest) or ""
        role = guest.removeprefix(f"{prefix}-") if prefix else guest
        for name in stack_names:
            stack_name = f"{name}-{role}"
            rows.append(
                (
                    stack_name,
                    stacks.get(stack_name) or "",
                    server_id,
                    f"{root}/{name}",
                    name,
                    guest,
                )
            )
    return rows


def action_body(name, action_id, file_contents, arguments):
    config = {
        "file_contents": file_contents,
        "arguments": json.dumps(arguments, ensure_ascii=False),
        "arguments_format": "json",
    }
    if action_id:
        return {"id": action_id, "config": config}
    return {"name": name, "config": config}


def stale_action(name, wanted):
    if name in wanted:
        return False
    return name.startswith("stratvm-")


def procedure_body(name, procedure_id, stages):
    config = {"stages": stages}
    if procedure_id:
        return {"id": procedure_id, "config": config}
    return {"name": name, "config": config}


def stale_procedure(name, wanted):
    if name in wanted:
        return False
    return name.startswith("stratvm-")


def stack_body(stack_name, stack_id, server_id, run_dir, project_name, domain, user):
    config = {
        "server_id": server_id,
        "files_on_host": True,
        "run_directory": run_dir,
        "file_paths": ["compose.yaml"],
        "project_name": project_name,
        "registry_provider": domain or "",
        "registry_account": user or "",
    }
    if stack_id:
        return {"id": stack_id, "config": config}
    return {"name": stack_name, "config": config}


def _loads(text):
    if text is None or not str(text).strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


class KomodoClient:
    def __init__(self, transport, domain, user, url=KOMODO_URL, sleep=None, attempts=30):
        self.transport = transport
        self.domain = domain
        self.user = user
        self.url = url.rstrip("/")
        self.sleep = sleep or (lambda _seconds: None)
        self.attempts = attempts
        self.prefix = ""
        self.guest_label = "guests"

    def _request(self, method, path, body, jwt=""):
        headers = {"Content-Type": "application/json"}
        if jwt:
            headers["authorization"] = f"Bearer {jwt}"
        payload = json.dumps(body) if body is not None else ""
        try:
            text = self.transport.request(method, f"{self.url}{path}", payload, headers)
        except OSError:
            return None
        return _loads(text)

    def login(self, username, password):
        if not username or not password:
            return ""
        body = {"username": username, "password": password}
        for _ in range(self.attempts):
            token = jwt_from(self._request("POST", "/auth/login/LoginLocalUser", body))
            if token:
                return token
            self.sleep(1)
        return ""

    def onboarding_count(self, jwt):
        return count_of(self._request("POST", "/read/ListOnboardingKeys", {}, jwt))

    def create_onboarding_key(self, jwt, existing):
        if not jwt:
            print(
                "Komodo Core did not accept the admin login. "
                "The guest is up. Fix the account and run this again."
            )
            return ""
        if existing and self.onboarding_count(jwt) != 0:
            return ""
        obj = self._request(
            "POST",
            "/write/CreateOnboardingKey",
            {
                "name": f"{self.prefix}-guests" if self.prefix else self.guest_label,
                "expires": 0,
                "privileged": True,
            },
            jwt,
        )
        key = private_key_from(obj)
        if not key:
            print(
                "Komodo Core did not return an onboarding key. "
                "The guest is up. Run this again after Core is healthy."
            )
            return ""
        print("Created the Komodo onboarding key.")
        return key

    def ensure_registry(self, jwt, token):
        if not token or token == "replace-with-github-token":
            print("secrets/ghcr-token is empty, so the Komodo GHCR provider was not configured.")
            return
        if not jwt:
            print(
                "Komodo Core did not accept the admin login, "
                "so the GHCR provider was not configured."
            )
            return
        listed = self._request(
            "POST",
            "/read/ListImageRegistryAccounts",
            {"domain": self.domain, "username": self.user},
            jwt,
        )
        account_id = registry_id_from(listed, self.domain, self.user)
        body = registry_body(self.domain, self.user, token, account_id)
        if account_id:
            print(f"Updating Komodo registry {self.domain}.")
            path = "/write/UpdateImageRegistryAccount"
        else:
            print(f"Creating Komodo registry {self.domain}.")
            path = "/write/CreateImageRegistryAccount"
        result = api_ok(self._request("POST", path, body, jwt), "domain", self.domain)
        if result != "ok":
            print(f"Could not configure the Komodo GHCR provider. {result}")
            print("The guest is up. Run this again after Core is healthy.")

    def list_named(self, jwt, path):
        return names_of(self._request("POST", path, {}, jwt))

    def wait_for_servers(self, jwt, guests):
        for _ in range(self.attempts):
            present = self.list_named(jwt, "/read/ListServers")
            if all(guest in present for guest in guests):
                return True
            self.sleep(2)
        print("Timed out waiting for the Komodo servers.")
        return False

    def wait_for_ok(self, jwt, guests):
        for _ in range(self.attempts):
            ready = True
            for guest in guests:
                state = unwrap(
                    self._request("POST", "/read/GetServerState", {"server": guest}, jwt)
                )
                if not isinstance(state, dict) or state.get("status") != "Ok":
                    ready = False
                    break
            if ready:
                return True
            self.sleep(2)
        print("Timed out waiting for the Komodo servers to report Ok.")
        return False

    def ensure_stacks(self, jwt, stack_names, guests, root, redeploy=False, account=True):
        if not jwt:
            print("Komodo Core did not accept the admin login, so the stacks were not configured.")
            return
        domain = self.domain if account else ""
        user = self.user if account else ""
        servers = self.list_named(jwt, "/read/ListServers")
        stacks = self.list_named(jwt, "/read/ListStacks")
        for stack_name, stack_id, server_id, run_dir, project, guest in stack_plan(
            servers, stacks, stack_names, guests, root, prefix=self.prefix
        ):
            if not server_id:
                print(
                    f"Komodo does not have {guest} yet, so stack {stack_name} was not configured."
                )
                continue
            body = stack_body(stack_name, stack_id, server_id, run_dir, project, domain, user)
            if stack_id:
                print(f"Updating Komodo stack {stack_name}.")
                path = "/write/UpdateStack"
            else:
                print(f"Creating Komodo stack {stack_name}.")
                path = "/write/CreateStack"
            result = api_ok(self._request("POST", path, body, jwt), "name", self.domain)
            if result != "ok":
                print(f"Could not configure Komodo stack {stack_name}. {result}")
                continue
            self._deploy_stack(jwt, stack_name, redeploy=redeploy)

    def ensure_actions(self, jwt, scripts, rows):
        if not jwt:
            print("Komodo Core did not accept the admin login, so the actions were not configured.")
            return
        if not isinstance(scripts, dict):
            scripts = {}
        existing = names_of(self._request("POST", "/read/ListActions", {"limit": 0}, jwt))
        wanted = set()
        for row in rows:
            name = row.get("name") or ""
            if not name:
                continue
            script = scripts.get(row.get("script"))
            if not isinstance(script, str):
                print(f"Komodo action {name} names an unknown script, so it was skipped.")
                continue
            wanted.add(name)
            arguments = row.get("arguments") or {}
            action_id = existing.get(name) or ""
            body = action_body(name, action_id, script, arguments)
            if action_id:
                print(f"Updating Komodo action {name}.")
                path = "/write/UpdateAction"
            else:
                print(f"Creating Komodo action {name}.")
                path = "/write/CreateAction"
            result = api_ok(self._request("POST", path, body, jwt), "name", self.domain)
            if result != "ok":
                print(f"Could not configure Komodo action {name}. {result}")
        for name, action_id in existing.items():
            if not stale_action(name, wanted):
                continue
            print(f"Deleting Komodo action {name}.")
            result = api_ok(
                self._request("POST", "/write/DeleteAction", {"id": action_id or name}, jwt),
                "name",
                self.domain,
            )
            if result != "ok":
                print(f"Could not delete Komodo action {name}. {result}")

    def ensure_procedures(self, jwt, rows):
        if not jwt:
            print(
                "Komodo Core did not accept the admin login, so the procedures were not configured."
            )
            return
        existing = names_of(self._request("POST", "/read/ListProcedures", {"limit": 0}, jwt))
        wanted = set()
        for row in rows:
            name = row.get("name") or ""
            if not name:
                continue
            wanted.add(name)
            stages = row.get("stages") or []
            procedure_id = existing.get(name) or ""
            body = procedure_body(name, procedure_id, stages)
            if procedure_id:
                print(f"Updating Komodo procedure {name}.")
                path = "/write/UpdateProcedure"
            else:
                print(f"Creating Komodo procedure {name}.")
                path = "/write/CreateProcedure"
            result = api_ok(self._request("POST", path, body, jwt), "name", self.domain)
            if result != "ok":
                print(f"Could not configure Komodo procedure {name}. {result}")
        for name, procedure_id in existing.items():
            if not stale_procedure(name, wanted):
                continue
            print(f"Deleting Komodo procedure {name}.")
            result = api_ok(
                self._request("POST", "/write/DeleteProcedure", {"id": procedure_id or name}, jwt),
                "name",
                self.domain,
            )
            if result != "ok":
                print(f"Could not delete Komodo procedure {name}. {result}")

    def read(self, jwt, method, params):
        return unwrap(self._request("POST", f"/read/{method}", params or {}, jwt))

    def _deploy_stack(self, jwt, stack_name, redeploy=False):
        if redeploy:
            print(f"Redeploying Komodo stack {stack_name}.")
            result = self._request("POST", "/execute/DeployStack", {"stack": stack_name}, jwt)
            failure = _call_failure(result)
            if failure:
                print(f"Could not deploy Komodo stack {stack_name}. {failure}")
            return
        print(f"Deploying Komodo stack {stack_name}.")
        result = self._request(
            "POST",
            "/execute/DeployStackIfChanged",
            {"stack": stack_name},
            jwt,
        )
        if _endpoint_missing(result):
            result = self._request("POST", "/execute/DeployStack", {"stack": stack_name}, jwt)
        failure = _call_failure(result)
        if failure:
            print(f"Could not deploy Komodo stack {stack_name}. {failure}")


def netns_prefix(runner, container_id):
    """Argv prefix that runs a command inside a container's network namespace."""
    result = runner.run(["docker", "inspect", "--format", "{{.State.Pid}}", container_id])
    pid = result.out.strip()
    if result.code != 0 or not pid.isdigit() or int(pid) == 0:
        raise StratvmError(result.detail(f"Container {container_id} is not running."))
    return ["nsenter", f"--net=/proc/{pid}/ns/net"]


class NetnsTransport:
    """Run the HTTP helper inside a container's network namespace."""

    def __init__(self, runner, container_id):
        self.runner = runner
        self.container_id = container_id

    def request(self, method, url, body, headers):
        _status, _headers, response = self.exchange(method, url, body, headers)
        return response

    def exchange(self, method, url, body, headers, *, response_headers=False):
        if not self.container_id:
            raise StratvmError("Komodo container id is empty.")
        payload = {
            "method": method,
            "url": url,
            "body": body,
            "headers": headers,
        }
        if response_headers:
            payload["response_headers"] = True
        try:
            prefix = netns_prefix(self.runner, self.container_id)
        except StratvmError:
            return 0, {}, ""
        result = self.runner.run(
            [*prefix, *self_command("internal", "http")],
            input=json.dumps(payload),
        )
        if result.code != 0:
            return 0, {}, ""
        status_line, _sep, rest = result.out.partition("\n")
        try:
            status = int(status_line)
        except ValueError:
            return 0, {}, result.out
        if not response_headers:
            return status, {}, rest
        header_line, _sep, response = rest.partition("\n")
        parsed = _loads(header_line)
        if not isinstance(parsed, dict):
            parsed = {}
        return status, {str(key).lower(): value for key, value in parsed.items()}, response


def serve_http(raw):
    request = json.loads(raw or "{}")
    data = request.get("body") or None
    if isinstance(data, str):
        data = data.encode()
    req = urllib.request.Request(
        request["url"],
        data=data,
        headers=request.get("headers") or {},
        method=request.get("method") or "POST",
    )
    try:
        with urllib.request.urlopen(req) as response:
            body = response.read()
            status = response.status
            header_items = response.headers.items()
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read()
        header_items = exc.headers.items() if exc.headers else []
    except urllib.error.URLError:
        return 1
    os.write(1, f"{status}\n".encode())
    if request.get("response_headers"):
        header_map = {str(key).lower(): value for key, value in header_items}
        os.write(1, (json.dumps(header_map) + "\n").encode())
    os.write(1, body)
    return 0
