"""Per-role guest update. Admin starts Core. The other roles start Periphery."""

import json
import os
import string
from dataclasses import dataclass
from pathlib import Path

from stratvm.artifacts import VERSION_LABEL, gather_report, render_json, render_table
from stratvm.envfile import load, normalize_authkey, upsert
from stratvm.errors import StratvmError
from stratvm.guest.komodo import DockerNetworkTransport, KomodoClient
from stratvm.guest.stack import (
    HELD_BACK,
    Compose,
    install_stack_files,
    listed_lines,
    listed_stacks,
    profiles_for,
    project_container_ids,
    recreate_project,
    stack_images,
)
from stratvm.inventory import GuestLayout, load_inventory
from stratvm.run import Runner


def _opt_dir(suffix):
    matches = sorted(path for path in Path("/opt").glob(f"*-{suffix}") if path.is_dir())
    return matches[0] if matches else None


def discover_guest_paths():
    """Find guest mounts from the environment, the working directory, or /opt."""
    generated = os.environ.get("STRATVM_GENERATED") or ""
    generated_path = Path(generated) if generated else _opt_dir("generated")
    slug = os.environ.get("STRATVM_SLUG") or ""
    if not slug and generated_path is not None:
        name = generated_path.name
        slug = name[: -len("-generated")] if name.endswith("-generated") else ""
    layout = GuestLayout(slug=slug or GuestLayout().slug)
    work = Path(os.environ.get("STRATVM_WORK") or Path.cwd())
    secrets_default = f"/opt/{slug}-secrets" if slug else layout.secrets
    token_default = f"/opt/{slug}-ghcr-token" if slug else layout.ghcr_token
    secrets = Path(os.environ.get("STRATVM_SECRETS") or secrets_default)
    token = Path(os.environ.get("STRATVM_GHCR_TOKEN") or token_default)
    return {
        "work": work,
        "generated": generated_path or Path(layout.generated),
        "secrets": secrets,
        "ghcr_token": token,
        "slug": slug or layout.slug,
    }


@dataclass
class GuestPaths:
    work: Path = None
    generated: Path = None
    secrets: Path = None
    ghcr_token: Path = None
    komodo: Path = Path("/etc/komodo")
    stage_key: Path = Path("/run/komodo-onboarding-key")
    return_key: Path = Path("/run/komodo-onboarding-key.return")
    slug: str = ""

    def __post_init__(self):
        found = discover_guest_paths()
        if self.work is None:
            self.work = found["work"]
        if self.generated is None:
            self.generated = found["generated"]
        if self.secrets is None:
            self.secrets = found["secrets"]
        if self.ghcr_token is None:
            self.ghcr_token = found["ghcr_token"]
        if not self.slug:
            self.slug = found["slug"]
        self.work = Path(self.work)
        self.generated = Path(self.generated)
        self.secrets = Path(self.secrets)
        self.ghcr_token = Path(self.ghcr_token)
        self.komodo = Path(self.komodo)
        self.stage_key = Path(self.stage_key)
        self.return_key = Path(self.return_key)


def _chmod(path):
    try:
        Path(path).chmod(0o600)
    except OSError:
        return


def _read_staged(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        return ""
    key = path.read_text().strip()
    path.unlink(missing_ok=True)
    return key


def compose_project(paths, vm_env=None):
    if vm_env and vm_env.get("COMPOSE_PROJECT_NAME"):
        return vm_env["COMPOSE_PROJECT_NAME"]
    env_project = os.environ.get("COMPOSE_PROJECT_NAME", "")
    if env_project:
        return env_project
    compose = Path(paths.work) / "docker-admin" / "compose.yaml"
    if compose.is_file():
        for line in compose.read_text().splitlines():
            if line.startswith("name:"):
                value = line.split(":", 1)[1].strip().strip("\"'")
                if value and not value.startswith("${"):
                    return value
    return GuestLayout().compose_project


def guest_layout(paths, vm_env=None):
    slug = paths.slug or GuestLayout().slug
    project = compose_project(paths, vm_env)
    work = str(paths.work)
    return GuestLayout(slug=slug, work_dir=work, compose_project=project)


def _periphery_has_key(runner, image, paths, vm_env=None):
    key = guest_layout(paths, vm_env).volume_key()
    result = runner.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{key}:/periphery.key:ro",
            image,
            "internal",
            "nonempty",
            "/periphery.key",
        ]
    )
    return result.code == 0


