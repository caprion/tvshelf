"""A place for the whole system to say what went wrong, so the interface can show it.

The browser can only see the failures it triggers itself. A nightly refresh that
crashed, or a capture agent that lost contact with the television, are failures
nobody would ever notice — until the recommendations quietly stop changing.

So notices are written to a file. Every process appends to it; the service reads it
and the interface shows it. Repeated identical failures collapse into one entry with
a count, because a retry loop that fails every thirty seconds should be one line,
not a thousand.

    python -m tvshelf.notice "refresh" "the catalogue could not be built"
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

MAX_ENTRIES = 200
DUPLICATE_WINDOW = 900  # seconds; the same message twice is one entry


def path() -> Path:
    from .config import data_dir
    return data_dir() / "notices.log"


_lock = threading.Lock()


def _read_all() -> list[dict]:
    file = path()
    if not file.exists():
        return []
    entries = []
    try:
        with file.open(encoding="utf-8") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return entries[-MAX_ENTRIES:]


def report(source: str, message: str, detail: str | None = None, severity: str = "error") -> dict:
    """Record something that happened.

    ``severity`` is "error" for a failure and "info" for something worth knowing
    that is not a fault - a client speaking the wrong protocol, a title that could
    not be attributed. Identical recent messages are folded into one entry."""
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    with _lock:
        entries = _read_all()
        for entry in reversed(entries):
            if entry.get("source") == source and entry.get("message") == message:
                if now - entry.get("ts", 0) < DUPLICATE_WINDOW:
                    entry["count"] = entry.get("count", 1) + 1
                    entry["ts"] = now
                    _write(entries)
                    return entry
                break
        entry = {"ts": now, "source": source, "message": message, "detail": detail,
                 "count": 1, "severity": severity}
        entries.append(entry)
        entries = entries[-MAX_ENTRIES:]
        _write(entries)
    return entry


def _write(entries: list[dict]) -> None:
    file = path()
    temporary = file.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for entry in entries:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(temporary, file)


def recent(limit: int = 50) -> list[dict]:
    """The most recent notices, newest first."""
    entries = _read_all()
    entries.reverse()
    return entries[:limit]


def clear() -> None:
    with _lock:
        file = path()
        if file.exists():
            file.unlink()


def job_status(connection) -> dict:
    """When the background jobs last ran, and whether they are happy."""
    import datetime

    status = {}
    for job in ("refresh", "capture"):
        info = {}
        for key in ("last_run", "last_result"):
            row = connection.execute("SELECT value FROM settings WHERE key=?", (f"{job}:{key}",)).fetchone()
            info[key] = row["value"] if row else None
        value = info.get("last_run")
        if value:
            try:
                stamp = datetime.datetime.fromisoformat(value)
                age = (datetime.datetime.now(datetime.timezone.utc) - stamp).total_seconds()
                info["last_run_ago"] = f"{int(age // 60)} minutes ago"
            except ValueError:
                pass
        status[job] = info
    return status


def note_job(connection, job: str, result: str) -> None:
    """Record that a background job ran, and how it went."""
    from datetime import datetime, timezone

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connection:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"{job}:last_run", stamp))
        connection.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"{job}:last_result", result))
    if result != "ok":
        report(job, result)


def main(argv: list[str] | None = None) -> int:
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        for entry in recent():
            print(f"{entry['ts']:.0f} {entry['source']}: {entry['message']}"
                  + (f" (x{entry['count']})" if entry.get("count", 1) > 1 else ""))
        return 0
    report(argv[0], " ".join(argv[1:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
