"""Compose helpers and the files Komodo reads from the guest disk."""

import os
import shutil
from pathlib import Path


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
    registry = vm_env.get("STRATUM_REGISTRY", "")
    names = []
    for name, relative in listed_stacks(work):
        src = Path(work) / relative
        dest = Path(komodo_root) / "stacks" / name
        dest.mkdir(parents=True, exist_ok=True)
        if not src.is_file():
            print(f"Missing {src}, so that stack was not copied.")
            continue
        shutil.copyfile(src, dest / "compose.yaml")
        (dest / ".env").write_text(f"STRATUM_REGISTRY={registry}\n")
        if name not in names:
            names.append(name)
    return names


class Compose:
    def __init__(self, runner, work, env_files, extra=None):
        self.runner = runner
        self.directory = str(Path(work) / "docker-admin")
        self.env_files = [str(path) for path in env_files if path]
        self.extra = dict(extra or {})

    def _env(self):
        env = os.environ.copy()
        env.update(self.extra)
        return env

    def run(self, args, *, check=True):
        command = ["docker", "compose"]
        for path in self.env_files:
            command.extend(["--env-file", path])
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
