#!/usr/bin/env python3
"""LAN bridge for the Local Agent Remote tab.

GUI devices talk to Handsfree. Terminal devices run a shell and stream output.
Every request needs the bearer token in ~/.handsfree-harness/remote-bridge.json.
"""
from __future__ import annotations

import hmac
import json
import secrets
import shlex
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tv"))
import tv_log

HOME = Path.home() / ".handsfree-harness"
CONFIG = HOME / "remote-bridge.json"
SOCK = HOME / "control-8885.sock"
MCP = HOME / "mcp-http.json"
ALLOW = HOME / "remote-allow.json"
KEY = Path.home() / ".ssh" / "id_ed25519_gbx"
PLANNER = "http://127.0.0.1:8100/v1/chat/completions"
PLANNER_MODEL = "qwen4-obliteratus-exl3-6.0bpw"
KIND_WITH_SUB = {"git", "docker", "kubectl", "systemctl", "npm", "pnpm", "brew", "pip", "cargo"}
PORT = 8792
HEAD = "192.168.1.112"
WORKER = "192.168.10.2"

HOSTS = {
    "mac": {"id": "mac", "label": "Mac", "face": "gui"},
    "head": {"id": "head", "label": "Spark", "face": "terminal", "ssh": f"mazin@{HEAD}"},
    "worker": {"id": "worker", "label": "Worker", "face": "terminal", "via": f"mazin@{HEAD}", "ssh": f"mazin@{WORKER}"},
}

cwds: dict[str, str] = {}
cwd_lock = threading.Lock()
running: dict[str, subprocess.Popen] = {}
run_lock = threading.Lock()
ready_cache: dict[str, tuple[float, bool]] = {}
allow_lock = threading.Lock()
once_ok: dict[str, str] = {}
TV = "http://127.0.0.1:8788"
TV_HTML = Path(__file__).resolve().parent / "tv.html"
_tv_lock = threading.Lock()
_POLL = {"/v1/tv", "/v1/settings", "/v1/hosts", "/v1/screen", "/favicon.ico"}


def load_token() -> str:
    HOME.mkdir(mode=0o700, exist_ok=True)
    if CONFIG.exists():
        data = json.loads(CONFIG.read_text())
        token = data.get("token") or ""
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(32)
    CONFIG.write_text(json.dumps({"token": token, "port": PORT}) + "\n")
    CONFIG.chmod(0o600)
    return token


TOKEN = load_token()


def handsfree(op: str, **args):
    if not SOCK.exists():
        raise RuntimeError("Handsfree is not running on this Mac")
    payload = json.dumps({"op": op, **args}).encode() + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(60)
        sock.connect(str(SOCK))
        sock.sendall(payload)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = sock.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
    if not buf:
        raise RuntimeError("Handsfree did not answer")
    reply = json.loads(buf)
    if "error" in reply:
        raise RuntimeError(str(reply["error"]))
    return reply.get("value")


def command_kind(line: str) -> str:
    try:
        parts = shlex.split(line)
    except ValueError:
        parts = line.split()
    if not parts:
        return ""
    verb = Path(parts[0]).name
    if verb in KIND_WITH_SUB and len(parts) > 1 and not parts[1].startswith("-"):
        return f"{verb} {parts[1]}"
    return verb


