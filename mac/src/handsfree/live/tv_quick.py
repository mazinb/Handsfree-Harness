"""Living-room TV and overlay commands that should not go through the Mac UI.

The Samsung TV runs Netflix, Prime and Disney+ as native apps. Handsfree
cannot see that picture, so these phrases become TV remote calls. Saying
Handsfree with nothing else toggles the TV overlay.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

BRIDGE = "http://127.0.0.1:8788"
_HANDSFREE = re.compile(
    r"^(?:(?:hey|hi|ok|okay|yo)\s+)?(?:hands[\s-]*free|handsfree)(?:\s+(.*))?$",
    re.I,
)
_OVERLAY_SHOW = re.compile(r"^(?:show|on|overlay|show overlay|overlay on)$", re.I)
_OVERLAY_HIDE = re.compile(r"^(?:hide|off|hide overlay|overlay off|go away)$", re.I)
_APPS = {
    "netflix": "netflix",
    "prime": "prime",
    "prime video": "prime",
    "amazon": "prime",
    "amazon prime": "prime",
    "disney": "disney",
    "disney plus": "disney",
    "disney+": "disney",
    "youtube": "youtube",
    "apple tv": "apple tv",
    "spotify": "spotify",
}
_KEYS = {
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "ok": "enter",
    "okay": "enter",
    "enter": "enter",
    "select": "enter",
    "back": "back",
    "return": "back",
    "home": "home",
    "play": "play",
    "pause": "pause",
    "resume": "play",
    "stop": "stop",
}
_OPEN = re.compile(
    r"^(?:open|launch|start|play|watch|put on)\s+(?:the\s+)?(?P<app>netflix|prime(?: video)?|amazon(?: prime)?|disney(?:\+| plus)?|youtube|apple tv)(?:\s+app)?$",
    re.I,
)
_KEY = re.compile(
    r"^(?:press\s+|hit\s+|go\s+)?(?P<key>up|down|left|right|ok|okay|enter|select|back|return|home|play|pause|resume)$",
    re.I,
)
_HDMI = re.compile(r"^(?:hdmi|mac|mac hdmi|switch to (?:the )?mac|back to (?:the )?mac)$", re.I)
_WALL = re.compile(r"^(?:wallpaper|photo wall|show (?:the )?(?:wallpaper|photo wall))$", re.I)
_POWER_OFF = re.compile(r"^(?:turn|switch|power)\s+(?:the\s+)?tv\s+off$|^(?:tv|television)\s+off$|^turn off (?:the\s+)?(?:tv|television)$", re.I)
_POWER_ON = re.compile(r"^(?:turn|switch|power)\s+(?:the\s+)?tv\s+on$|^(?:tv|television)\s+on$|^turn on (?:the\s+)?(?:tv|television)$", re.I)
_QR_SHOW = re.compile(r"^(?:connect|remote|qr|qr code|show (?:the )?(?:qr|qr code|remote)|phone remote)$", re.I)
_QR_HIDE = re.compile(r"^(?:dismiss|hide (?:the )?(?:qr|qr code|remote)|qr off|done)$", re.I)


def _clean(text: str) -> str:
    return " ".join(str(text or "").replace("+", " plus").split()).strip(" .,!?;:")


def overlay_intent(text: str) -> str | None:
    """'toggle', 'show', 'hide', or None if this is not an overlay phrase."""
    raw = _clean(text)
    if not raw:
        return None
    hit = _HANDSFREE.match(raw)
    if not hit:
        if raw.lower() in {"overlay", "show overlay"}:
            return "show"
        if raw.lower() in {"hide overlay"}:
            return "hide"
        return None
    rest = _clean(hit.group(1) or "")
    if not rest:
        return "toggle"
    if _OVERLAY_SHOW.match(rest):
        return "show"
    if _OVERLAY_HIDE.match(rest):
        return "hide"
    return None


def command_text(text: str) -> str:
    """Drop a leading Handsfree so 'Handsfree pause' is still a TV command."""
    raw = _clean(text)
    hit = _HANDSFREE.match(raw)
    if hit and hit.group(1):
        return _clean(hit.group(1))
    return raw


def _call(path: str, payload: dict | None = None, timeout: float = 35.0) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        BRIDGE + path,
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = {"error": body or str(exc)}
        raise RuntimeError(parsed.get("error") or str(exc)) from None
    except OSError as exc:
        raise RuntimeError(f"TV bridge is not running: {exc}") from None
    try:
        parsed = json.loads(body) if body else {}
    except ValueError:
        parsed = {}
    if isinstance(parsed, dict) and parsed.get("error"):
        raise RuntimeError(str(parsed["error"]))
    return parsed if isinstance(parsed, dict) else {}


def _watching(status: dict) -> str:
    watching = status.get("watching") or ""
    return str(watching)


def _handsfree_said(text: str) -> bool:
    return bool(_HANDSFREE.match(_clean(text)))


def _log(text: str, result: str) -> None:
    try:
        import sys
        from pathlib import Path
        tv = Path(__file__).resolve().parents[3] / "tv"
        if str(tv) not in sys.path:
            sys.path.insert(0, str(tv))
        from tv_log import action
        action("handsfree", "tv", text=text[:160], result=result[:160])
    except Exception:
        return


def handle(text: str) -> str | None:
    """Run a living-room command. None means this is not one."""
    result = _handle(text)
    if result is not None:
        _log(text, result)
    return result


def _handle(text: str) -> str | None:
    raw = _clean(text)
    hit = _HANDSFREE.match(raw)
    rest = _clean(hit.group(1) or "") if hit else ""
    if hit and _QR_SHOW.match(rest):
        _call("/qr", {"visible": True}, timeout=8)
        return "QR on."
    if (hit and _QR_HIDE.match(rest)) or raw.lower() in {"dismiss qr", "hide qr", "hide qr code"}:
        _call("/qr", {"visible": False}, timeout=8)
        return "QR off."

    intent = overlay_intent(text)
    if intent:
        state = _call("/status", timeout=8)
        shown = bool((state.get("wallpaper") or {}).get("overlay_wanted"))
        if intent == "toggle":
            want = True if not shown else False
        else:
            want = intent == "show"
        _call("/overlay", {"visible": want}, timeout=8)
        if want:
            _call("/wallpaper", {"visible": True})
        elif (state.get("wallpaper") or {}).get("qr"):
            _call("/qr", {"visible": False}, timeout=8)
        return "Overlay on." if want else "Overlay off."

    spoken = command_text(text)
    if not spoken:
        return None
    named = _handsfree_said(text)

    opened = _OPEN.match(spoken)
    if opened:
        app = _APPS.get(opened.group("app").lower().replace("+", " plus"), "")
        if not app:
            return None
        _call("/open", {"app": app})
        return f"Opening {app}."

    if _POWER_OFF.match(spoken):
        _call("/power", {"on": False}, timeout=30)
        return "TV off."

    if _POWER_ON.match(spoken):
        _call("/power", {"on": True}, timeout=50)
        return "TV on."

    if _HDMI.match(spoken):
        _call("/hdmi", {})
        return "Mac HDMI."

    if _WALL.match(spoken):
        _call("/wallpaper", {"visible": True})
        return "Photo wall."

    key = _KEY.match(spoken)
    if not key:
        return None
    status = _call("/status", timeout=8)
    watching = _watching(status)
    if not watching and not named:
        return None
    code = _KEYS[key.group("key").lower()]
    _call("/key", {"key": code})
    where = watching.capitalize() if watching else "TV"
    return f"{where}: {code}."
