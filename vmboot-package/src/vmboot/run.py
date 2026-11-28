"""The only subprocess caller. Tests pass a fake with the same run method."""

import subprocess
from dataclasses import dataclass

from vmboot.errors import VmbootError


@dataclass
class Result:
    code: int
    out: str
    err: str

    def detail(self, fallback=""):
        parts = []
        for part in (self.out, self.err):
            text = (part or "").strip()
            if text and text not in parts:
                parts.append(text)
        return "\n".join(parts) or fallback


class Runner:
    def run(self, args, *, input=None, cwd=None, env=None, check=False, stream=False):
        completed = subprocess.run(
            args,
            input=input,
            cwd=cwd,
            env=env,
            text=True,
            capture_output=not stream,
            check=False,
        )
        result = Result(
            completed.returncode,
            "" if stream else completed.stdout,
            "" if stream else completed.stderr,
        )
        if check and result.code != 0:
            raise VmbootError(result.detail(f"{args[0]} failed"))
        return result