def _ghcr_login(runner, domain, user, pat_file):
    path = Path(pat_file)
    if not path.is_file() or path.stat().st_size == 0:
        print(f"Missing {path}, so the guest did not log in to GHCR.")
        return ""
    token = "".join(path.read_text().split())
    if not token or token == "replace-with-github-token":
        print("secrets/ghcr-token is empty, so the guest did not log in to GHCR.")
        return ""
    _chmod(path)
    result = runner.run(
        ["docker", "login", domain, "-u", user, "--password-stdin"],
        input=token,
    )
    if result.code != 0:
        print(result.err.strip() or "docker login failed.")
        return ""
    return token


def _expand_image(line, vm_env):
    try:
        return string.Template(line).substitute(vm_env)
    except KeyError as exc:
        raise StratvmError(f"{exc.args[0]} is not set, so {line} was not pulled.") from exc
    except ValueError as exc:
        raise StratvmError(f"Could not expand {line}. {exc}") from exc


def _pull_images(runner, work, vm_env):
    for line in listed_lines(Path(work) / "images"):
        image = _expand_image(line, vm_env)
        print(f"Pulling {image}.")
        result = runner.run(["docker", "pull", image])
        if result.code != 0:
            print(result.err.strip() or f"Could not pull {image}.")


def _guest_profiles(vm_env):
    return profiles_for(vm_env.get("STRATVM_ROLE", ""), vm_env)


def _has_profile(vm_env, name):
    return name in _guest_profiles(vm_env)


def _compose(runner, paths, extra, vm_env=None):
    env_files = [paths.generated / "vm.env", paths.secrets / "tailscale.env"]
    komodo_env = paths.secrets / "komodo.env"
    if komodo_env.is_file():
        env_files.append(komodo_env)
    profiles = _guest_profiles(vm_env) if vm_env is not None else ()
    return Compose(runner, paths.work, env_files, extra, profiles=profiles)


def _name_prefix(vm_env):
    if vm_env.get("STRATVM_PREFIX"):
        return vm_env["STRATVM_PREFIX"]
    hostname = vm_env.get("TS_HOSTNAME", "")
    vm = vm_env.get("STRATVM_VM", "")
    suffix = f"-{vm}"
    if hostname.endswith(suffix) and vm:
        return hostname[: -len(suffix)]
    return ""


def _client(runner, container_id, transport, sleep, attempts, vm_env=None):
    if transport is None:
        image = os.environ.get("STRATVM_IMAGE", "")
        if not image:
            raise StratvmError("STRATVM_IMAGE is empty.")
        transport = DockerNetworkTransport(runner, image, container_id)
    client = KomodoClient(
        transport,
        domain=os.environ.get("GHCR_DOMAIN", "ghcr.io"),
        user=os.environ.get("GHCR_USER", ""),
        sleep=sleep,
        attempts=attempts,
    )
    if vm_env:
        client.prefix = _name_prefix(vm_env)
    return client


def _load_guest(paths):
    vm_env_path = paths.generated / "vm.env"
    if not vm_env_path.is_file():
        raise StratvmError(f"Missing {vm_env_path}.")
    vm_env = load(vm_env_path)
    role = vm_env.get("STRATVM_ROLE", "")
    name = vm_env.get("STRATVM_VM", "")
    if not role or not name:
        raise StratvmError(f"STRATVM_ROLE or STRATVM_VM is empty in {vm_env_path}.")
    secret = paths.secrets / "tailscale.env"
    if not secret.is_file():
        raise StratvmError(
            f"Missing {secret}. Paste the Tailscale auth key into "
            f"secrets/vms/{name}/tailscale.env on the host, then update the guest again."
        )
    _chmod(secret)
    auth = normalize_authkey(load(secret).get("TS_AUTHKEY", ""))
    if not auth:
        raise StratvmError(
            f"TS_AUTHKEY is empty in {secret}. Create the auth key first, paste it, "
            "then run this again."
        )
    if not vm_env.get("TS_TAG"):
        raise StratvmError(f"TS_TAG is empty in {vm_env_path}.")
    return vm_env, auth


