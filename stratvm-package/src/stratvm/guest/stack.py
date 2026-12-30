"""Compose helpers and the files Komodo reads from the guest disk."""

import json
import os
import shutil
from pathlib import Path

from stratvm.errors import StratvmError

HELD_BACK = frozenset({"tailscale", "periphery", "komodo", "mongo"})


def listed_lines(path):
    path = Path(path)
    if not path.is_file():
        return []
    lines = []
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            lines.append(line)
    return lines


def listed_stacks(work):
    rows = []
    for line in listed_lines(Path(work) / "stacks" / "list"):
        name = Path(line).parent.name
        rows.append((name, line))
    return rows


def install_stack_files(work, komodo_root, vm_env):
    registry = vm_env.get("STRATVM_REGISTRY", "")
    env_lines = [f"STRATVM_REGISTRY={registry}"]
    for key in sorted(item for item in vm_env if item.startswith("STRATVM_IMAGE_")):
        env_lines.append(f"{key}={vm_env[key]}")
    env_text = "\n".join(env_lines) + "\n"
    names = []
    for name, relative in listed_stacks(work):
        src = Path(work) / relative
        dest = Path(komodo_root) / "stacks" / name
        dest.mkdir(parents=True, exist_ok=True)
        if not src.is_file():
            print(f"Missing {src}, so that stack was not copied.")
            continue
        shutil.copyfile(src, dest / "compose.yaml")
        (dest / ".env").write_text(env_text)
        if name not in names:
            names.append(name)
    return names


def profiles_for(role, vm_env=None):
    raw = None if vm_env is None else vm_env.get("STRATVM_PROFILES")
    if raw is not None:
        return tuple(item.strip() for item in raw.split(",") if item.strip())
    if role == "admin":
        return ("hub", "managed")
    if role == "registry":
        return ("registry", "managed")
    return ("managed",)


def services_from_config(config):
    rows = []
    services = config.get("services") if isinstance(config, dict) else None
    for name, spec in (services or {}).items():
        if not isinstance(spec, dict):
            continue
        rows.append((name, spec.get("image") or "", tuple(spec.get("profiles") or ())))
    return rows


def run_compose(runner, directory, args, env_files=()):
    command = ["docker", "compose"]
    for path in env_files:
        if path and Path(path).is_file():
            command.extend(["--env-file", str(path)])
    command.extend(args)
    return runner.run(command, cwd=str(directory), check=False)


def stack_images(runner, directory, name):
    result = run_compose(
        runner,
        directory,
        ["-p", name, "config", "--images"],
        env_files=[Path(directory) / ".env"],
    )
    if result.code != 0:
        raise StratvmError(result.detail(f"Could not read images for stack {name}."))
    return [line.strip() for line in result.out.splitlines() if line.strip()]


def project_container_ids(runner, directory, name):
    result = run_compose(runner, directory, ["-p", name, "ps", "-q"])
    if result.code != 0:
        raise StratvmError(result.detail(f"Could not list stack {name}."))
    return [line.strip() for line in result.out.splitlines() if line.strip()]


def recreate_project(runner, directory, name):
    result = run_compose(
        runner,
        directory,
        ["-p", name, "up", "-d"],
        env_files=[Path(directory) / ".env"],
    )
    if result.code != 0:
        raise StratvmError(result.detail(f"Could not recreate stack {name}."))


class Compose:
    def __init__(self, runner, work, env_files, extra=None, profiles=()):
        self.runner = runner
        self.directory = str(Path(work) / "docker-admin")
        self.env_files = [str(path) for path in env_files if path]
        self.extra = dict(extra or {})
        self.profiles = tuple(profiles)

    def _env(self):
        env = os.environ.copy()
        env.update(self.extra)
        return env

    def run(self, args, *, check=True):
        command = ["docker", "compose"]
        for path in self.env_files:
            command.extend(["--env-file", path])
        for profile in self.profiles:
            command.extend(["--profile", profile])
        command.extend(args)
        return self.runner.run(command, cwd=self.directory, env=self._env(), check=check)

    def service_id(self, service):
        result = self.run(["ps", "-q", service], check=False)
        return result.out.strip().splitlines()[-1].strip() if result.out.strip() else ""

    def service_line(self, service):
        result = self.run(["ps", "--format", "{{.Service}} {{.Status}}"], check=False)
        for line in result.out.splitlines():
            if line.startswith(f"{service} "):
                return line
        return ""

    def tailscale_up(self):
        line = self.service_line("tailscale")
        return "Up" in line and "Restarting" not in line

    def _with_profiles(self, profiles, args):
        command = []
        for profile in profiles:
            command.extend(["--profile", profile])
        command.extend(args)
        return command

    def config_images(self, profiles=()):
        result = self.run(self._with_profiles(profiles, ["config", "--images"]), check=False)
        if result.code != 0:
            raise StratvmError(result.detail("Could not read compose images."))
        return [line.strip() for line in result.out.splitlines() if line.strip()]

    def config_services(self, profiles=()):
        result = self.run(
            self._with_profiles(profiles, ["config", "--format", "json"]),
            check=False,
        )
        if result.code != 0:
            raise StratvmError(result.detail("Could not read the compose config."))
        try:
            config = json.loads(result.out or "{}")
        except json.JSONDecodeError as exc:
            raise StratvmError("Could not read the compose config.") from exc
        return services_from_config(config)
