"""Per-role guest update. Admin starts Core. The other roles start Periphery."""

import os
import string
from dataclasses import dataclass
from pathlib import Path

from vmboot.envfile import load, normalize_authkey, upsert
from vmboot.errors import VmbootError
from vmboot.guest.komodo import DockerNetworkTransport, KomodoClient
from vmboot.guest.stack import Compose, install_stack_files, listed_lines, listed_stacks

PERIPHERY_VOLUME_KEY = "/var/lib/docker/volumes/stratum-vps_komodo-keys/_data/periphery.key"


@dataclass
class GuestPaths:
    work: Path = Path("/work/stratum-platform")
    generated: Path = Path("/opt/stratum-generated")
    secrets: Path = Path("/opt/stratum-secrets")
    ghcr_pat: Path = Path("/opt/stratum-ghcr-pat")
    komodo: Path = Path("/etc/komodo")
    stage_key: Path = Path("/run/komodo-onboarding-key")
    return_key: Path = Path("/run/komodo-onboarding-key.return")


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


def _periphery_has_key(runner, image):
    result = runner.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{PERIPHERY_VOLUME_KEY}:/periphery.key:ro",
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
    if not token or token == "replace-with-github-pat":
        print("secrets/ghcr-pat is empty, so the guest did not log in to GHCR.")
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
        raise VmbootError(f"{exc.args[0]} is not set, so {line} was not pulled.") from exc
    except ValueError as exc:
        raise VmbootError(f"Could not expand {line}. {exc}") from exc


def _pull_images(runner, work, vm_env):
    for line in listed_lines(Path(work) / "images"):
        image = _expand_image(line, vm_env)
        print(f"Pulling {image}.")
        result = runner.run(["docker", "pull", image])
        if result.code != 0:
            print(result.err.strip() or f"Could not pull {image}.")


def _compose(runner, paths, extra):
    env_files = [paths.generated / "vm.env", paths.secrets / "tailscale.env"]
    komodo_env = paths.secrets / "komodo.env"
    if komodo_env.is_file():
        env_files.append(komodo_env)
    return Compose(runner, paths.work, env_files, extra)


def _client(runner, container_id, transport, sleep, attempts):
    if transport is None:
        image = os.environ.get("VMBOOT_IMAGE", "")
        if not image:
            raise VmbootError("VMBOOT_IMAGE is empty.")
        transport = DockerNetworkTransport(runner, image, container_id)
    return KomodoClient(
        transport,
        domain=os.environ.get("GHCR_DOMAIN", "ghcr.io"),
        user=os.environ.get("GHCR_USER", "pyt3r"),
        sleep=sleep,
        attempts=attempts,
    )


def _load_guest(paths):
    vm_env_path = paths.generated / "vm.env"
    if not vm_env_path.is_file():
        raise VmbootError(f"Missing {vm_env_path}.")
    vm_env = load(vm_env_path)
    role = vm_env.get("STRATUM_ROLE", "")
    name = vm_env.get("STRATUM_VM", "")
    if not role or not name:
        raise VmbootError(f"STRATUM_ROLE or STRATUM_VM is empty in {vm_env_path}.")
    secret = paths.secrets / "tailscale.env"
    if not secret.is_file():
        raise VmbootError(
            f"Missing {secret}. Paste the Tailscale auth key into "
            f"secrets/vms/{name}/tailscale.env on the host, then update the guest again."
        )
    _chmod(secret)
    auth = normalize_authkey(load(secret).get("TS_AUTHKEY", ""))
    if not auth:
        raise VmbootError(
            f"TS_AUTHKEY is empty in {secret}. Create the auth key first, paste it, "
            "then run this again."
        )
    if not vm_env.get("TS_TAG"):
        raise VmbootError(f"TS_TAG is empty in {vm_env_path}.")
    return vm_env, auth


def _publish_key(paths, key):
    komodo_env = paths.secrets / "komodo.env"
    upsert(komodo_env, "KOMODO_ONBOARDING_KEY", key)
    _chmod(komodo_env)
    paths.return_key.write_text(key + "\n")
    _chmod(paths.return_key)


def _onboarding_for_periphery(paths, runner, image):
    staged = _read_staged(paths.stage_key)
    if staged:
        return staged
    if image and _periphery_has_key(runner, image):
        print("Periphery already has a key. This run will not send the onboarding key.")
    return ""


STORES = ("/srv/stratum-boxes", "/srv/stratum-packages", "/srv/stratum-images")


def _ensure_stores(runner, image):
    if not image:
        raise VmbootError("VMBOOT_IMAGE is empty.")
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
            *STORES,
        ],
        check=False,
    )
    if result.code != 0:
        raise VmbootError(result.detail("Could not create the registry stores."))