def _publish_key(paths, key):
    komodo_env = paths.secrets / "komodo.env"
    upsert(komodo_env, "KOMODO_ONBOARDING_KEY", key)
    _chmod(komodo_env)
    paths.return_key.write_text(key + "\n")
    _chmod(paths.return_key)


def _onboarding_for_periphery(paths, runner, image, vm_env=None):
    staged = _read_staged(paths.stage_key)
    if staged:
        return staged
    if image and _periphery_has_key(runner, image, paths, vm_env):
        print("Periphery already has a key. This run will not send the onboarding key.")
    return ""


def _ensure_stores(runner, image, paths, vm_env=None):
    if not image:
        raise StratvmError("STRATVM_IMAGE is empty.")
    stores = guest_layout(paths, vm_env).stores
    result = runner.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            "/srv:/srv",
            "--entrypoint",
            "mkdir",
            image,
            "-p",
            *stores,
        ],
        check=False,
    )
    if result.code != 0:
        raise StratvmError(result.detail("Could not create the registry stores."))


def _guests(vm_env):
    return [
        item.strip() for item in vm_env.get("KOMODO_STACK_SERVERS", "").split(",") if item.strip()
    ]


def _ghcr_account(paths):
    path = Path(paths.ghcr_token)
    if not path.is_file():
        return False
    token = "".join(path.read_text().split())
    return bool(token) and token != "replace-with-github-token"


def _core_stack_servers(vm_env):
    core = vm_env.get("TS_HOSTNAME", "")
    guests = _guests(vm_env)
    local = [item for item in guests if item == core]
    remote = [item for item in guests if item != core]
    return local, remote


def _start_listed_stacks(runner, paths):
    for name, _relative in listed_stacks(paths.work):
        run_dir = paths.komodo / "stacks" / name
        compose_file = run_dir / "compose.yaml"
        if not compose_file.is_file():
            print(f"Missing {compose_file}, so that stack was not started.")
            continue
        recreate_project(runner, run_dir, name)


def _admin_hub(paths, runner, vm_env, names, stack, transport, sleep, attempts):
    komodo_env = load(paths.secrets / "komodo.env")
    db_pass = komodo_env.get("KOMODO_DATABASE_PASSWORD", "")
    admin_pass = komodo_env.get("KOMODO_INIT_ADMIN_PASSWORD", "")
    if not db_pass or not admin_pass:
        print(
            "KOMODO_DATABASE_PASSWORD and KOMODO_INIT_ADMIN_PASSWORD must be set "
            f"in secrets/vms/{vm_env['STRATVM_VM']}/komodo.env."
        )
        print("Komodo Core was not started. The guest is up.")
        return
    stack.run(["--profile", "hub", "up", "-d", "mongo", "komodo", "dozzle"])
    client = _client(runner, stack.service_id("komodo"), transport, sleep, attempts, vm_env)
    jwt = client.login(vm_env.get("KOMODO_INIT_ADMIN_USERNAME", ""), admin_pass)
    if not jwt:
        print(
            "Komodo Core did not accept the admin login. "
            "The guest is up. Fix the account and run this again."
        )
        return
    key = client.create_onboarding_key(jwt, komodo_env.get("KOMODO_ONBOARDING_KEY", ""))
    if key:
        _publish_key(paths, key)
    token = ""
    if paths.ghcr_token.is_file():
        token = "".join(paths.ghcr_token.read_text().split())
    client.ensure_registry(jwt, token)
    _local, remote = _core_stack_servers(vm_env)
    if remote:
        client.ensure_stacks(jwt, names, remote, "/etc/komodo/stacks", account=_ghcr_account(paths))
    _ensure_actions(client, jwt, paths)
    return client, jwt


