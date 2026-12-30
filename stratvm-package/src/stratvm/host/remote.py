"""Run the same stratvm host command on another checkout."""

import shlex


def remote_args(ssh_target, repo, args):
    quoted = " ".join(shlex.quote(part) for part in args)
    inner = f"cd {shlex.quote(repo)} && .venv/bin/stratvm host {quoted}"
    return ["ssh", ssh_target, inner]


def run_remote(runner, ssh_target, repo, args, stdin=None):
    return runner.run(remote_args(ssh_target, repo, args), input=stdin, check=False)