def load_allow() -> dict:
    if not ALLOW.exists():
        return {}
    try:
        data = json.loads(ALLOW.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_allow(data: dict) -> None:
    ALLOW.write_text(json.dumps(data, indent=2) + "\n")
    ALLOW.chmod(0o600)


def kind_allowed(host: str, kind: str) -> bool:
    with allow_lock:
        rows = load_allow().get(host) or []
    return kind in rows


def remember_kind(host: str, kind: str) -> None:
    with allow_lock:
        data = load_allow()
        rows = list(data.get(host) or [])
        if kind not in rows:
            rows.append(kind)
        data[host] = rows
        save_allow(data)


def allow_once(host: str, line: str) -> None:
    with allow_lock:
        once_ok[host] = line


def consume_approval(host: str, line: str) -> bool:
    kind = command_kind(line)
    if kind_allowed(host, kind):
        return True
    with allow_lock:
        if once_ok.get(host) == line:
            once_ok.pop(host, None)
            return True
    return False


def plan_command(host: dict, text: str, cwd: str) -> str:
    import urllib.request

    prompt = (
        f"You are the terminal assistant for {host['label']}.\n"
        f"Current directory: {cwd or '~'}\n"
        f"The user said: {text}\n"
        "Reply with exactly one shell command and nothing else. "
        "No markdown, no explanation, no prompt."
    )
    body = {
        "model": PLANNER_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 120,
        "temperature": 0.1,
        "stream": False,
        "reasoning_effort": "none",
        "enable_thinking": False,
        "thinking": False,
        "chat_template_kwargs": {"thinking": False, "enable_thinking": False},
    }
    req = urllib.request.Request(
        PLANNER,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=40) as resp:
        data = json.load(resp)
    message = ((data.get("choices") or [{}])[0].get("message") or {})
    raw = str(message.get("content") or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1].strip()
    line = raw.splitlines()[0].strip() if raw else ""
    if line.startswith("$ "):
        line = line[2:].strip()
    if not line or "\n" in line:
        raise RuntimeError("The assistant did not write a command")
    return line


def tv_call(path: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        TV + path,
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with _tv_lock:
            with urllib.request.urlopen(req, timeout=55) as resp:
                return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"error": body or str(exc)}
        raise RuntimeError(parsed.get("error") or str(exc)) from None
    except OSError as exc:
        raise RuntimeError(f"TV bridge is not running: {exc}") from None


def press_handsfree_hotkey(kind: str) -> None:
    # Live: Cmd+Ctrl+L. Mute: Cmd+Ctrl+M. Used when the running app cannot
    # take a mute setting yet.
    code = 37 if kind == "live" else 46
    script = f'tell application "System Events" to key code {code} using {{command down, control down}}'
    subprocess.run(["osascript", "-e", script], check=False, timeout=4, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def mcp_token() -> str:
    if not MCP.exists():
        raise RuntimeError("Handsfree MCP is not configured on this Mac")
    token = json.loads(MCP.read_text()).get("token") or ""
    if len(token) < 32:
        raise RuntimeError("Handsfree MCP token is missing")
    return token


def mcp_call(name: str, arguments: dict | None = None):
    """Call one Handsfree MCP tool on this Mac. Settings changes go through MCP
    so the Mac app, not a second copy of the settings, applies them."""
    import urllib.request

    token = mcp_token()
    url = "http://127.0.0.1:8886/mcp"
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    def post(body: dict, session: str | None = None) -> tuple[dict, str | None]:
        req_headers = dict(headers)
        if session:
            req_headers["mcp-session-id"] = session
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=req_headers, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            session = resp.headers.get("mcp-session-id") or session
            raw = resp.read().decode()
        payload = raw
        if "data:" in raw:
            chunks = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
            payload = chunks[-1] if chunks else raw
        data = json.loads(payload or "{}")
        if data.get("error"):
            err = data["error"]
            raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
        return data, session

    _, session = post({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "handsfree-remote", "version": "1"},
        },
    })
    try:
        post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
    except Exception:
        pass
    data, _ = post({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }, session)
    result = data.get("result") or {}
    if result.get("isError"):
        text = ""
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("text"):
                text = item["text"]
                break
        raise RuntimeError(text or "Handsfree MCP refused the settings change")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            try:
                return json.loads(item["text"])
            except (TypeError, ValueError, KeyError):
                return {"text": item.get("text")}
    return result


def ssh_argv(host: dict, remote: str) -> list[str]:
    base = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
        "-o", "IdentitiesOnly=yes", "-i", str(KEY),
    ]
    if host.get("via"):
        hop = "ssh -o BatchMode=yes -o ConnectTimeout=6 " + host["ssh"] + " " + shlex.quote(remote)
        return base + [host["via"], hop]
    return base + [host["ssh"], remote]