def update_guest(paths, runner, *, expect_vm="", transport=None, sleep=None, attempts=30):
    vm_env, auth = _load_guest(paths)
    if expect_vm and vm_env["STRATVM_VM"] != expect_vm:
        raise StratvmError(f"This guest is {vm_env['STRATVM_VM']}, not {expect_vm}.")
    domain = os.environ.get("GHCR_DOMAIN", "ghcr.io")
    image = os.environ.get("STRATVM_IMAGE", "")
    extra = {"TS_AUTHKEY": auth, "PERIPHERY_ONBOARDING_KEY": ""}
    managed = _has_profile(vm_env, "managed")
    hub = _has_profile(vm_env, "hub")
    registry = _has_profile(vm_env, "registry")
    if hub:
        _login_for_pull(paths, runner)
        _pull_images(runner, paths.work, vm_env)
    else:
        runner.run(["docker", "logout", domain])
    names = install_stack_files(paths.work, paths.komodo, vm_env)
    stack = _compose(runner, paths, extra, vm_env)
    stack.run(["up", "-d"])
    stack.run(["up", "-d", "--force-recreate", "--no-deps", "routes", "dozzle-agent"])
    hub_client = None
    if hub:
        hub_client = _admin_hub(paths, runner, vm_env, names, stack, transport, sleep, attempts)
    elif managed:
        staged = _onboarding_for_periphery(paths, runner, image, vm_env)
        stack.extra["PERIPHERY_ONBOARDING_KEY"] = staged
    if managed:
        stack.run(["up", "-d", "--force-recreate", "--no-deps", "periphery"])
    if hub_client:
        local, _remote = _core_stack_servers(vm_env)
        if local:
            client, jwt = hub_client
            client.wait_for_ok(jwt, local)
            client.ensure_stacks(
                jwt, names, local, "/etc/komodo/stacks", account=_ghcr_account(paths)
            )
    if not stack.tailscale_up():
        tag = vm_env.get("TS_TAG", "")
        raise StratvmError(
            "Tailscale did not stay up. "
            f"The auth key must be allowed to assign tag:{tag}. "
            "Paste a reusable key that includes that tag, then run this again."
        )
    if registry:
        _ensure_stores(runner, image, paths, vm_env)
        stack.run(
            [
                "up",
                "-d",
                "--force-recreate",
                "--no-deps",
                "boxes",
                "pypi",
                "images",
                "catalog",
            ]
        )
    if not managed:
        _start_listed_stacks(runner, paths)
    listed = stack.run(["ps"], check=False)
    if listed.out:
        print(listed.out, end="" if listed.out.endswith("\n") else "\n")
    return 0


def sync_guest_stacks(
    paths, runner, *, transport=None, sleep=None, attempts=30, server="", redeploy=False
):
    vm_env, _auth = _load_guest(paths)
    if not _has_profile(vm_env, "hub"):
        raise StratvmError("Komodo stack sync runs on the admin guest.")
    komodo_env = load(paths.secrets / "komodo.env")
    stack = _compose(runner, paths, {}, vm_env)
    client = _client(runner, stack.service_id("komodo"), transport, sleep, attempts, vm_env)
    jwt = client.login(
        vm_env.get("KOMODO_INIT_ADMIN_USERNAME", ""),
        komodo_env.get("KOMODO_INIT_ADMIN_PASSWORD", ""),
    )
    if not jwt:
        raise StratvmError(
            "Komodo Core did not accept the admin login, so the stacks were not configured."
        )
    guests = _guests(vm_env)
    if server:
        guests = [item for item in guests if item == server]
        if not guests:
            print(f"{server} is not a Komodo stack server, so stacks were not synced.")
            _ensure_actions(client, jwt, paths)
            return 0
    client.wait_for_servers(jwt, guests)
    core = vm_env.get("TS_HOSTNAME", "")
    local = [item for item in guests if item == core]
    if local:
        client.wait_for_ok(jwt, local)
    names = []
    for name, _relative in listed_stacks(paths.work):
        if name not in names:
            names.append(name)
    client.ensure_stacks(
        jwt,
        names,
        guests,
        "/etc/komodo/stacks",
        redeploy=redeploy,
        account=_ghcr_account(paths),
    )
    _ensure_actions(client, jwt, paths)
    return 0


