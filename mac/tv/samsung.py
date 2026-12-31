"""Samsung Tizen TV control for the living-room UA65TU7000.

App launch uses the TV's local REST API. Keys, typing and clicks use the
paired remote websocket on port 8002.
"""
from __future__ import annotations

import asyncio
import base64
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HOST = "192.168.1.107"
MAC = "70:B1:3D:CC:11:AA"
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
WATCH = ("netflix", "prime", "disney", "youtube", "apple tv", "spotify")
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_S = 12.0
_POWER: tuple[str, float] = ("on", 0.0)
_REST = threading.Lock()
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
    "power": "KEY_POWER",
    "poweroff": "KEY_POWEROFF",
    "poweron": "KEY_POWERON",
    "off": "KEY_POWEROFF",
    "on": "KEY_POWERON",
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
    data.update({"host": HOST, "token": token, "name": "Handsfree", "mac": data.get("mac") or MAC})
    TOKEN_FILE.write_text(json.dumps(data) + "\n")
    TOKEN_FILE.chmod(0o600)


def save_mac(mac: str) -> None:
    mac = str(mac or "").strip()
    if not mac:
        return
    TOKEN_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    data = {}
    if TOKEN_FILE.exists():
        try:
            data = json.loads(TOKEN_FILE.read_text())
        except ValueError:
            data = {}
    data.update({"host": HOST, "mac": mac, "name": data.get("name") or "Handsfree"})
    TOKEN_FILE.write_text(json.dumps(data) + "\n")
    TOKEN_FILE.chmod(0o600)


def tv_mac() -> str:
    if TOKEN_FILE.exists():
        try:
            got = str(json.loads(TOKEN_FILE.read_text()).get("mac") or "").strip()
            if got:
                return got
        except (OSError, ValueError):
            pass
    return MAC


def rest(path: str, method: str = "GET", timeout: float = 15.0):
    req = urllib.request.Request(f"http://{HOST}:8001{path}", method=method)
    try:
        with _REST:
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
    data = rest(f"/api/v2/applications/{ident}", timeout=12.0)
    if not isinstance(data, dict):
        raise RuntimeError(f"no status for {name}")
    _CACHE[ident] = (now, data)
    return data


def device_info(timeout: float = 3.0) -> dict | None:
    try:
        data = rest("/api/v2/", timeout=timeout)
    except RuntimeError:
        return None
    if not isinstance(data, dict):
        return None
    device = data.get("device") if isinstance(data.get("device"), dict) else {}
    mac = str(device.get("wifiMac") or "").strip()
    if mac:
        save_mac(mac)
    return data


def power_state() -> str:
    global _POWER
    data = device_info(timeout=4.0)
    now = time.time()
    if data:
        device = data.get("device") if isinstance(data.get("device"), dict) else {}
        state = str(device.get("PowerState") or "on").strip().lower() or "on"
        _POWER = (state, now)
        return state
    last, at = _POWER
    # A single missed poll is not "off". The TV REST API often stalls for a few seconds.
    if last == "on" and now - at < 8:
        return "on"
    return "off"


def tv_is_on() -> bool:
    return power_state() == "on"


def wake_on_lan(mac: str | None = None) -> str:
    raw = (mac or tv_mac()).replace(":", "").replace("-", "").strip()
    if len(raw) != 12:
        raise RuntimeError(f"bad TV MAC {mac or tv_mac()!r}")
    packet = b"\xff" * 6 + bytes.fromhex(raw) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(1.0)
        for host in ("255.255.255.255", "192.168.1.255", HOST):
            for port in (9, 7):
                sock.sendto(packet, (host, port))
    return raw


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
        rest(f"/api/v2/applications/{ident}", method="POST", timeout=20.0)
    except RuntimeError:
        time.sleep(2.0)
        st = app_status(name, fresh=True)
        if st.get("visible") or st.get("running"):
            return st
        raise
    for _ in range(4):
        time.sleep(1.5)
        st = app_status(name, fresh=True)
        if st.get("visible"):
            return st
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
        # Close the native TV app first. KEY_HDMI alone often leaves Netflix
        # on screen, so the phone had to press Mac / HDMI several times.
        current = watching()
        if current:
            try:
                close_app(current)
            except RuntimeError:
                pass
            await asyncio.sleep(1.0)
        for attempt, key in enumerate(("hdmi1", "hdmi", "hdmi1", "hdmi2")):
            await self.key(key)
            await asyncio.sleep(1.4)
            if watching() is None:
                return {"ok": True, "source": key, "attempt": attempt + 1, "watching": None}
        left = watching()
        return {"ok": left is None, "watching": left}

    async def turn_off(self):
        if not tv_is_on():
            await self.close()
            return {"ok": True, "power": "off", "already": True}
        try:
            await self.key("poweroff")
        except Exception:
            await self.key("power")
        for _ in range(12):
            await asyncio.sleep(0.7)
            if not tv_is_on():
                await self.close()
                return {"ok": True, "power": "off"}
        try:
            await self.key("power")
        except Exception:
            pass
        for _ in range(10):
            await asyncio.sleep(0.7)
            if not tv_is_on():
                await self.close()
                return {"ok": True, "power": "off"}
        await self.close()
        raise RuntimeError("TV did not turn off")

    async def turn_on(self):
        if tv_is_on():
            return {"ok": True, "power": "on", "already": True}
        wake_on_lan()
        try:
            await self.key("poweron")
        except Exception:
            try:
                await self.key("power")
            except Exception:
                await self.close()
        for i in range(24):
            await asyncio.sleep(1.2)
            if tv_is_on():
                return {"ok": True, "power": "on", "wake": "lan"}
            if i in {4, 10, 16}:
                wake_on_lan()
                try:
                    await self.key("poweron")
                except Exception:
                    await self.close()
        raise RuntimeError("TV did not turn on. Check that Power On with Mobile is enabled on the TV.")

    async def power(self, on: bool | None = None):
        want_on = (not tv_is_on()) if on is None else bool(on)
        if want_on:
            return await self.turn_on()
        return await self.turn_off()