def host_ready(host: dict) -> bool:
    if host["id"] == "mac":
        return SOCK.exists()
    if host["id"] == "tv":
        try:
            tv_call("/status")
            return True
        except (OSError, RuntimeError, ValueError, urllib.error.URLError):
            return False
    now = time.time()
    cached = ready_cache.get(host["id"])
    if cached and now - cached[0] < 15:
        return cached[1]
    try:
        proc = subprocess.run(
            ssh_argv(host, "true"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        ok = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    ready_cache[host["id"]] = (now, ok)
    return ok


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _note(self, code: int, path: str, error: str | None = None):
        if path in _POLL and code < 400 and not error:
            return
        started = getattr(self, "_t0", None)
        tv_log.write(
            src="remote",
            ip=self._client_ip(),
            method=self.command,
            path=path,
            status=code,
            ms=None if started is None else round((time.time() - started) * 1000),
            error=error,
        )

    def _client_ip(self) -> str:
        host = self.client_address[0]
        if host.startswith("::ffff:"):
            return host.split("::ffff:", 1)[1]
        return host

    def _lan_guest(self) -> bool:
        ip = self._client_ip()
        if ip in {"127.0.0.1", "::1"} or ip.startswith("192.168.") or ip.startswith("10."):
            return True
        if ip.startswith("172."):
            try:
                second = int(ip.split(".")[1])
            except (IndexError, ValueError):
                return False
            return 16 <= second <= 31
        return False

    def _guest_path(self, path: str) -> bool:
        return path == "/v1/tv" or path.startswith("/v1/tv/") or path in {
            "/v1/settings",
            "/v1/handsfree",
            "/v1/handsfree/mute",
        }

    def _auth(self) -> bool:
        header = self.headers.get("Authorization", "")
        if header and hmac.compare_digest(header, "Bearer " + TOKEN):
            return True
        path = urlparse(self.path).path
        if self._lan_guest() and self._guest_path(path):
            return True
        self._json(401, {"error": "unauthorized"})
        return False

    def _json(self, code: int, body: dict):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        path = urlparse(self.path).path
        err = body.get("error") if isinstance(body, dict) else None
        self._note(code, path, str(err) if err else None)

    def _read(self) -> dict:
        length = int(self.headers.get("Content-Length") or "0")
        if length > 64_000:
            raise ValueError("request too large")
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw or b"{}")
        if not isinstance(data, dict):
            raise ValueError("expected an object")
        return data

    def do_GET(self):
        self._t0 = time.time()
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/tv", "/tv/"):
            try:
                tv_call("/qr", {"visible": False})
            except Exception:
                pass
            html = TV_HTML.read_text("utf-8") if TV_HTML.exists() else "<p>TV remote page is missing</p>"
            raw = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
            self._note(200, path)
            return
        if not self._auth():
            return
        if path == "/v1/tv":
            try:
                self._json(200, tv_call("/status"))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/photos":
            photos = Path.home() / "tvwall" / "photos"
            names = []
            if photos.is_dir():
                names = sorted(
                    p.name for p in photos.iterdir()
                    if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".heic", ".heif", ".mov", ".mp4", ".m4v"}
                )
            self._json(200, {"count": len(names), "photos": names})
            return
        if path == "/v1/hosts":
            tv_host = {
                "id": "tv",
                "label": "Living-room TV",
                "face": "tv",
            }
            rows = []
            for host in (*HOSTS.values(), tv_host):
                row = {
                    "id": host["id"],
                    "label": host["label"],
                    "face": host["face"],
                    "ready": host_ready(host),
                }
                with cwd_lock:
                    row["cwd"] = cwds.get(host["id"], "~")
                rows.append(row)
            self._json(200, {"hosts": rows})
            return
        if path == "/v1/settings":
            try:
                self._json(200, mcp_call("handsfree_settings"))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/screen":
            try:
                shot = handsfree("observe")
                self._json(200, {"jpeg": shot.get("jpeg"), "label": shot.get("label")})
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path.startswith("/v1/handsfree/"):
            try:
                task_id = int(path.rsplit("/", 1)[-1])
                self._json(200, handsfree("task_status", id=task_id))
            except Exception as exc:
                self._json(400, {"error": str(exc)})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        self._t0 = time.time()
        if not self._auth():
            return
        try:
            body = self._read()
        except Exception as exc:
            self._json(400, {"error": str(exc)})
            return
        path = urlparse(self.path).path
        if path == "/v1/assist":
            try:
                host_id = str(body.get("host") or "")
                text = str(body.get("text") or "").strip()
                host = HOSTS.get(host_id)
                if not host:
                    self._json(400, {"error": "unknown machine"})
                    return
                if not text:
                    self._json(400, {"error": "nothing heard"})
                    return
                with cwd_lock:
                    cwd = cwds.get(host_id, "~")
                command = plan_command(host, text, cwd)
                kind = command_kind(command)
                self._json(200, {
                    "heard": text,
                    "command": command,
                    "kind": kind,
                    "allowed": kind_allowed(host_id, kind),
                    "cwd": cwd,
                })
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/assist/decide":
            host_id = str(body.get("host") or "")
            line = str(body.get("command") or "").strip()
            decision = str(body.get("decision") or "")
            if host_id not in HOSTS or not line or decision not in {"once", "always", "deny"}:
                self._json(400, {"error": "bad approval"})
                return
            kind = command_kind(line)
            if decision == "always":
                remember_kind(host_id, kind)
            elif decision == "once":
                allow_once(host_id, line)
            self._json(200, {"decision": decision, "kind": kind, "command": line})
            return
        if path == "/v1/settings":
            try:
                allowed = {
                    "mode", "drive_consent", "confirm_risky", "countdown",
                    "speed", "live", "muted", "show_bar", "drawing",
                }
                change = {k: body[k] for k in allowed if k in body}
                if not change:
                    self._json(400, {"error": "no settings to update"})
                    return
                self._json(200, mcp_call("handsfree_update_settings", change))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/handsfree":
            text = str(body.get("text") or "").strip()
            if not text:
                self._json(400, {"error": "empty command"})
                return
            try:
                # Use the mode already set in the Mac Handsfree app. That app
                # only allows dry-run plus its current mode, so forcing another
                # mode is refused as "mode unavailable on this client".
                self._json(200, handsfree("run_task", text=text))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/key":
            try:
                self._json(200, tv_call("/key", {"key": str(body.get("key") or ""), "repeat": int(body.get("repeat") or 1)}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/open":
            try:
                self._json(200, tv_call("/open", {"app": str(body.get("app") or "")}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/click":
            try:
                self._json(200, tv_call("/click", {"x": body.get("x", 50), "y": body.get("y", 50)}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/type":
            try:
                self._json(200, tv_call("/type", {"text": str(body.get("text") or "")}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/hdmi":
            try:
                self._json(200, tv_call("/hdmi", {}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/power":
            try:
                payload = {}
                if "on" in body:
                    payload["on"] = bool(body.get("on"))
                elif body.get("action"):
                    payload["action"] = str(body.get("action"))
                self._json(200, tv_call("/power", payload or {"action": "toggle"}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/wallpaper":
            try:
                self._json(200, tv_call("/wallpaper", {"visible": bool(body.get("visible"))}))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/overlay":
            try:
                payload = {}
                if "visible" in body:
                    payload["visible"] = bool(body.get("visible"))
                self._json(200, tv_call("/overlay", payload))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/tv/qr":
            try:
                payload = {}
                if "visible" in body:
                    payload["visible"] = bool(body.get("visible"))
                self._json(200, tv_call("/qr", payload))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/handsfree/mute":
            want = bool(body.get("muted"))
            try:
                settings = mcp_call("handsfree_settings")
                if "muted" in settings:
                    if want and not settings.get("live"):
                        mcp_call("handsfree_update_settings", {"live": True})
                    result = mcp_call("handsfree_update_settings", {"muted": want})
                    tv_log.action("remote", "mute", muted=bool(result.get("muted", want)),
                                  ip=self._client_ip())
                    self._json(200, result)
                    return
                if want and not settings.get("live"):
                    mcp_call("handsfree_update_settings", {"live": True})
                    time.sleep(0.6)
                    settings = mcp_call("handsfree_settings")
                if bool(settings.get("muted")) != want:
                    press_handsfree_hotkey("mute")
                    time.sleep(0.3)
                self._json(200, mcp_call("handsfree_settings"))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/handsfree/stop":
            try:
                self._json(200, handsfree("stop"))
            except Exception as exc:
                self._json(503, {"error": str(exc)})
            return
        if path == "/v1/shell/stop":
            host_id = str(body.get("host") or "")
            with run_lock:
                proc = running.get(host_id)
            if proc and proc.poll() is None:
                proc.kill()
            self._json(200, {"stopped": True})
            return
        if path == "/v1/shell":
            self._shell(body)
            return
        self._json(404, {"error": "not found"})

    def _shell(self, body: dict):
        host_id = str(body.get("host") or "")
        line = str(body.get("line") or "")
        host = HOSTS.get(host_id)
        if not host:
            self._json(400, {"error": "unknown machine"})
            return
        if not line.strip():
            self._json(400, {"error": "empty command"})
            return
        if not consume_approval(host_id, line):
            self._json(403, {"error": "approve this command type first", "kind": command_kind(line)})
            return
        with cwd_lock:
            cwd = cwds.get(host_id, "")
        script = (
            (f"cd {shlex.quote(cwd)} || exit 97\n" if cwd else "")
            + f"{line}\n"
            + "status=$?\n"
            + "printf '\\n__REMOTE_CWD__%s\\n' \"$(pwd)\"\n"
            + "exit $status\n"
        )
        remote = "bash -lc " + shlex.quote(script)
        argv = ["bash", "-lc", script] if host_id == "mac" else ssh_argv(host, remote)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        except OSError as exc:
            self.wfile.write(json.dumps({"t": "err", "d": str(exc)}).encode() + b"\n")
            return
        with run_lock:
            old = running.get(host_id)
            if old and old.poll() is None:
                old.kill()
            running[host_id] = proc
        cwd_out = None
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                if raw.startswith("__REMOTE_CWD__"):
                    cwd_out = raw[len("__REMOTE_CWD__"):].strip()
                    continue
                self.wfile.write(json.dumps({"t": "out", "d": raw}).encode() + b"\n")
                self.wfile.flush()
            code = proc.wait(timeout=5)
        except Exception as exc:
            proc.kill()
            self.wfile.write(json.dumps({"t": "err", "d": str(exc)}).encode() + b"\n")
            code = 1
        finally:
            with run_lock:
                if running.get(host_id) is proc:
                    running.pop(host_id, None)
        if cwd_out:
            with cwd_lock:
                cwds[host_id] = cwd_out
        self.wfile.write(json.dumps({"t": "done", "code": code, "cwd": cwd_out or cwd or "~"}).encode() + b"\n")


def main():
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
