"""Vagrant commands for one VM directory."""

from pathlib import Path

from vmboot.errors import VmbootError


def parse_status(text):
    state = "not_created"
    for line in text.splitlines():
        parts = line.split(",", 3)
        if len(parts) == 4 and parts[2] == "state":
            state = parts[3].strip() or state
    return state


class Vagrant:
    def __init__(self, runner, directory):
        self.runner = runner
        self.directory = str(Path(directory))

    def _run(self, args, *, input=None, check=True):
        return self.runner.run(args, cwd=self.directory, input=input, check=check)

    def status(self):
        result = self._run(["vagrant", "status", "--machine-readable"], check=False)
        if result.code != 0:
            detail = (result.err or result.out).strip()
            raise VmbootError(detail or f"vagrant status failed in {self.directory}")
        return parse_status(result.out)

    def up(self, *, provision=True, provision_with=None):
        args = ["vagrant", "up"]
        if not provision:
            args.append("--no-provision")
        elif provision_with:
            args.extend(["--provision-with", provision_with])
        self._run(args)

    def halt(self):
        self._run(["vagrant", "halt"])

    def destroy(self):
        self._run(["vagrant", "destroy", "-f"])

    def provision(self, name):
        self._run(["vagrant", "provision", "--provision-with", name])

    def rsync(self):
        self._run(["vagrant", "rsync"])

    def ssh(self, command, *, input=None, check=False):
        return self._run(["vagrant", "ssh", "-c", command], input=input, check=check)

    def upload(self, source, destination):
        self._run(["vagrant", "upload", str(source), destination])

    def validate(self):
        self._run(["vagrant", "validate"])
