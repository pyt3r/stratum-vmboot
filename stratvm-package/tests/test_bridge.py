import io
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

import pytest
from stratvm.assets import asset_path
from stratvm.guest import bridge
from stratvm.run import Runner

FAKE = (
    sys.executable,
    "-c",
    "import sys; print(' '.join(repr(a) for a in sys.argv[1:])); "
    "print('=0', file=sys.stderr); sys.stdout.write('tail'); "
    "sys.exit(int(sys.argv[2]) if sys.argv[2].isdigit() else 0)",
)


def request(*args):
    body = b"".join(arg.encode() + b"\0" for arg in args)
    return b"POST /run HTTP/1.1\r\nHost: stratvm\r\nContent-Length: %d\r\n\r\n%b" % (
        len(body),
        body,
    )


def serve(raw, **kwargs):
    out = io.BytesIO()
    code = bridge.serve(io.BytesIO(raw), out, **{"command": FAKE, **kwargs})
    head, _sep, body = out.getvalue().decode().partition("\r\n\r\n")
    return code, head, body.splitlines()


@pytest.mark.parametrize("code", [0, 1, 42], ids=["ok", "error", "custom"])
def test_bridge_streams_output_and_returns_the_exit_code(code):
    status, head, lines = serve(request("guest", str(code)))

    assert status == 0 and head.startswith("HTTP/1.1 200")
    assert sorted(lines[:-1]) == sorted([f"|'guest' '{code}'", "|=0", "|tail"])
    assert lines[-1] == f"={code}"


@pytest.mark.parametrize(
    "args",
    [(), ("guest",), ("host", "delete", "x"), ("internal", "http"), ("--help",)],
    ids=["empty", "guest-only", "host", "internal", "help"],
)
def test_bridge_refuses_other_commands(args):
    class Never:
        def lines(self, *_args):
            raise AssertionError("ran a refused command")

    _status, _head, lines = serve(request(*args), runner=Never())

    assert lines == ["|Only stratvm guest commands run through this socket.", "=2"]


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"GET / HTTP/1.1\r\n\r\n",
        b"POST / HTTP/1.1\r\n",
        b"POST / HTTP/1.1\r\n\r\n",
        b"POST / HTTP/1.1\r\nContent-Length: 999999\r\n\r\n",
        b"POST / HTTP/1.1\r\nContent-Length: 5\r\n\r\nab",
        b"POST / HTTP/1.1\r\nContent-Length: 2\r\n\r\nab",
        b"POST / HTTP/1.1\r\nContent-Length: 2\r\n\r\n\xff\0",
    ],
    ids=[
        "empty",
        "get",
        "no-headers-end",
        "no-length",
        "too-large",
        "short-body",
        "missing-nul",
        "invalid-utf8",
    ],
)
def test_bridge_rejects_malformed_requests(raw):
    status, head, _lines = serve(raw)

    assert status == 1 and head.startswith("HTTP/1.1 400")


def test_bridge_reports_a_missing_launcher():
    _status, _head, lines = serve(request("guest", "x"), command=("/nonexistent/stratvm",))

    assert lines[-1] == "=1"


def test_bridge_finishes_after_the_caller_leaves():
    class Gone:
        def write(self, _data):
            raise BrokenPipeError

    done = []

    class Fake:
        def lines(self, _args, emit):
            emit(b"one\n")
            done.append(True)
            return 0

    assert bridge.serve(io.BytesIO(request("guest", "x")), Gone(), runner=Fake()) == 0
    assert done


def test_runner_reports_signals_like_a_shell():
    assert Runner().lines(["sh", "-c", "kill -TERM $$"], lambda _line: None) == 143


def test_units_accept_one_connection_each():
    assert "ListenStream=/run/stratvm/guest.sock" in bridge.SOCKET_UNIT
    assert "Accept=yes" in bridge.SOCKET_UNIT and "SocketMode=0600" in bridge.SOCKET_UNIT
    assert "internal bridge" in bridge.SERVICE_UNIT


def client(path, *args):
    return subprocess.run(
        ["bash", str(asset_path("bundle", "client")), *args],
        env={**os.environ, "STRATVM_SOCKET": path},
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.skipif(not shutil.which("curl"), reason="needs curl")
def test_client_round_trip_over_a_unix_socket():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = f"{tmp}/s"
        missing = client(path, "guest", "pull-images")
        assert missing.returncode == 1 and "no exit code" in missing.stderr
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(path)
            server.listen()

            def answer():
                for _ in range(3):
                    conn, _addr = server.accept()
                    with conn, conn.makefile("rb") as reader, conn.makefile("wb") as writer:
                        bridge.serve(reader, writer, command=FAKE)

            thread = threading.Thread(target=answer, daemon=True)
            thread.start()
            ok = client(path, "guest", "relay", "two words", "")
            assert ok.returncode == 0, ok.stderr
            assert "'guest' 'relay' 'two words' ''\n" in ok.stdout
            assert "=0\n" in ok.stdout
            assert client(path, "guest", "5").returncode == 5
            assert client(path).returncode == 2
            thread.join(5)
