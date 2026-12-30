"""Run one guest command for a Komodo action.

systemd starts one handler per connection with the socket on stdin and stdout.
The client posts its arguments as NUL-terminated strings. The reply is one line
per output line, "|<output>", followed by "=<exit code>".
"""

import sys

from stratvm.guest.launch import LAUNCHER
from stratvm.run import Runner

SOCKET = "/run/stratvm/guest.sock"
MAX_REQUEST = 64 * 1024
REFUSED = 2

SOCKET_UNIT = f"""[Unit]
Description=stratvm guest socket for Komodo actions
# Docker bind-mounts the socket directory, so it has to exist first.
Before=docker.service

[Socket]
ListenStream={SOCKET}
Accept=yes
SocketMode=0600
DirectoryMode=0700
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
"""

SERVICE_UNIT = f"""[Unit]
Description=stratvm guest command for a Komodo action
CollectMode=inactive-or-failed

[Service]
ExecStart={LAUNCHER} internal bridge
StandardInput=socket
StandardOutput=socket
StandardError=journal
"""


def read_request(stream):
    """The arguments in one HTTP request. Raises ValueError for anything else."""
    line = stream.readline(MAX_REQUEST)
    if not line.startswith(b"POST "):
        raise ValueError("Expected a POST request.")
    length = None
    while True:
        line = stream.readline(MAX_REQUEST)
        if not line:
            raise ValueError("The request ended early.")
        if line in (b"\r\n", b"\n"):
            break
        name, _sep, value = line.decode("latin-1").partition(":")
        if name.strip().lower() == "content-length":
            length = int(value.strip())
    if length is None or not 0 <= length <= MAX_REQUEST:
        raise ValueError("The request has no usable Content-Length.")
    body = stream.read(length)
    if len(body) != length:
        raise ValueError("The request ended early.")
    if not body:
        return []
    if not body.endswith(b"\0"):
        raise ValueError("Each argument must end with NUL.")
    return body[:-1].decode().split("\0")


def serve(reader, writer, runner=None, command=(LAUNCHER,)):
    """Answer one request. Returns 0 once a reply is sent."""
    connected = True

    def send(data):
        nonlocal connected
        if not connected:
            return
        try:
            writer.write(data)
            writer.flush()
        except OSError:
            # Let a started command finish after the caller goes away.
            connected = False

    def emit(line):
        send(b"|" + line)

    try:
        args = read_request(reader)
    except ValueError as exc:
        send(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
        print(f"Refused a bridge request. {exc}", file=sys.stderr)
        return 1
    send(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n")
    if len(args) < 2 or args[0] != "guest":
        emit(b"Only stratvm guest commands run through this socket.\n")
        code = REFUSED
    else:
        try:
            code = (runner or Runner()).lines([*command, *args], emit)
        except OSError as exc:
            emit(f"{exc}\n".encode())
            code = 1
    send(f"={code}\n".encode())
    return 0


def serve_stdio():
    return serve(sys.stdin.buffer, sys.stdout.buffer)
