#!/usr/bin/env python3
"""Living-room bridge: native wallpaper, idle listen, Samsung TV remote."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from samsung import Remote, app_status, close_app, launch, power_state, tv_is_on, watching
from tv_log import write as tv_write

HOME = Path.home() / ".handsfree-harness"
STATE = HOME / "tv-wall.json"
SOCK = HOME / "control-8885.sock"
SETTINGS = HOME / "app-settings.sock"
PHOTOS = Path.home() / "tvwall" / "photos"
PORT = 8788
ACTIVE_S = 3.0  # hide the photo wall soon after mouse, keys, or a remote command
WALL_IDLE_S = 38.0  # show the wall only after the room has been still this long
HOLD_S = 45.0  # keep the wall down after TV remote / wake activity

remote = Remote()
loop = asyncio.new_event_loop()
hold_until = 0.0
wall_hold_until = 0.0
lock = threading.Lock()
snapshot = {"watching": None, "apps": {}, "ok": False, "power": "on", "at": 0.0}


def write_state(**fields):
    HOME.mkdir(mode=0o700, exist_ok=True)
    cur = {}
    if STATE.exists():
        try:
            cur = json.loads(STATE.read_text())
        except ValueError:
            cur = {}
    cur.update(fields)
    STATE.write_text(json.dumps(cur) + "\n")
    STATE.chmod(0o600)


def read_state() -> dict:
    if not STATE.exists():
        return {"visible": False}
    try:
        return json.loads(STATE.read_text())
    except ValueError:
        return {"visible": False}


def hid_idle() -> float:
    try:
        out = subprocess.check_output(["ioreg", "-c", "IOHIDSystem"], text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return 0.0
    for line in out.splitlines():
        if "HIDIdleTime" in line:
            raw = line.split("=")[-1].strip()
            try:
                return int(raw) / 1_000_000_000
            except ValueError:
                return 0.0
    return 0.0


def handsfree_set(**fields) -> dict:
    if not SETTINGS.exists():
        return {}
    try:
        payload = {"op": "set", **fields}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(4)
            sock.connect(str(SETTINGS))
            sock.sendall((json.dumps(payload) + "\n").encode())
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        data = json.loads(buf.decode() or "{}")
        settings = data.get("settings") if isinstance(data, dict) else None
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError, TimeoutError):
        return {}


def ensure_listening():
    settings = handsfree_settings()
    if settings and not settings.get("live"):
        handsfree_set(live=True)


def handsfree_settings() -> dict:
    if not SETTINGS.exists():
        return {}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.5)
            sock.connect(str(SETTINGS))
            sock.sendall(b'{"op":"get"}\n')
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        data = json.loads(buf.decode() or "{}")
        settings = data.get("settings") if isinstance(data, dict) else None
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError, TimeoutError):
        return {}


def handsfree_busy() -> bool:
    if not SOCK.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.5)
            sock.connect(str(SOCK))
            sock.sendall(b'{"op":"tasks"}\n')
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = sock.recv(1 << 20)
                if not chunk:
                    break
                buf += chunk
        data = json.loads(buf.decode() or "{}")
        tasks = data.get("value") if isinstance(data, dict) else data
        if not isinstance(tasks, list):
            return False
        return any(t.get("outcome") is None for t in tasks if isinstance(t, dict))
    except (OSError, ValueError, TimeoutError):
        return False


def set_wallpaper(visible: bool, reason: str):
    write_state(visible=visible, reason=reason, at=time.time())
    if visible:
        ensure_listening()
        settings = handsfree_settings()
        if settings.get("muted"):
            handsfree_set(muted=False)


def hold(seconds: float = HOLD_S):
    global hold_until, wall_hold_until
    hold_until = max(hold_until, time.time() + seconds)
    wall_hold_until = 0.0


def hold_wall(seconds: float = 120.0):
    global wall_hold_until, hold_until
    wall_hold_until = time.time() + seconds
    hold_until = 0.0


def wake_room(reason: str = "activity"):
    hold(HOLD_S)
    if read_state().get("visible"):
        set_wallpaper(False, reason)


def run(coro, timeout: float = 25):
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=timeout)


def refresh_snapshot():
    power = power_state()
    if power != "on":
        snapshot.update(watching=None, apps={}, ok=True, power=power, at=time.time())
        return None
    apps = {}
    current = None
    ok = True
    for name in ("netflix", "prime", "disney", "youtube", "apple tv"):
        try:
            st = app_status(name, fresh=True)
            apps[name] = st
            if current is None and st.get("visible"):
                current = name
        except RuntimeError as exc:
            ok = False
            apps[name] = {"error": str(exc)}
        time.sleep(0.15)
    snapshot.update(watching=current, apps=apps, ok=ok, power="on", at=time.time())
    return current


def publish_overlay():
    settings = handsfree_settings()
    watching = snapshot.get("watching")
    live = bool(settings.get("live"))
    muted = bool(settings.get("muted"))
    busy = handsfree_busy()
    wanted = bool(read_state().get("overlay_wanted"))
    # HDMI picture (photo wall or Mac apps): small overlay. Native TV apps
    # replace HDMI, so the Mac overlay cannot sit on Netflix/Prime/Disney.
    # Listening stays on; the overlay itself waits for Handsfree.
    show_overlay = watching is None and snapshot.get("power") == "on" and (wanted or busy)
    write_state(
        overlay=show_overlay,
        overlay_wanted=wanted,
        qr=bool(read_state().get("qr")),
        live=live,
        muted=muted,
        watching=watching or "",
        busy=busy,
    )


def status() -> dict:
    settings = handsfree_settings()
    return {
        "wallpaper": read_state(),
        "watching": snapshot.get("watching"),
        "idle_s": round(hid_idle(), 1),
        "handsfree_busy": handsfree_busy(),
        "handsfree_live": bool(settings.get("live")),
        "handsfree_muted": bool(settings.get("muted")),
        "apps": snapshot.get("apps") or {},
        "tv_ok": snapshot.get("ok"),
        "power": snapshot.get("power") or power_state(),
        "photos": len(list(PHOTOS.glob("*.jpg"))) + len(list(PHOTOS.glob("*.png"))),
    }


def idle_loop():
    last_hdmi = 0.0
    last_poll = 0.0
    while True:
        try:
            now = time.time()
            if now - last_poll >= 10:
                show_tv = refresh_snapshot()
                last_poll = now
            else:
                show_tv = snapshot.get("watching")
            if snapshot.get("power") != "on":
                if read_state().get("visible"):
                    set_wallpaper(False, "tv-off")
                if read_state().get("qr"):
                    write_state(qr=False)
                publish_overlay()
                time.sleep(2.0)
                continue
            ensure_listening()
            idle = hid_idle()
            if now < wall_hold_until and not show_tv:
                set_wallpaper(True, "phone")
                publish_overlay()
                time.sleep(2.0)
                continue
            active = now < hold_until or idle < ACTIVE_S
            if show_tv or active:
                if read_state().get("visible"):
                    set_wallpaper(False, "active")
            else:
                if show_tv is None and now - last_hdmi > 20:
                    try:
                        run(remote.hdmi())
                    except Exception:
                        pass
                    last_hdmi = now
                    show_tv = refresh_snapshot()
                    last_poll = time.time()
                if not show_tv and idle >= WALL_IDLE_S:
                    set_wallpaper(True, "idle")
            publish_overlay()
        except Exception as exc:
            write_state(error=str(exc), at=time.time())
        time.sleep(2.0)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _read(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode() or "{}")
        except ValueError:
            return {}

    def _send(self, code: int, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/photos":
            files = sorted(p.name for p in PHOTOS.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
            return self._send(200, files)
        if path in ("/status", "/api/status"):
            return self._send(200, status())
        if path.startswith("/photos/"):
            name = Path(path).name
            target = PHOTOS / name
            if not target.is_file():
                return self._send(404, {"error": "missing photo"})
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read()
        try:
            if path == "/wallpaper":
                visible = bool(body.get("visible"))
                if visible and not tv_is_on():
                    run(remote.power(True), timeout=50)
                with lock:
                    if visible:
                        run(remote.hdmi())
                        hold_wall(120)
                    else:
                        hold(30)
                    set_wallpaper(visible, "manual")
                    refresh_snapshot()
                return self._send(200, status())
            if path == "/open":
                if not tv_is_on():
                    run(remote.power(True), timeout=50)
                hold(30)
                set_wallpaper(False, "open")
                app = str(body.get("app") or "")
                result = launch(app)
                refresh_snapshot()
                return self._send(200, result)
            if path == "/close":
                if not tv_is_on():
                    return self._send(503, {"error": "TV is off"})
                hold()
                app = str(body.get("app") or watching() or "")
                result = close_app(app)
                refresh_snapshot()
                return self._send(200, result)
            if path == "/key":
                key = str(body.get("key") or "")
                if key.lower() in {"power", "poweroff", "poweron", "off", "on"}:
                    want = key.lower() in {"poweron", "on"} or (key.lower() == "power" and not tv_is_on())
                    if key.lower() in {"poweroff", "off"}:
                        want = False
                    result = run(remote.power(want), timeout=50)
                    refresh_snapshot()
                    payload = status()
                    payload.update(result)
                    payload["key"] = "KEY_POWERON" if want else "KEY_POWEROFF"
                    return self._send(200, payload)
                if not tv_is_on():
                    return self._send(503, {"error": "TV is off"})
                hold()
                set_wallpaper(False, "key")
                repeat = int(body.get("repeat") or 1)
                return self._send(200, run(remote.key(key, repeat)))
            if path == "/click":
                if not tv_is_on():
                    return self._send(503, {"error": "TV is off"})
                hold()
                set_wallpaper(False, "click")
                return self._send(200, run(remote.click(body.get("x", 50), body.get("y", 50))))
            if path == "/type":
                if not tv_is_on():
                    return self._send(503, {"error": "TV is off"})
                hold()
                return self._send(200, run(remote.text(str(body.get("text") or ""))))
            if path == "/hdmi":
                if not tv_is_on():
                    return self._send(503, {"error": "TV is off"})
                hold()
                set_wallpaper(False, "hdmi")
                result = run(remote.hdmi())
                refresh_snapshot()
                return self._send(200, result)
            if path == "/power":
                t0 = time.time()
                if "on" in body:
                    want = bool(body.get("on"))
                else:
                    action = str(body.get("action") or "toggle").lower()
                    if action in {"on", "true", "1"}:
                        want = True
                    elif action in {"off", "false", "0"}:
                        want = False
                    else:
                        want = not tv_is_on()
                try:
                    with lock:
                        if want:
                            result = run(remote.power(True), timeout=50)
                            hold(30)
                        else:
                            result = run(remote.power(False), timeout=40)
                            set_wallpaper(False, "tv-off")
                        refresh_snapshot()
                    payload = status()
                    payload.update(result)
                    tv_write(src="bridge", path="/power", want="on" if want else "off",
                             ms=round((time.time() - t0) * 1000), ok=True,
                             power=payload.get("power"), already=bool(result.get("already")))
                    return self._send(200, payload)
                except Exception as exc:
                    tv_write(src="bridge", path="/power", want="on" if want else "off",
                             ms=round((time.time() - t0) * 1000), ok=False, error=str(exc)[:200])
                    raise
            if path == "/home":
                if not tv_is_on():
                    return self._send(503, {"error": "TV is off"})
                hold()
                set_wallpaper(False, "home")
                return self._send(200, run(remote.key("home")))
            if path == "/qr":
                if "visible" in body:
                    want = bool(body.get("visible"))
                else:
                    want = not bool(read_state().get("qr"))
                if want:
                    ensure_listening()
                    set_wallpaper(True, "qr")
                    hold_wall(180)
                write_state(qr=want)
                publish_overlay()
                return self._send(200, status())
            if path == "/overlay":
                if "visible" in body:
                    want = bool(body.get("visible"))
                else:
                    want = not bool(read_state().get("overlay_wanted"))
                write_state(overlay_wanted=want)
                publish_overlay()
                return self._send(200, status())
            if path == "/activity":
                with lock:
                    wake_room("activity")
                return self._send(200, status())
        except Exception as exc:
            return self._send(500, {"error": str(exc)})
        return self._send(404, {"error": "not found"})


def main():
    write_state(visible=False, qr=False, overlay_wanted=False, reason="start", at=time.time())
    ensure_listening()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    threading.Thread(target=idle_loop, daemon=True).start()
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    main()
