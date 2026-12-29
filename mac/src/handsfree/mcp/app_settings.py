"""Talk to the Mac Handsfree app's settings socket.

The app owns mode, Drive consent and the other Settings switches. MCP reads
and writes them here so a phone or another client updates the same values
the Mac app shows.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path

SOCK = Path.home() / ".handsfree-harness" / "app-settings.sock"
FIELDS = (
    "mode",
    "drive_consent",
    "confirm_risky",
    "countdown",
    "speed",
    "live",
    "muted",
    "show_bar",
    "drawing",
)


def call(op: str, **fields) -> dict:
    if not SOCK.exists():
        raise ValueError("Handsfree app is not running on this Mac")
    payload = {"op": op}
    for key in FIELDS:
        if key in fields and fields[key] is not None:
            payload[key] = fields[key]
    raw = json.dumps(payload).encode() + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(8)
        sock.connect(str(SOCK))
        sock.sendall(raw)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    if not buf:
        raise ValueError("Handsfree app did not answer")
    reply = json.loads(buf)
    if "error" in reply:
        raise ValueError(str(reply["error"]))
    settings = reply.get("settings")
    if not isinstance(settings, dict):
        raise ValueError("Handsfree app returned no settings")
    return settings
