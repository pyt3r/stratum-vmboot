from vmboot.run import Result


def test_detail_keeps_stdout_when_stderr_is_also_set():
    stderr = "The SSH command responded with a non-zero exit status."
    result = Result(1, "sha256sum: FAILED", stderr)
    assert result.detail("failed") == f"sha256sum: FAILED\n{stderr}"


def test_detail_uses_the_fallback_when_both_streams_are_empty():
    assert Result(1, "", "").detail("vagrant failed") == "vagrant failed"
