"""Samsung Tizen TV control for the living-room UA65TU7000.

App launch uses the TV's local REST API. Keys, typing and clicks use the
paired remote websocket on port 8002.
"""
from __future__ import annotations

import asyncio
import base64
import json
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path

HOST = "192.168.1.107"
NAME = base64.b64encode(b"Handsfree").decode()
TOKEN_FILE = Path.home() / ".handsfree-harness" / "tv.json"
APPS = {
    "netflix": "3201907018807",
    "prime": "3201910019365",
    "prime video": "3201910019365",
    "amazon": "3201910019365",
    "amazon prime": "3201910019365",
    "disney": "3201901017640",
    "disney+": "3201901017640",
    "disney plus": "3201901017640",
    "youtube": "111299001912",
    "apple tv": "3201807016597",
    "appletv": "3201807016597",
    "spotify": "3201606009684",
}
WATCH = ("netflix", "prime", "disney", "youtube", "apple tv")
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_S = 12.0
KEYS = {
    "up": "KEY_UP",
    "down": "KEY_DOWN",
    "left": "KEY_LEFT",
    "right": "KEY_RIGHT",
    "enter": "KEY_ENTER",
    "select": "KEY_ENTER",
    "ok": "KEY_ENTER",
    "back": "KEY_RETURN",
    "return": "KEY_RETURN",
    "home": "KEY_HOME",
    "menu": "KEY_MENU",
    "exit": "KEY_EXIT",
    "play": "KEY_PLAY",
    "pause": "KEY_PAUSE",
    "playpause": "KEY_PLAYPAUSE",
    "stop": "KEY_STOP",
    "rewind": "KEY_REWIND",
    "forward": "KEY_FF",
    "fastforward": "KEY_FF",
    "volup": "KEY_VOLUP",
    "volumeup": "KEY_VOLUP",
    "voldown": "KEY_VOLDOWN",
    "volumedown": "KEY_VOLDOWN",
    "mute": "KEY_MUTE",
    "hdmi": "KEY_HDMI",
    "hdmi1": "KEY_HDMI1",
    "hdmi2": "KEY_HDMI2",
    "source": "KEY_SOURCE",
    "tv": "KEY_TV",
    "search": "KEY_SEARCH",
}


def _token() -> str:
    if TOKEN_FILE.exists():
        try:
            return str(json.loads(TOKEN_FILE.read_text()).get("token") or "")
        except (OSError, ValueError):
            return ""
    return ""


def save_token(token: str) -> None:
    TOKEN_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    data = {}
    if TOKEN_FILE.exists():
        try:
            data = json.loads(TOKEN_FILE.read_text())
        except ValueError:
            data = {}
    data.update({"host": HOST, "token": token, "name": "Handsfree"})
    TOKEN_FILE.write_text(json.dumps(data) + "\n")
    TOKEN_FILE.chmod(0o600)


