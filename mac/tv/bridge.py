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

from samsung import Remote, app_status, close_app, launch, watching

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
lock = threading.Lock()
snapshot = {"watching": None, "apps": {}, "ok": False, "at": 0.0}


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


def hold(seconds: float = HOLD_S):
    global hold_until
    hold_until = max(hold_until, time.time() + seconds)


def wake_room(reason: str = "activity"):
    hold(HOLD_S)
    if read_state().get("visible"):
        set_wallpaper(False, reason)


def run(coro):
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=25)


def refresh_snapshot():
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
    snapshot.update(watching=current, apps=apps, ok=ok, at=time.time())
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
    show_overlay = watching is None and (wanted or live or busy)
    write_state(
        overlay=show_overlay,
        overlay_wanted=wanted,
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
            idle = hid_idle()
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
                with lock:
                    if visible:
                        hold(0)
                        run(remote.hdmi())
                    else:
                        hold(30)
                    set_wallpaper(visible, "manual")
                return self._send(200, status())
            if path == "/open":
                hold(30)
                set_wallpaper(False, "open")
                app = str(body.get("app") or "")
                result = launch(app)
                refresh_snapshot()
                return self._send(200, result)
            if path == "/close":
                hold()
                app = str(body.get("app") or watching() or "")
                result = close_app(app)
                refresh_snapshot()
                return self._send(200, result)
            if path == "/key":
                hold()
                set_wallpaper(False, "key")
                key = str(body.get("key") or "")
                repeat = int(body.get("repeat") or 1)
                return self._send(200, run(remote.key(key, repeat)))
            if path == "/click":
                hold()
                set_wallpaper(False, "click")
                return self._send(200, run(remote.click(body.get("x", 50), body.get("y", 50))))
            if path == "/type":
                hold()
                return self._send(200, run(remote.text(str(body.get("text") or ""))))
            if path == "/hdmi":
                hold()
                set_wallpaper(False, "hdmi")
                result = run(remote.hdmi())
                refresh_snapshot()
                return self._send(200, result)
            if path == "/home":
                hold()
                set_wallpaper(False, "home")
                return self._send(200, run(remote.key("home")))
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
    write_state(visible=False, reason="start", at=time.time())
    threading.Thread(target=loop.run_forever, daemon=True).start()
    threading.Thread(target=idle_loop, daemon=True).start()
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    main()