def _ensure_actions(client, jwt, paths):
    path = Path(paths.work) / "komodo" / "actions.json"
    if not path.is_file():
        print(f"Missing {path}, so Komodo actions were not configured.")
        return
    try:
        payload = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise StratvmError(f"Could not read {path}. {exc}") from exc
    rows = payload.get("actions") if isinstance(payload, dict) else None
    scripts = payload.get("scripts") if isinstance(payload, dict) else None
    procedures = payload.get("procedures") if isinstance(payload, dict) else None
    if not _scripts_map(scripts) or not isinstance(rows, list) or not isinstance(procedures, list):
        raise StratvmError(
            f"{path} must contain a scripts map, an actions list, and a procedures list."
        )
    client.ensure_actions(jwt, scripts, rows)
    client.ensure_procedures(jwt, procedures)


def _scripts_map(value):
    if not isinstance(value, dict) or not value:
        return False
    return all(
        isinstance(key, str) and key and isinstance(body, str) and body
        for key, body in value.items()
    )


def _image_id(runner, image):
    result = runner.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], check=False)
    if result.code != 0:
        return ""
    return result.out.strip()


def _add_images(images, seen, lines):
    for image in lines:
        if image and image not in seen:
            seen.add(image)
            images.append(image)


def _relay_env_key(host_name):
    return "RELAY_SSH_" + host_name.upper().replace("-", "_")


def _guest_pulls_ghcr(paths):
    if os.environ.get("STRATVM_SOURCE", "") == "ghcr":
        return True
    vm_env_path = paths.generated / "vm.env"
    if not vm_env_path.is_file():
        return False
    domain = os.environ.get("GHCR_DOMAIN", "ghcr.io")
    prefix = domain + "/"
    return any(
        value.startswith(prefix)
        for key, value in load(vm_env_path).items()
        if key.startswith("STRATVM_IMAGE_")
    )


def _login_for_pull(paths, runner):
    if not _guest_pulls_ghcr(paths):
        return
    domain = os.environ.get("GHCR_DOMAIN", "ghcr.io")
    user = os.environ.get("GHCR_USER", "")
    if not user:
        print("GHCR_USER is empty, so the guest did not log in to GHCR.")
        return
    _ghcr_login(runner, domain, user, paths.ghcr_token)


def _collect_images(paths, runner):
    vm_env_path = paths.generated / "vm.env"
    if not vm_env_path.is_file():
        raise StratvmError(f"Missing {vm_env_path}.")
    vm_env = load(vm_env_path)
    role = vm_env.get("STRATVM_ROLE", "")
    if not role:
        raise StratvmError(f"STRATVM_ROLE is empty in {vm_env_path}.")
    stack = _compose(runner, paths, {}, vm_env)
    profiles = profiles_for(role, vm_env)
    images = []
    seen = set()
    _add_images(images, seen, stack.config_images(profiles))
    projects = []
    for name, _relative in listed_stacks(paths.work):
        run_dir = paths.komodo / "stacks" / name
        compose_file = run_dir / "compose.yaml"
        if not compose_file.is_file():
            print(f"Missing {compose_file}, so that stack was not updated.")
            continue
        project_images = stack_images(runner, run_dir, name)
        _add_images(images, seen, project_images)
        projects.append((name, run_dir))
    expanded = [_expand_image(line, vm_env) for line in listed_lines(paths.work / "images")]
    _add_images(images, seen, expanded)
    source = os.environ.get("STRATVM_SOURCE", "")
    stratvm_image = os.environ.get("STRATVM_IMAGE", "")
    if source == "mount":
        pass
    elif source in {"ghcr", "registry"} and not stratvm_image:
        raise StratvmError("STRATVM_IMAGE is empty.")
    elif stratvm_image:
        _add_images(images, seen, [stratvm_image])
    return stack, images, stack.config_services(profiles), projects


def _label_version(runner, image):
    result = runner.run(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            f'{{{{index .Config.Labels "{VERSION_LABEL}"}}}}',
            image,
        ],
        check=False,
    )
    if result.code != 0:
        return None
    version = result.out.strip()
    if version in {"", "<no value>"}:
        return ""
    return version