def rest(path: str, method: str = "GET", timeout: float = 8.0):
    req = urllib.request.Request(f"http://{HOST}:8001{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"TV {method} {path} failed: {exc.code} {body[:200]}") from None
    except OSError as exc:
        raise RuntimeError(f"TV is not reachable: {exc}") from None
    if not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return body


def app_id(name: str) -> str:
    key = " ".join(str(name).lower().replace("+", " plus").split())
    if key in APPS:
        return APPS[key]
    for spoken, ident in APPS.items():
        if spoken in key or key in spoken:
            return ident
    raise RuntimeError(f"unknown TV app {name!r}. Use netflix, prime, disney, youtube or apple tv")


def app_status(name: str, fresh: bool = False) -> dict:
    ident = app_id(name)
    now = time.time()
    hit = _CACHE.get(ident)
    if not fresh and hit and now - hit[0] < _CACHE_S:
        return hit[1]
    data = rest(f"/api/v2/applications/{ident}", timeout=4.0)
    if not isinstance(data, dict):
        raise RuntimeError(f"no status for {name}")
    _CACHE[ident] = (now, data)
    return data


def watching() -> str | None:
    for name in WATCH:
        try:
            if app_status(name).get("visible"):
                return name
        except RuntimeError:
            continue
    return None


def launch(name: str) -> dict:
    ident = app_id(name)
    try:
        rest(f"/api/v2/applications/{ident}", method="POST", timeout=12.0)
    except RuntimeError:
        time.sleep(2.0)
        st = app_status(name, fresh=True)
        if st.get("visible") or st.get("running"):
            return st
        raise
    time.sleep(1.5)
    return app_status(name, fresh=True)


def close_app(name: str) -> dict:
    ident = app_id(name)
    rest(f"/api/v2/applications/{ident}", method="DELETE")
    time.sleep(0.6)
    return app_status(name, fresh=True)


class Remote:
    def __init__(self):
        self._ws = None
        self._lock = asyncio.Lock()

    async def close(self):
        if self._ws is not None:
            await self._ws.close()
            self._ws = None

    async def _connect(self):
        import websockets

        token = _token()
        ctx = ssl._create_unverified_context()
        url = f"wss://{HOST}:8002/api/v2/channels/samsung.remote.control?name={NAME}"
        if token:
            url += f"&token={token}"
        ws = await websockets.connect(url, ssl=ctx, open_timeout=8, max_size=2**23)
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        event = hello.get("event")
        if event == "ms.channel.unauthorized":
            await ws.close()
            raise RuntimeError("TV denied the remote. On the TV, allow Handsfree under Device Connection Manager.")
        if event != "ms.channel.connect":
            await ws.close()
            raise RuntimeError(f"TV remote handshake failed: {hello}")
        got = ((hello.get("data") or {}) if isinstance(hello.get("data"), dict) else {}).get("token")
        if got:
            save_token(str(got))
        self._ws = ws

    async def _send(self, payload: dict):
        async with self._lock:
            if self._ws is None:
                await self._connect()
            try:
                await self._ws.send(json.dumps(payload))
            except Exception:
                await self.close()
                await self._connect()
                await self._ws.send(json.dumps(payload))

    async def key(self, name: str, repeat: int = 1):
        code = KEYS.get(name.lower().replace(" ", "").replace("_", ""), name if name.startswith("KEY_") else "")
        if not code:
            raise RuntimeError(f"unknown key {name!r}")
        for _ in range(max(1, int(repeat))):
            await self._send(
                {
                    "method": "ms.remote.control",
                    "params": {
                        "Cmd": "Click",
                        "DataOfCmd": code,
                        "Option": "false",
                        "TypeOfRemote": "SendRemoteKey",
                    },
                }
            )
            await asyncio.sleep(0.18)
        return {"ok": True, "key": code, "repeat": max(1, int(repeat))}

    async def text(self, value: str):
        await self._send(
            {
                "method": "ms.channel.emit",
                "params": {"event": "custom.remote.textReceived", "to": "broadcast", "data": str(value)},
            }
        )
        await self._send(
            {
                "method": "ms.remote.control",
                "params": {
                    "Cmd": "SendInputString",
                    "DataOfCmd": str(value),
                    "Option": "false",
                    "TypeOfRemote": "SendInputString",
                },
            }
        )
        return {"ok": True, "typed": value}

    async def click(self, x: float, y: float):
        # Percent of the 4K panel. The touchpad reports absolute-ish positions.
        px = int(max(0, min(100, float(x))) / 100 * 3840)
        py = int(max(0, min(100, float(y))) / 100 * 2160)
        stamp = str(int(time.time() * 1000))
        await self._send(
            {
                "method": "ms.remote.control",
                "params": {
                    "Cmd": "Move",
                    "Position": {"x": px, "y": py, "Time": stamp},
                    "TypeOfRemote": "ProcessMouseDevice",
                },
            }
        )
        await asyncio.sleep(0.08)
        await self._send(
            {
                "method": "ms.remote.control",
                "params": {"Cmd": "LeftClick", "TypeOfRemote": "ProcessMouseDevice"},
            }
        )
        return {"ok": True, "x": x, "y": y, "px": px, "py": py}

    async def hdmi(self):
        # Mac mini is the HDMI picture. KEY_HDMI1 is the usual first try;
        # KEY_HDMI brings up the last HDMI source on this model.
        for key in ("hdmi1", "hdmi", "hdmi2"):
            await self.key(key)
            for _ in range(6):
                await asyncio.sleep(0.5)
                if watching() is None:
                    return {"ok": True, "source": key, "watching": None}
        return {"ok": watching() is None, "watching": watching()}
