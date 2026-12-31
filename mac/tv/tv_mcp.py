#!/usr/bin/env python3
"""MCP server so Hermes can control the living-room TV over the LAN remote."""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://192.168.1.113:8792"

TOOLS = [
    {
        "name": "tv_status",
        "description": "Read living-room TV power, current TV app, Mac use, photo wall, and overlay.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "tv_photos",
        "description": "List photos currently on the living-room photo wall.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "tv_power",
        "description": "Turn the Samsung TV on or off.",
        "inputSchema": {
            "type": "object",
            "properties": {"state": {"type": "string", "description": "on or off"}},
            "required": ["state"],
        },
    },
    {
        "name": "tv_open",
        "description": "Open a native Samsung TV app: netflix, prime, disney, youtube, apple tv, or spotify.",
        "inputSchema": {
            "type": "object",
            "properties": {"app": {"type": "string"}},
            "required": ["app"],
        },
    },
    {
        "name": "tv_press",
        "description": "Press a TV remote key such as up, down, left, right, enter, return, exit, home, play, pause.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "repeat": {"type": "integer"},
            },
            "required": ["key"],
        },
    },
    {
        "name": "tv_click",
        "description": "Click the TV screen. x and y are percentages from 0 to 100.",
        "inputSchema": {
            "type": "object",
            "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
        },
    },
    {
        "name": "tv_type",
        "description": "Type text into the current TV app, for search.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "tv_hdmi",
        "description": "Switch the Samsung TV back to the Mac mini HDMI picture.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "tv_wallpaper",
        "description": "Show or hide the idle photo wall.",
        "inputSchema": {
            "type": "object",
            "properties": {"state": {"type": "string", "description": "show or hide"}},
            "required": ["state"],
        },
    },
    {
        "name": "tv_overlay",
        "description": "Show, hide, or toggle the Handsfree overlay on the TV.",
        "inputSchema": {
            "type": "object",
            "properties": {"state": {"type": "string", "description": "show, hide, or toggle"}},
        },
    },
]


def call(path: str, payload: dict | None = None, timeout: float = 55.0):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"error": body or str(exc)}
        raise RuntimeError(parsed.get("error") or str(exc)) from None
    except OSError as exc:
        raise RuntimeError(
            "Living-room Mac remote is not reachable. The bot must be on the same Wi-Fi as 192.168.1.113."
        ) from exc


def run_tool(name: str, args: dict):
    if name == "tv_status":
        return call("/v1/tv")
    if name == "tv_photos":
        return call("/v1/tv/photos")
    if name == "tv_power":
        state = str(args.get("state") or "").lower()
        if state not in {"on", "off"}:
            raise RuntimeError("state must be on or off")
        return call("/v1/tv/power", {"on": state == "on"})
    if name == "tv_open":
        return call("/v1/tv/open", {"app": str(args.get("app") or "")})
    if name == "tv_press":
        return call("/v1/tv/key", {"key": str(args.get("key") or ""), "repeat": int(args.get("repeat") or 1)})
    if name == "tv_click":
        return call("/v1/tv/click", {"x": args.get("x", 50), "y": args.get("y", 50)})
    if name == "tv_type":
        return call("/v1/tv/type", {"text": str(args.get("text") or "")})
    if name == "tv_hdmi":
        return call("/v1/tv/hdmi", {})
    if name == "tv_wallpaper":
        state = str(args.get("state") or "").lower()
        return call("/v1/tv/wallpaper", {"visible": state in {"show", "on", "1", "true"}})
    if name == "tv_overlay":
        state = str(args.get("state") or "toggle").lower()
        if state in {"toggle", ""}:
            return call("/v1/tv/overlay", {})
        return call("/v1/tv/overlay", {"visible": state in {"show", "on", "1", "true"}})
    raise RuntimeError(f"unknown tool {name}")


def reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        out["error"] = {"code": -32000, "message": str(error)}
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


def main():
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        method = msg.get("method")
        msg_id = msg.get("id")
        if method == "initialize":
            reply(
                msg_id,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "living-room-tv", "version": "1.0"},
                },
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            reply(msg_id, {"tools": TOOLS})
        elif method == "tools/call":
            params = msg.get("params") or {}
            try:
                result = run_tool(str(params.get("name") or ""), params.get("arguments") or {})
                reply(msg_id, {"content": [{"type": "text", "text": json.dumps(result)}]})
            except Exception as exc:
                reply(msg_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        elif method == "ping":
            reply(msg_id, {})
        elif msg_id is not None:
            reply(msg_id, error=f"unknown method {method}")


if __name__ == "__main__":
    main()
