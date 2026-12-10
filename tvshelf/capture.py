"""Capture what actually gets watched, from the Fire TV.

Stremio never tells an add-on what you watched, so we read the screen instead.

    adb shell dumpsys media_session      # who is playing, and with what title
    adb shell uiautomator dump           # what the Stremio screen shows

Two signals are combined:

* the media session of the Stremio app (and of the subscription apps) carries the
  title of the media that is playing, when the app publishes it;
* the title on the Stremio screen is the last thing that was browsed.

A video app holding the screen for a while after a title was on screen in Stremio is
a watch. Everything else is noise, so the agent only records confident matches.

    python -m tvshelf.capture --server http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from difflib import SequenceMatcher

from . import db, notice
from .config import config, device, load_env
from .catalogue import IPv4HTTPSHandler
import os
import urllib.request as _urllib

STREMIO_PACKAGES = ("com.stremio.one", "com.stremio3", "com.stremio.stremio", "com.lvmn.stremio")
VIDEO_PACKAGES = ("com.netflix.mediaclient", "com.amazon.firebat", "in.startv.hotstar",
                  "com.onemainstream.sonyliv.android", "com.apple.android.tv", "com.google.android.youtube",
                  "com.google.android.apps.youtube", "com.mx.player", "com.tivplay", "com.zee5")
POLL_SECONDS = 15
GRACE_SECONDS = 120
MEDIA_TITLE = re.compile(r"description=([^,}]+)", re.IGNORECASE)
TAG = re.compile(r"<([A-Za-z0-9_]+)[^>]*>")
ATTRIBUTE = re.compile(r'(\w+)=(?:"([^"]*)"|\'([^\']*)\')')


def adb(args: list[str], serial: str | None = None, timeout: int = 25) -> str:
    serial = serial or device()
    try:
        out = subprocess.run(["adb", "-s", serial] + args, capture_output=True, text=True, timeout=timeout)
        return out.stdout
    except subprocess.TimeoutExpired:
        return ""


def foreground(serial: str | None = None) -> str:
    dump = adb(["shell", "dumpsys", "activity", "activities"], serial)
    match = re.search(r"mResumedActivity[^\n]*?([A-Za-z0-9_.]+)/", dump) or \
        re.search(r"topResumedActivity[^\n]*?([A-Za-z0-9_.]+)/", dump)
    return match.group(1) if match else ""


def media_title(serial: str | None = None) -> str | None:
    """The title of whatever is playing, according to the media session."""
    dump = adb(["shell", "dumpsys", "media_session"], serial)
    if "state=PlaybackState" not in dump and "active=" not in dump:
        return None
    match = MEDIA_TITLE.search(dump)
    if not match:
        return None
    value = match.group(1).strip().strip('"')
    return value or None


def screen_text(serial: str | None = None) -> str:
    adb(["shell", "uiautomator", "dump", "/sdcard/tvshelf-ui.xml"], serial)
    xml = adb(["shell", "cat", "/sdcard/tvshelf-ui.xml"], serial)
    texts = []
    for tag_match in TAG.finditer(xml):
        for attribute in ATTRIBUTE.finditer(xml[tag_match.start():tag_match.start() + 400]):
            if attribute.group(1) == "text" and attribute.group(2):
                texts.append(attribute.group(2))
    return " | ".join(texts)


class Matcher:
    """Match a free-text title against the local catalogue and the candidate pool."""

    def __init__(self, connection):
        self.names: list[tuple[str, int, str]] = []
        for row in connection.execute("SELECT type, tmdb_id, title FROM titles WHERE title != ''"):
            self.names.append((row["title"].lower(), row["tmdb_id"], row["type"]))
        for row in connection.execute("SELECT type, tmdb_id, title FROM candidates WHERE title != ''"):
            self.names.append((row["title"].lower(), row["tmdb_id"], row["type"]))

    def match(self, text: str) -> tuple[int, str] | None:
        if not text:
            return None
        lowered = text.lower()
        for name, tmdb_id, type_ in self.names:
            if len(name) < 4:
                continue
            if name in lowered:
                return tmdb_id, type_
        best, best_ratio = None, 0.0
        for name, tmdb_id, type_ in self.names:
            if len(name) < 6 or abs(len(name) - len(lowered)) > 12:
                continue
            ratio = SequenceMatcher(None, name, lowered[:len(name)]).ratio()
            if ratio > best_ratio:
                best, best_ratio = (tmdb_id, type_), ratio
        return best if best_ratio >= 0.86 else None


def post_event(server: str, tmdb_id: int | None, type_: str, title: str | None = None,
               token: str | None = None, provider: str | None = None) -> bool:
    payload = json.dumps({"kind": "watched", "tmdb_id": tmdb_id, "type": type_,
                          "title": title, "source": "firetv", "provider": provider}).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-TV-Shelf-Token"] = token
    request = urllib.request.Request(f"{server.rstrip('/')}/api/event", data=payload,
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status < 300
    except Exception as error:
        print(f"could not post event: {error}")
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", default=None,
                        help="where the service is; defaults to the configured address")
    load_env()  # the token usually lives in the env file, not the environment
    parser.add_argument("--token", default=os.environ.get("TVSHELF_TOKEN", ""),
                        help="shared secret, must match TVSHELF_TOKEN on the server")
    parser.add_argument("--device", default=device())
    parser.add_argument("--once", action="store_true", help="one poll, then exit")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if not args.server:
        settings = config()
        host = settings.get("host") or "127.0.0.1"
        if host in ("0.0.0.0", ""):
            host = "127.0.0.1"
        args.server = f"http://{host}:{settings.get('port', 8765)}"
    subprocess.run(["adb", "connect", args.device], capture_output=True, text=True, timeout=20)
    connection = db.connect()
    state = subprocess.run(["adb", "-s", args.device, "get-state"], capture_output=True, text=True, timeout=20)
    if state.returncode or state.stdout.strip() != "device":
        notice.report("capture", f"the television at {args.device} is not answering ADB;"
                                " it has not authorised this machine")
    matcher = Matcher(connection)
    seen: set[tuple[int, str]] = set()
    last_browsed: tuple[int, str] | None = None
    video_since: float | None = None
    announced: str | None = None

    print(f"watching {args.device} -> {args.server}", flush=True)
    connection_for_status = db.connect()
    reachable = state.returncode == 0 and state.stdout.strip() == "device"
    notice.note_job(connection_for_status, "capture",
                    "ok" if reachable else "the television is not answering ADB")
    while True:
        try:
            package = foreground(args.device)
            playing = media_title(args.device)
            hit = None
            if playing:
                hit = matcher.match(playing)
                if hit:
                    print(f"  media session: {playing} -> {hit}", flush=True)
            if package and any(package.startswith(p) for p in STREMIO_PACKAGES):
                text = screen_text(args.device)
                browsed = matcher.match(text)
                if browsed:
                    last_browsed = browsed
                    print(f"  stremio shows {browsed} :: {text[:100]}", flush=True)
                if hit and hit not in seen:
                    seen.add(hit)
                    if not args.dry_run:
                        post_event(args.server, hit[0], hit[1], playing, args.token)
                video_since = None
            elif package and any(package.startswith(p) for p in VIDEO_PACKAGES):
                if video_since is None:
                    video_since = time.time()
                    print(f"  {package} took the screen", flush=True)
                elif time.time() - video_since > GRACE_SECONDS and last_browsed and last_browsed not in seen:
                    seen.add(last_browsed)
                    print(f"  recording {last_browsed}", flush=True)
                    if not args.dry_run:
                        post_event(args.server, last_browsed[0], last_browsed[1], token=args.token)
                    video_since = time.time() + 3600
                elif time.time() - video_since > GRACE_SECONDS and not last_browsed:
                    # Something is playing and the agent has no title of its own.
                    # It still reports it: the service attributes the watch to
                    # whatever was opened from here, if anything was.
                    if announced != package:
                        announced = package
                        if not args.dry_run:
                            post_event(args.server, None, "movie", None, args.token, provider=package)
                        print(f"  {package} is playing; the title is unknown", flush=True)
                        notice.report("capture", f"{package} is playing something that was not opened"
                                                " from here, so the watch could not be attributed",
                                      severity="info")
            else:
                video_since = None
                announced = None
        except KeyboardInterrupt:
            break
        except Exception as error:
            print(f"poll failed: {error}", flush=True)
            notice.report("capture", f"the capture agent could not poll the television: {error}")
        # Keep the job status current: "last run" means the last poll, not the
        # moment the agent was started.
        try:
            notice.note_job(connection_for_status, "capture",
                            "ok" if reachable else "the television is not answering ADB")
        except Exception:
            pass
        if args.once:
            break
        time.sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