def _shown_version(image, version, *, present):
    if not present:
        return "missing"
    if version:
        return version
    name = image.rsplit("/", 1)[-1]
    tag = name.rsplit(":", 1)[-1] if ":" in name else ""
    if tag and tag != "latest":
        return tag
    return "unlabeled"


def _pull_listed(runner, images):
    for image in images:
        before = _label_version(runner, image)
        before_text = _shown_version(image, before, present=before is not None)
        print(f"Pulling {image}.")
        result = runner.run(["docker", "pull", image], check=False)
        if result.code != 0:
            fallback = os.environ.get("STRATVM_FALLBACK_IMAGE", "")
            stratvm_image = os.environ.get("STRATVM_IMAGE", "")
            if image == stratvm_image and fallback:
                print(f"Falling back to {fallback}.")
                pulled = runner.run(["docker", "pull", fallback], check=False)
                if pulled.code != 0:
                    raise StratvmError(pulled.detail(f"Could not pull {fallback}."))
                tagged = runner.run(["docker", "tag", fallback, image], check=False)
                if tagged.code != 0:
                    raise StratvmError(tagged.detail(f"Could not tag {image}."))
            else:
                raise StratvmError(result.detail(f"Could not pull {image}."))
        after = _label_version(runner, image)
        after_text = _shown_version(image, after, present=True)
        print(f"Pulled {image}. {before_text} -> {after_text}")


def _inspect(runner, container_id, template):
    result = runner.run(
        ["docker", "inspect", "--format", template, container_id],
        check=False,
    )
    if result.code != 0:
        return ""
    return result.out.strip()


def _image_differs(runner, container_id, image):
    running = _inspect(runner, container_id, "{{.Image}}")
    local = _image_id(runner, image)
    return bool(running and local and running != local)


def pull_images(paths, runner):
    _stack, images, _services, _projects = _collect_images(paths, runner)
    _login_for_pull(paths, runner)
    _pull_listed(runner, images)
    return 0


def update_containers(paths, runner):
    stack, images, services, projects = _collect_images(paths, runner)
    _login_for_pull(paths, runner)
    _pull_listed(runner, images)
    held = []
    for name, image, service_profiles in services:
        container_id = stack.service_id(name)
        if not container_id or not _image_differs(runner, container_id, image):
            continue
        if name in HELD_BACK:
            held.append(name)
            continue
        args = []
        for profile in service_profiles:
            args.extend(["--profile", profile])
        args.extend(["up", "-d", "--no-deps", name])
        result = stack.run(args, check=False)
        if result.code != 0:
            raise StratvmError(result.detail(f"Could not recreate {name}."))
    if held:
        print("Held back " + ", ".join(held) + ". stratvm host update recreates them.")
    for name, run_dir in projects:
        drifted = False
        for container_id in project_container_ids(runner, run_dir, name):
            ref = _inspect(runner, container_id, "{{.Config.Image}}")
            if ref and _image_differs(runner, container_id, ref):
                drifted = True
                break
        if drifted:
            recreate_project(runner, run_dir, name)
    return 0


def guest_artifacts(paths, runner, *, vm="", as_json=False, fetch=None, read=None, box_status=None):
    inventory = load_inventory(Path(paths.work) / "vm" / "inventory.toml")
    if vm:
        inventory.vm(vm)
    if fetch is None or read is None or box_status is None:
        vm_env, _auth = _load_guest(paths)
        if not _has_profile(vm_env, "hub"):
            raise StratvmError("The artifact report runs on the admin guest.")
    if fetch is None:
        fetch = _registry_fetch(paths, runner)
    status, _headers, _body = fetch("/v2/")
    if status != 200:
        hint = f"stratvm-check-{vm}" if vm else "stratvm-check-all"
        raise StratvmError(f"The registry is not answering /v2/. Run {hint}.")
    if read is None:
        read = _komodo_read(paths, runner)
    if box_status is None:
        box_status = _box_status(paths, runner)
    rows = gather_report(inventory, fetch, read, box_status, vm=vm)
    text = render_json(rows) if as_json else render_table(rows)
    print(text, end="" if text.endswith("\n") else "\n")
    return 0


