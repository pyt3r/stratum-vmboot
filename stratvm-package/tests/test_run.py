import sys

import pytest
from stratvm.errors import StratvmError
from stratvm.run import Result, Runner


def test_detail_keeps_stdout_when_stderr_is_also_set():
    stderr = "The SSH command responded with a non-zero exit status."
    result = Result(1, "sha256sum: FAILED", stderr)

    assert result.detail("failed") == f"sha256sum: FAILED\n{stderr}"


def test_detail_uses_the_fallback_when_both_streams_are_empty():
    assert Result(1, "", "").detail("vagrant failed") == "vagrant failed"


def test_stream_prints_as_the_command_runs(capfd):
    result = Runner().run([sys.executable, "-c", "print('box-download')"], stream=True)

    assert result.code == 0
    assert result.out == ""
    assert result.err == ""
    assert "box-download" in capfd.readouterr().out


def test_check_raises_with_the_command_output():
    with pytest.raises(StratvmError, match="nope"):
        Runner().run(
            [sys.executable, "-c", "import sys; sys.stderr.write('nope'); sys.exit(2)"],
            check=True,
        )
