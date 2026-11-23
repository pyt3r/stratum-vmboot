"""The only subprocess caller. Tests pass a fake with the same run method."""

import subprocess
from dataclasses import dataclass

from vmboot.errors import VmbootError


@dataclass
class Result:
    code: int
    out: str
    err: str


class Runner:
    def run(self, args, *, input=None, cwd=None, env=None, check=False):
        completed = subprocess.run(
            args,
            input=input,
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        result = Result(completed.returncode, completed.stdout, completed.stderr)
        if check and result.code != 0:
            detail = (result.err or result.out).strip()
            raise VmbootError(detail or f"{args[0]} failed")
        return result