def _registry_fetch(paths, runner):
    vm_env = load(paths.generated / "vm.env")
    stack = _compose(runner, paths, {}, vm_env)
    container_id = stack.service_id("tailscale")
    if not container_id:
        raise StratvmError("The tailscale container is not running.")
    image = os.environ.get("STRATVM_IMAGE", "")
    if not image:
        raise StratvmError("STRATVM_IMAGE is empty.")
    transport = DockerNetworkTransport(runner, image, container_id)
    inventory = load_inventory(Path(paths.work) / "vm" / "inventory.toml")
    inventory.require_registry()
    base = inventory.lab.registry_url

    def fetch(path, headers=None):
        status, response_headers, body = transport.exchange(
            "GET",
            base + path,
            "",
            headers or {},
            response_headers=True,
        )
        return status, response_headers, body

    return fetch


def _komodo_read(paths, runner):
    vm_env, _auth = _load_guest(paths)
    komodo_env = load(paths.secrets / "komodo.env")
    stack = _compose(runner, paths, {}, vm_env)
    container_id = stack.service_id("komodo")
    if not container_id:
        raise StratvmError("The komodo container is not running.")
    client = _client(runner, container_id, None, None, 30, vm_env)
    jwt = client.login(
        vm_env.get("KOMODO_INIT_ADMIN_USERNAME", ""),
        komodo_env.get("KOMODO_INIT_ADMIN_PASSWORD", ""),
    )
    if not jwt:
        raise StratvmError("Komodo Core did not accept the admin login.")

    def read(method, params):
        return client.read(jwt, method, params)

    return read


def _box_status(paths, runner):
    def box_status(host):
        result = relay(paths, runner, [host, "box-status"], capture=True)
        text = "\n".join(part for part in (result.out, result.err) if part)
        return result.code, text

    return box_status


def relay(paths, runner, args, *, capture=False):
    args = list(args)
    if args[:1] == ["--"]:
        args = args[1:]
    vm_env_path = paths.generated / "vm.env"
    if not vm_env_path.is_file():
        raise StratvmError(f"Missing {vm_env_path}.")
    vm_env = load(vm_env_path)
    if not _has_profile(vm_env, "hub"):
        raise StratvmError("The Komodo relay runs on the admin guest.")
    if len(args) < 2:
        raise StratvmError("Name a host and a host command to relay.")
    host_name, command = args[0], args[1:]
    key_name = _relay_env_key(host_name)
    target = vm_env.get(key_name, "")
    if not target:
        raise StratvmError(f"{key_name} is empty in vm.env.")
    image = os.environ.get("STRATVM_IMAGE", "")
    if not image:
        raise StratvmError("STRATVM_IMAGE is empty.")
    stdin = None
    if command[0] in {"create", "update"}:
        key = load(paths.secrets / "komodo.env").get("KOMODO_ONBOARDING_KEY", "").strip()
        if not key:
            raise StratvmError("KOMODO_ONBOARDING_KEY is empty in komodo.env.")
        command = [*command, "--key-stdin"]
        stdin = key + "\n"
    stack = _compose(runner, paths, {}, vm_env)
    container_id = stack.service_id("tailscale")
    if not container_id:
        raise StratvmError("The tailscale container is not running.")
    result = runner.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            f"--network=container:{container_id}",
            "-v",
            f"{paths.secrets}/komodo-relay:/opt/komodo-relay:ro",
            "-e",
            f"RELAY_SSH={target}",
            image,
            "internal",
            "ssh",
            *command,
        ],
        input=stdin,
        stream=not capture,
    )
    if capture:
        return result
    return result.code


def ssh_relay(args, runner=None, environ=None):
    args = list(args)
    if args[:1] == ["--"]:
        args = args[1:]
    runner = runner or Runner()
    environ = os.environ if environ is None else environ
    target = environ.get("RELAY_SSH", "")
    if not target:
        raise StratvmError("RELAY_SSH is empty.")
    if not args:
        raise StratvmError("Name a host command to run.")
    result = runner.run(
        [
            "ssh",
            "-i",
            "/opt/komodo-relay/id_ed25519",
            "-o",
            "UserKnownHostsFile=/opt/komodo-relay/known_hosts",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "BatchMode=yes",
            target,
            *args,
        ],
        stream=True,
    )
    return result.code
