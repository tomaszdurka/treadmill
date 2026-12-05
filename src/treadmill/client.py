"""Talks to the daemon over its Unix socket; one JSON line each way."""

from __future__ import annotations

import json
import socket
from typing import Any

from . import config


class DaemonNotRunning(Exception):
    pass


class RequestFailed(Exception):
    def __init__(self, message: str, state: dict[str, Any] | None):
        super().__init__(message)
        self.state = state


def request(payload: dict[str, Any], timeout: float = 40.0) -> dict[str, Any]:
    """Send one request and return the daemon's reply (``message`` and ``state``)."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(config.SOCKET_PATH))
            sock.sendall(json.dumps(payload).encode() + b"\n")
            chunks = []
            while not chunks or not chunks[-1].endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        raise DaemonNotRunning(
            "the treadmill daemon is not running. Start it with: treadmill daemon install"
        ) from exc
    except TimeoutError as exc:
        raise RequestFailed("the daemon did not answer in time", None) from exc
    raw = b"".join(chunks)
    if not raw:
        raise RequestFailed("the daemon closed the connection without answering", None)
    reply = json.loads(raw)
    if not reply.get("ok"):
        raise RequestFailed(reply.get("error", "unknown error"), reply.get("state"))
    return reply


def is_running() -> bool:
    try:
        request({"cmd": "ping"}, timeout=2)
    except (DaemonNotRunning, RequestFailed):
        return False
    return True
