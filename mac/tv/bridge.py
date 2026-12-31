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
from tv_log import action as tv_action
from tv_log import write as tv_write

HOME = Path.home() / ".handsfree-harness"
STATE = HOME / "tv-wall.json"
SOCK = HOME / "control-8885.sock"
SETTINGS = HOME / "app-settings.sock"
PHOTOS = Path.home() / "tvwall" / "photos"
APP = Path(__file__).resolve().parents[1] / "app" / "build" / "HandsfreeHarness.app"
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
_logged = {"wall": None, "overlay": None, "muted": None, "watching": None, "qr": None}
_prev_watch = None
_app_launch_at = 0.0
_front = ("", 0.0)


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


def mac_front() -> str:
    global _front
    name, at = _front
    now = time.time()
    if name and now - at < 5:
        return name
    try:
        name = subprocess.check_output(
            ["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
            text=True,
            timeout=2,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        name = name or ""
    _front = (name, now)
    return name


def mac_in_use() -> bool:
    return hid_idle() < WALL_IDLE_S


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


def ensure_app():
    global _app_launch_at
    if handsfree_settings():
        return True
    now = time.time()
    if now - _app_launch_at < 30:
        return False
    _app_launch_at = now
    if APP.exists():
        try:
            subprocess.Popen(["open", "-a", str(APP)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            tv_action("bridge", "handsfree-app", start=True)
        except OSError:
            return False
    return False


def ensure_listening():
    ensure_app()
    settings = handsfree_settings()
    if settings and not settings.get("live"):
        handsfree_set(live=True)
        tv_action("bridge", "live", on=True, reason="ensure")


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


def handsfree_recent(seconds: float) -> bool:
    folder = HOME / "live"
    try:
        files = list(folder.glob("*.jsonl"))
        if not files:
            return False
        newest = max(files, key=lambda p: p.stat().st_mtime)
        return time.time() - newest.stat().st_mtime < seconds
    except OSError:
        return False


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
    prev = read_state()
    write_state(visible=visible, reason=reason, at=time.time())
    if visible:
        ensure_listening()
    key = (bool(visible), reason)
    if _logged["wall"] != key or bool(prev.get("visible")) != bool(visible):
        _logged["wall"] = key
        tv_action("bridge", "wallpaper", visible=bool(visible), reason=reason,
                  muted=bool(handsfree_settings().get("muted")))


def mute_handsfree(reason: str, app: str = ""):
    settings = handsfree_settings()
    if not settings or settings.get("muted"):
        return
    handsfree_set(muted=True)
    tv_action("bridge", "mute", muted=True, reason=reason, app=app)


def sync_watch_mute(show_tv):
    global _prev_watch
    if show_tv and show_tv != _prev_watch:
        mute_handsfree("watching", str(show_tv))
    _prev_watch = show_tv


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
    for name in ("netflix", "prime", "disney", "youtube", "apple tv", "spotify"):
        try:
            st = app_status(name, fresh=True)
            apps[name] = st
            if current is None and st.get("visible"):
                current = name
        except RuntimeError as exc:
            ok = False
            apps[name] = {"error": str(exc)}
        time.sleep(0.15)
    if not ok and current is None:
        current = snapshot.get("watching")
    snapshot.update(watching=current, apps=apps, ok=ok, power="on", at=time.time())
    return current


def publish_overlay():
    settings = handsfree_settings()
    watching = snapshot.get("watching")
    live = bool(settings.get("live"))
    muted = bool(settings.get("muted"))
    busy = handsfree_busy()
    wanted = bool(read_state().get("overlay_wanted"))
    using = watching or ("mac" if mac_in_use() else ("wallpaper" if read_state().get("visible") else "hdmi"))
    # HDMI picture: overlay stays up. Native TV apps replace HDMI, so the
    # Mac overlay cannot sit on Netflix/Prime/Disney. Phone start is not needed.
    show_overlay = watching is None and snapshot.get("power") == "on" and wanted
    qr = bool(read_state().get("qr"))
    write_state(
        overlay=show_overlay,
        overlay_wanted=wanted,
        qr=qr,
        live=live,
        muted=muted,
        watching=watching or "",
        using=using,
        mac_front=mac_front(),
        mac_idle_s=round(hid_idle(), 1),
        busy=busy,
    )
    now = (show_overlay, muted, watching or "", qr, using)
    if _logged["overlay"] != now:
        _logged["overlay"] = now
        tv_action("bridge", "state", overlay=show_overlay, muted=muted,
                  watching=watching or "", using=using, qr=qr, live=live, busy=busy)


def status() -> dict:
    settings = handsfree_settings()
    return {
        "wallpaper": read_state(),
        "watching": snapshot.get("watching"),
        "using": read_state().get("using") or "",
        "idle_s": round(hid_idle(), 1),
        "mac_front": mac_front(),
        "mac_in_use": mac_in_use(),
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
            talking = handsfree_busy() or handsfree_recent(WALL_IDLE_S)
            mac_busy = idle < WALL_IDLE_S
            sync_watch_mute(show_tv)
            if now < wall_hold_until and not show_tv:
                set_wallpaper(True, "phone")
                publish_overlay()
                time.sleep(2.0)
                continue
            active = now < hold_until or idle < ACTIVE_S or talking or mac_busy
            if show_tv or active:
                if read_state().get("visible"):
                    reason = "watching" if show_tv else ("handsfree" if talking and idle >= ACTIVE_S else "mac")
                    set_wallpaper(False, reason)
            else:
                if show_tv is None and snapshot.get("ok") and now - last_hdmi > 20:
                    try:
                        run(remote.hdmi())
                    except Exception:
                        pass
                    last_hdmi = now
                    show_tv = refresh_snapshot()
                    last_poll = time.time()
                    sync_watch_mute(show_tv)
                if not show_tv and idle >= WALL_IDLE_S and not talking and not mac_busy:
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
                tv_action("bridge", "wallpaper", visible=visible, reason="manual")
                return self._send(200, status())
            if path == "/open":
                if not tv_is_on():
                    run(remote.power(True), timeout=50)
                hold(30)
                set_wallpaper(False, "open")
                app = str(body.get("app") or "")
                result = launch(app)
                refresh_snapshot()
                mute_handsfree("open", app)
                tv_action("bridge", "open", app=app, visible=bool(result.get("visible")),
                          running=bool(result.get("running")))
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
                result = run(remote.key(key, repeat))
                tv_action("bridge", "key", key=key, repeat=repeat)
                return self._send(200, result)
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
                tv_action("bridge", "hdmi")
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
                tv_action("bridge", "qr", visible=want)
                return self._send(200, status())
            if path == "/overlay":
                if "visible" in body:
                    want = bool(body.get("visible"))
                else:
                    want = not bool(read_state().get("overlay_wanted"))
                write_state(overlay_wanted=want)
                publish_overlay()
                tv_action("bridge", "overlay", visible=want)
                return self._send(200, status())
            if path == "/activity":
                with lock:
                    wake_room("activity")
                return self._send(200, status())
        except Exception as exc:
            return self._send(500, {"error": str(exc)})
        return self._send(404, {"error": "not found"})


def main():
    write_state(visible=False, qr=False, overlay_wanted=True, reason="start", at=time.time())
    ensure_listening()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    threading.Thread(target=idle_loop, daemon=True).start()
    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)
    main()
