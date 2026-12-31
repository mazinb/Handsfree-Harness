"""Short living-room remote log. Old lines are dropped on every write."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

LOG_DIR = Path.home() / ".handsfree-harness" / "logs"
LOG = LOG_DIR / "tv-remote.jsonl"
KEEP_S = 48 * 3600
MAX_BYTES = 400_000
_lock = threading.Lock()


def purge(now: float | None = None) -> None:
    now = time.time() if now is None else now
    if not LOG.exists():
        return
    try:
        raw = LOG.read_text("utf-8", "replace")
    except OSError:
        return
    keep = []
    for line in raw.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        at = float(row.get("t") or 0)
        if at and now - at <= KEEP_S:
            keep.append(line)
    text = ("\n".join(keep) + ("\n" if keep else ""))
    encoded = text.encode()
    if len(encoded) > MAX_BYTES:
        # Keep the newest half so a busy evening cannot fill the disk.
        trimmed = encoded[-MAX_BYTES // 2 :]
        cut = trimmed.find(b"\n")
        text = trimmed[cut + 1 :].decode("utf-8", "replace") if cut >= 0 else ""
    try:
        LOG.write_text(text)
        LOG.chmod(0o600)
    except OSError:
        return


def write(**fields) -> None:
    LOG_DIR.mkdir(mode=0o700, exist_ok=True)
    row = {"t": round(time.time(), 3), **fields}
    line = json.dumps(row, separators=(",", ":")) + "\n"
    with _lock:
        try:
            if LOG.exists() and (LOG.stat().st_size > MAX_BYTES or time.time() - LOG.stat().st_mtime > 3600):
                purge()
            with LOG.open("a", encoding="utf-8") as fh:
                fh.write(line)
            LOG.chmod(0o600)
        except OSError:
            return


def action(src: str, name: str, **fields) -> None:
    write(src=src, action=name, **fields)


def read_recent(limit: int = 80) -> list[dict]:
    if not LOG.exists():
        return []
    rows = []
    try:
        raw = LOG.read_text("utf-8", "replace")
    except OSError:
        return []
    for line in raw.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows[-limit:]


def clear() -> None:
    with _lock:
        try:
            if LOG.exists():
                LOG.write_text("")
                LOG.chmod(0o600)
        except OSError:
            return
