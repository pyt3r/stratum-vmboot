"""Vagrant commands for one VM directory."""

import os
from pathlib import Path

from stratvm.errors import StratvmError


def parse_status(text):
    state = "not_created"
    for line in text.splitlines():
        parts = line.split(",", 3)
        if len(parts) == 4 and parts[2] == "state":
            state = parts[3].strip() or state
    return state


class Vagrant:
    def __init__(self, runner, directory, env=None):
        self.runner = runner
        self.directory = str(Path(directory))
        self.env = env

    def _run(self, args, *, input=None, check=True, env=None, stream=False):
        merged = None
        if self.env is not None or env is not None:
            merged = os.environ.copy()
            if self.env is not None:
                merged.update(self.env)
            if env is not None:
                merged.update(env)
        return self.runner.run(
            args, cwd=self.directory, input=input, check=check, env=merged, stream=stream
        )

    def status(self):
        result = self._run(["vagrant", "status", "--machine-readable"], check=False)
        if result.code != 0:
            raise StratvmError(result.detail(f"vagrant status failed in {self.directory}"))
        return parse_status(result.out)

    def up(self, *, provision=True, provision_with=None, env=None):
        args = ["vagrant", "up"]
        if not provision:
            args.append("--no-provision")
        elif provision_with:
            args.extend(["--provision-with", provision_with])
        self._run(args, env=env, stream=True)

    def halt(self):
        self._run(["vagrant", "halt"], stream=True)

    def destroy(self):
        self._run(["vagrant", "destroy", "-f"], stream=True)

    def provision(self, name):
        self._run(["vagrant", "provision", "--provision-with", name], stream=True)

    def rsync(self):
        self._run(["vagrant", "rsync"], stream=True)

    def ssh(self, command, *, input=None, check=False):
        # --no-tty keeps the remote command's stdout free of a PTY banner.
        return self._run(
            ["vagrant", "ssh", "-c", command, "--no-tty"],
            input=input,
            check=check,
        )

    def ssh_config(self):
        result = self._run(["vagrant", "ssh-config"], check=False)
        if result.code != 0 or not result.out.strip():
            raise StratvmError(result.detail(f"vagrant ssh-config failed in {self.directory}"))
        return result.out

    def upload(self, source, destination):
        self._run(["vagrant", "upload", str(source), destination], stream=True)

    def package(self, output):
        self._run(["vagrant", "package", "--output", str(output)], stream=True)

    def validate(self):
        self._run(["vagrant", "validate"])
