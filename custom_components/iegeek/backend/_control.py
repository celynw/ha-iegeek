"""The local router's newline-delimited Unix socket transport."""

import json
import socket


def unix_request(path, command, timeout):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(str(path))
        client.sendall((json.dumps(command) + "\n").encode())
        with client.makefile("rb") as response:
            line = response.readline(65_537)
    if not line:
        raise ConnectionError("Router disconnected before replying")
    if len(line) > 65_536 or not line.endswith(b"\n"):
        raise ValueError("Incomplete or oversized router reply")
    return json.loads(line)