def _guests(vm_env):
    return [
        item.strip() for item in vm_env.get("KOMODO_STACK_SERVERS", "").split(",") if item.strip()
    ]


def _admin_hub(paths, runner, vm_env, token, names, stack, transport, sleep, attempts):
    komodo_env = load(paths.secrets / "komodo.env")
    db_pass = komodo_env.get("KOMODO_DATABASE_PASSWORD", "")
    admin_pass = komodo_env.get("KOMODO_INIT_ADMIN_PASSWORD", "")
    if not db_pass or not admin_pass:
        print(
            "KOMODO_DATABASE_PASSWORD and KOMODO_INIT_ADMIN_PASSWORD must be set "
            f"in secrets/vms/{vm_env['STRATUM_VM']}/komodo.env."
        )
        print("Komodo Core was not started. The guest is up.")
        return
    stack.run(["--profile", "hub", "up", "-d", "mongo", "komodo", "dozzle"])
    client = _client(runner, stack.service_id("komodo"), transport, sleep, attempts)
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
    client.ensure_registry(jwt, token)
    client.ensure_stacks(jwt, names, _guests(vm_env), "/etc/komodo/stacks")


def update_guest(paths, runner, *, expect_vm="", transport=None, sleep=None, attempts=30):
    vm_env, auth = _load_guest(paths)
    if expect_vm and vm_env["STRATUM_VM"] != expect_vm:
        raise VmbootError(f"This guest is {vm_env['STRATUM_VM']}, not {expect_vm}.")
    role = vm_env["STRATUM_ROLE"]
    domain = os.environ.get("GHCR_DOMAIN", "ghcr.io")
    user = os.environ.get("GHCR_USER", "pyt3r")
    image = os.environ.get("VMBOOT_IMAGE", "")
    extra = {"TS_AUTHKEY": auth, "PERIPHERY_ONBOARDING_KEY": ""}
    token = ""
    if role == "admin":
        token = _ghcr_login(runner, domain, user, paths.ghcr_pat)
        if token:
            _pull_images(runner, paths.work, vm_env)
    else:
        runner.run(["docker", "logout", domain])
    names = install_stack_files(paths.work, paths.komodo, vm_env)
    stack = _compose(runner, paths, extra)
    stack.run(["up", "-d"])
    stack.run(["up", "-d", "--force-recreate", "--no-deps", "routes", "dozzle-agent"])
    if role == "admin":
        _admin_hub(paths, runner, vm_env, token, names, stack, transport, sleep, attempts)
    else:
        staged = _onboarding_for_periphery(paths, runner, image)
        stack.extra["PERIPHERY_ONBOARDING_KEY"] = staged
    stack.run(["up", "-d", "--force-recreate", "--no-deps", "periphery"])
    if not stack.tailscale_up():
        tag = vm_env.get("TS_TAG", "")
        raise VmbootError(
            "Tailscale did not stay up. "
            f"The auth key must be allowed to assign tag:{tag}. "
            "Paste a reusable key that includes that tag, then run this again."
        )
    if role == "registry":
        _ensure_stores(runner, image)
        stack.run(
            [
                "--profile",
                "registry",
                "up",
                "-d",
                "--force-recreate",
                "--no-deps",
                "boxes",
                "pypi",
                "images",
            ]
        )
    listed = stack.run(["ps"], check=False)
    if listed.out:
        print(listed.out, end="" if listed.out.endswith("\n") else "\n")
    return 0


def sync_guest_stacks(
    paths, runner, *, transport=None, sleep=None, attempts=30, server="", redeploy=False
):
    vm_env, _auth = _load_guest(paths)
    if vm_env.get("STRATUM_ROLE") != "admin":
        raise VmbootError("Komodo stack sync runs on the admin guest.")
    komodo_env = load(paths.secrets / "komodo.env")
    stack = _compose(runner, paths, {})
    client = _client(runner, stack.service_id("komodo"), transport, sleep, attempts)
    jwt = client.login(
        vm_env.get("KOMODO_INIT_ADMIN_USERNAME", ""),
        komodo_env.get("KOMODO_INIT_ADMIN_PASSWORD", ""),
    )
    if not jwt:
        raise VmbootError(
            "Komodo Core did not accept the admin login, so the stacks were not configured."
        )
    guests = _guests(vm_env)
    if server:
        guests = [item for item in guests if item == server]
        if not guests:
            print(f"{server} is not a Komodo stack server, so stacks were not synced.")
            return 0
    client.wait_for_servers(jwt, guests)
    names = []
    for name, _relative in listed_stacks(paths.work):
        if name not in names:
            names.append(name)
    client.ensure_stacks(jwt, names, guests, "/etc/komodo/stacks", redeploy=redeploy)
    return 0
