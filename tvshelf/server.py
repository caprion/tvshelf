"""Serve a personal catalogue on a specified private interface."""

import argparse
import json
import mimetypes
import os
import subprocess
import urllib.error
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import addon, db, notice, recommend, tv
from .config import addon as addon_config, config, subscriptions

WEB = Path(__file__).resolve().parent.parent / "web"
ASSETS = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css",
          "/favicon.svg": "favicon.svg"}


def movies(params: dict[str, list[str]]) -> dict:
    kind = params.get("type", ["movie"])[0]
    if kind not in ("", "all", "movie", "tv"):
        raise ValueError("Unknown type")
    conditions = ["EXISTS (SELECT 1 FROM availability a WHERE a.type=t.type AND a.tmdb_id=t.tmdb_id)"]
    values: list[str | int] = []
    if kind in ("movie", "tv"):
        conditions.append("t.type=?")
        values.append(kind)
    search = params.get("q", [""])[0].strip()
    if search:
        conditions.append("(t.title LIKE ? OR t.original_title LIKE ?)")
        values.extend([f"%{search}%", f"%{search}%"])
    provider = params.get("provider", [""])[0]
    if provider:
        if provider not in subscriptions():
            raise ValueError("Unknown provider")
        conditions.append("EXISTS (SELECT 1 FROM availability a WHERE a.type=t.type AND a.tmdb_id=t.tmdb_id AND a.provider=?)")
        values.append(provider)
    language = params.get("language", [""])[0]
    if language:
        if language not in ("en", "hi"):
            raise ValueError("Unknown language")
        conditions.append("t.language=?")
        values.append(language)
    genre = params.get("genre", [""])[0].strip()
    if genre:
        conditions.append("(',' || replace(t.genres, ', ', ',') || ',') LIKE ?")
        values.append(f"%,{genre},%")
    gems = params.get("gems", [""])[0] == "1"
    for_you = params.get("for_you", [""])[0] == "1"
    # A title the household rejected is not shown again, anywhere. The catalogue is
    # a browse list, not an archive of what you refused.
    if params.get("include_rejected", [""])[0] != "1":
        conditions.append(
            "NOT EXISTS (SELECT 1 FROM preferences p WHERE p.type=t.type AND p.tmdb_id=t.tmdb_id AND p.rating=-1)"
        )
    if for_you:
        conditions.append(
            "NOT EXISTS (SELECT 1 FROM preferences p WHERE p.type=t.type AND p.tmdb_id=t.tmdb_id AND p.rating=-1)"
        )
        conditions.append("NOT EXISTS (SELECT 1 FROM watched_titles w WHERE w.type=t.type AND w.tmdb_id=t.tmdb_id)")
    if gems:
        conditions.append("t.rating >= 7 AND t.votes >= 50 AND t.popularity < 20")
    try:
        page = int(params.get("page", ["1"])[0])
    except ValueError as error:
        raise ValueError("Invalid page") from error
    if page < 1 or page > 10000:
        raise ValueError("Invalid page")
    where = " AND ".join(conditions)
    with closing(db.connect()) as connection:
        total = connection.execute(f"SELECT COUNT(*) FROM titles t WHERE {where}", values).fetchone()[0]
        order = "t.rating DESC, t.votes DESC" if gems else "t.popularity DESC"
        limit = "" if for_you else "LIMIT 48 OFFSET ?"
        query_values = values if for_you else [*values, (page - 1) * 48]
        rows = connection.execute(
            f"""SELECT t.*, (SELECT group_concat(provider, ', ')
                   FROM availability a WHERE a.type=t.type AND a.tmdb_id=t.tmdb_id) AS providers,
               (SELECT c.seasons FROM candidates c
                WHERE c.type=t.type AND c.tmdb_id=t.tmdb_id) AS c_seasons,
               (SELECT c.episodes FROM candidates c
                WHERE c.type=t.type AND c.tmdb_id=t.tmdb_id) AS c_episodes,
               (SELECT rating FROM preferences p WHERE p.type=t.type AND p.tmdb_id=t.tmdb_id) AS user_rating,
               EXISTS (SELECT 1 FROM watched_titles w WHERE w.type=t.type AND w.tmdb_id=t.tmdb_id) AS watched
                FROM titles t WHERE {where}
                ORDER BY {order}, t.tmdb_id {limit}""",
            query_values,
        ).fetchall()
        liked = connection.execute(
            """SELECT t.language, t.genres FROM titles t
               JOIN preferences p ON p.type=t.type AND p.tmdb_id=t.tmdb_id WHERE p.rating=1"""
        ).fetchall() if for_you else []
        queued = {(row["type"], row["tmdb_id"]) for row in connection.execute(
            "SELECT type, tmdb_id FROM watchlist")}
    results = [dict(row) for row in rows]
    # The database stores genres and providers as comma-separated strings; the
    # browser (and every other consumer) wants lists.
    for result in results:
        result["genres"] = [genre.strip() for genre in (result["genres"] or "").split(",") if genre.strip()]
        result["providers"] = [provider.strip() for provider in (result["providers"] or "").split(",")
                               if provider.strip()]
        result["queued"] = (result["type"], result["tmdb_id"]) in queued
        # The catalogue is built from search results, which do not carry season
        # counts; the candidate pool does.
        result["seasons"] = result.get("c_seasons") or result.get("seasons")
        result["episodes"] = result.get("c_episodes") or result.get("episodes")
    if for_you:
        liked_languages = {row["language"] for row in liked if row["language"]}
        liked_genres = {
            genre.strip()
            for row in liked
            for genre in (row["genres"] or "").split(",")
            if genre.strip()
        }
        for result in results:
            genres = set(result["genres"])
            result["preference_score"] = len(genres & liked_genres) + int(result["language"] in liked_languages)
        results.sort(
            key=lambda row: (
                -row["preference_score"],
                -(row["rating"] or 0),
                -(row["votes"] or 0),
                row["tmdb_id"],
            )
        )
        start = (page - 1) * 48
        results = results[start:start + 48]
    return {"total": total, "page": page, "results": results}


def save_preference(payload: object) -> None:
    if not isinstance(payload, dict) or type(payload.get("id")) is not int:
        raise ValueError("Invalid request")
    rating = payload.get("rating")
    if type(rating) is not int or rating not in (-1, 1):
        raise ValueError("Rating must be 1 (like) or -1 (not for me)")
    kind = payload.get("type", "movie")
    if kind not in ("movie", "tv"):
        raise ValueError("Unknown type")
    with closing(db.connect()) as connection:
        exists = connection.execute("SELECT 1 FROM titles WHERE type=? AND tmdb_id=?", (kind, payload["id"])).fetchone()
        if not exists:
            exists = connection.execute(
                "SELECT 1 FROM candidates WHERE type=? AND tmdb_id=?", (kind, payload["id"])).fetchone()
        if not exists:
            raise ValueError("Title is not in the catalogue")
        with connection:
            connection.execute(
                """INSERT INTO preferences (type, tmdb_id, rating, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(type, tmdb_id) DO UPDATE SET rating=excluded.rating, updated_at=excluded.updated_at""",
                (kind, payload["id"], rating, datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
            if rating == -1:
                # "Not for me" wins over "watch later".
                connection.execute("DELETE FROM watchlist WHERE type=? AND tmdb_id=?", (kind, payload["id"]))


def history() -> list[dict]:
    with closing(db.connect()) as connection:
        rows = connection.execute(
            """SELECT source, started_at, ended_at, package, title, detail FROM (
                   SELECT source, started_at, ended_at, package, title, detail FROM history
                   UNION ALL
                   SELECT 'TV Shelf' AS source, w.watched_at AS started_at, NULL AS ended_at,
                          NULL AS package, t.title, 'Marked watched' AS detail
                   FROM watched_titles w JOIN titles t ON t.type=w.type AND t.tmdb_id=w.tmdb_id
               ) ORDER BY started_at DESC LIMIT 50"""
        ).fetchall()
    return [dict(row) for row in rows]


def save_watched(payload: object) -> None:
    if not isinstance(payload, dict) or type(payload.get("id")) is not int or type(payload.get("watched")) is not bool:
        raise ValueError("Invalid request")
    kind = payload.get("type", "movie")
    if kind not in ("movie", "tv"):
        raise ValueError("Unknown type")
    with closing(db.connect()) as connection:
        exists = connection.execute("SELECT 1 FROM titles WHERE type=? AND tmdb_id=?", (kind, payload["id"])).fetchone()
        if not exists:
            exists = connection.execute(
                "SELECT 1 FROM candidates WHERE type=? AND tmdb_id=?", (kind, payload["id"])).fetchone()
        if not exists:
            raise ValueError("Title is not in the catalogue")
        with connection:
            if payload["watched"]:
                connection.execute(
                    """INSERT INTO watched_titles (type, tmdb_id, watched_at) VALUES (?, ?, ?)
                       ON CONFLICT(type, tmdb_id) DO UPDATE SET watched_at=excluded.watched_at""",
                    (kind, payload["id"], datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                # Watching it retires it from the queue.
                connection.execute("DELETE FROM watchlist WHERE type=? AND tmdb_id=?", (kind, payload["id"]))
            else:
                connection.execute("DELETE FROM watched_titles WHERE type=? AND tmdb_id=?", (kind, payload["id"]))


def recommendations(kind: str, limit: int) -> dict:
    """The recommender's cached ranking, with the reason attached."""
    with closing(db.connect()) as connection:
        rows = recommend.recommendations(connection, kind, limit)
    return {"results": rows}


def pending_watch(provider: str | None) -> int | None:
    """The title that was opened recently, if any.

    The television will not say what it is playing, so the only reliable
    attribution is the title we ourselves sent to the app. The provider may
    be given as a subscription name ("Prime Video") or as the Android package
    of its television app ("com.amazon.firebat").
    """
    name = provider
    if provider:
        for subscription, info in subscriptions().items():
            if info.get("package") == provider:
                name = subscription
                break
    with closing(db.connect()) as connection:
        query = ("SELECT tmdb_id FROM pending_watches WHERE opened_at > ?"
                 + (" AND provider = ?" if name else "") +
                 " ORDER BY opened_at DESC LIMIT 1")
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
        values = [cutoff] + ([name] if name else [])
        row = connection.execute(query, values).fetchone()
    return row["tmdb_id"] if row else None


def watchlist(limit: int = 100) -> list[dict]:
    """The queue: things worth coming back to."""
    with closing(db.connect()) as connection:
        rows = connection.execute(
            """SELECT w.type, w.tmdb_id, w.added_at, w.note,
                      COALESCE(t.title, c.title) AS title, t.year, t.poster, t.rating, t.votes,
                      t.genres, t.overview, t.language, t.seasons, t.episodes,
                      (SELECT group_concat(provider, ', ') FROM availability a
                       WHERE a.type=w.type AND a.tmdb_id=w.tmdb_id) AS providers
               FROM watchlist w
               LEFT JOIN titles t ON t.type=w.type AND t.tmdb_id=w.tmdb_id
               LEFT JOIN candidates c ON c.type=w.type AND c.tmdb_id=w.tmdb_id
               ORDER BY w.added_at DESC LIMIT ?""", (limit,)).fetchall()
    results = []
    for row in rows:
        results.append({
            "type": row["type"],
            "tmdb_id": row["tmdb_id"],
            "title": row["title"] or "Unknown title",
            "year": row["year"],
            "poster": row["poster"],
            "rating": row["rating"],
            "votes": row["votes"],
            "genres": [g.strip() for g in (row["genres"] or "").split(",") if g.strip()],
            "overview": row["overview"],
            "language": row["language"],
            "seasons": row["seasons"],
            "episodes": row["episodes"],
            "providers": [p.strip() for p in (row["providers"] or "").split(",") if p.strip()],
            "added_at": row["added_at"],
            "note": row["note"],
            "queued": True,
        })
    return results


def save_watchlist(payload: object) -> dict:
    """Queue or unqueue a title."""
    if not isinstance(payload, dict) or type(payload.get("tmdb_id")) is not int:
        raise ValueError("Invalid request")
    kind = payload.get("type", "movie")
    if kind not in ("movie", "tv"):
        raise ValueError("Unknown type")
    queued = payload.get("queued")
    if type(queued) is not bool:
        raise ValueError("Invalid request")
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        raise ValueError("Invalid note")
    with closing(db.connect()) as connection:
        known = connection.execute(
            "SELECT 1 FROM titles WHERE type=? AND tmdb_id=?", (kind, payload["tmdb_id"])).fetchone() \
            or connection.execute(
            "SELECT 1 FROM candidates WHERE type=? AND tmdb_id=?", (kind, payload["tmdb_id"])).fetchone()
        if not known:
            raise ValueError("Title is not in the catalogue")
        with connection:
            if queued:
                connection.execute(
                    """INSERT INTO watchlist (type, tmdb_id, added_at, note, source) VALUES (?,?,?,?,?)
                       ON CONFLICT(type, tmdb_id) DO UPDATE SET note=excluded.note""",
                    (kind, payload["tmdb_id"], datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     note, payload.get("source", "ui")))
            else:
                connection.execute("DELETE FROM watchlist WHERE type=? AND tmdb_id=?",
                                   (kind, payload["tmdb_id"]))
    return {"ok": True, "queued": queued}


def taste() -> dict:
    """What the recommender currently believes about the household."""
    with closing(db.connect()) as connection:
        profile = recommend.build_taste(connection)
    return {
        "cold": profile.is_cold,
        "liked": len(profile.positive),
        "disliked": len(profile.negative),
        "seen": len(profile.seen),
        "genres": sorted(profile.genres.items(), key=lambda item: -item[1])[:10],
        "languages": sorted(profile.languages.items(), key=lambda item: -item[1]),
        "providers": sorted(profile.providers),
    }


class Handler(BaseHTTPRequestHandler):
    def log_error(self, format: str, *args) -> None:
        """Record failures in the notices file, so the interface can show them.

        A client that opens a TLS session against the plain-HTTP port is a
        misconfiguration on the other side, not a fault here: it is reported as
        information, with the address to use instead.
        """
        message = format % args if args else format
        severity = "error"
        if "Bad request version" in message:
            severity = "info"
            settings = config()
            message = ("a client spoke TLS to the plain-HTTP port and the handshake failed; "
                       f"it should use http://{settings.get('host')}:{settings.get('port')} "
                       "or the published HTTPS address")
        notice.report("server", message, severity=severity)
        super().log_error(format, *args)

    def send_data(self, status: int, content_type: str, data: bytes, cors: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' https://image.tmdb.org https://www.themoviedb.org")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path)
        if path.path == "/favicon.ico":
            # Browsers ask for this even when a favicon is declared; answering with
            # "no content" keeps the console free of 404 noise.
            self.send_data(204, "image/svg+xml", b"")
            return
        if path.path in ASSETS:
            file = WEB / ASSETS[path.path]
            self.send_data(200, f"{mimetypes.guess_type(file.name)[0]}; charset=utf-8", file.read_bytes())
        elif path.path == "/api/movies":
            try:
                body = movies(parse_qs(path.query))
            except ValueError as error:
                self.send_data(400, "application/json", json.dumps({"error": str(error)}).encode())
                return
            self.send_data(200, "application/json", json.dumps(body).encode())
        elif path.path == "/api/history":
            self.send_data(200, "application/json", json.dumps({"results": history()}).encode())
        elif path.path == "/api/recommendations":
            kind = parse_qs(path.query).get("type", ["movie"])[0]
            if kind not in ("movie", "tv"):
                self.send_data(400, "application/json", b'{"error":"Unknown type"}')
                return
            try:
                limit = int(parse_qs(path.query).get("limit", ["60"])[0])
            except ValueError:
                self.send_data(400, "application/json", b'{"error":"Invalid limit"}')
                return
            body = recommendations(kind, max(1, min(limit, 200)))
            self.send_data(200, "application/json", json.dumps(body).encode(), cors=True)
        elif path.path == "/api/errors":
            with closing(db.connect()) as connection:
                body = {"notices": notice.recent(limit=60), "jobs": notice.job_status(connection)}
            self.send_data(200, "application/json", json.dumps(body).encode(), cors=True)
        elif path.path == "/api/subscriptions":
            self.send_data(200, "application/json",
                           json.dumps({"results": sorted(subscriptions())}).encode(), cors=True)
        elif path.path == "/api/watchlist":
            self.send_data(200, "application/json", json.dumps({"results": watchlist()}).encode(), cors=True)
        elif path.path == "/api/taste":
            self.send_data(200, "application/json", json.dumps(taste()).encode(), cors=True)
        elif path.path == "/api/stats":
            with closing(db.connect()) as connection:
                body = {
                    "titles": {row["type"]: row["n"] for row in connection.execute(
                        "SELECT type, COUNT(*) n FROM titles GROUP BY type")},
                    "candidates": {row["type"]: row["n"] for row in connection.execute(
                        "SELECT type, COUNT(*) n FROM candidates GROUP BY type")},
                    "embeddings": connection.execute("SELECT COUNT(*) n FROM embeddings").fetchone()["n"],
                    "recommendations": {row["type"]: row["n"] for row in connection.execute(
                        "SELECT type, COUNT(*) n FROM recommendations GROUP BY type")},
                    "preferences": connection.execute("SELECT COUNT(*) n FROM preferences").fetchone()["n"],
                    "watched": connection.execute("SELECT COUNT(*) n FROM watched_titles").fetchone()["n"],
                    "history": connection.execute("SELECT COUNT(*) n FROM history").fetchone()["n"],
                }
            self.send_data(200, "application/json", json.dumps(body).encode(), cors=True)
        elif path.path.startswith("/stremio/catalog/") and path.path.endswith(".json"):
            parts = path.path[len("/stremio/catalog/"):-len(".json")].split("/")
            if len(parts) != 2:
                self.send_data(404, "application/json", b'{"metas":[]}', cors=True)
                return
            kind, catalog_id = parts
            kind = "tv" if kind == "series" else kind
            if kind not in ("movie", "tv"):
                self.send_data(404, "application/json", b'{"metas":[]}', cors=True)
                return
            with closing(db.connect()) as connection:
                body = addon.catalog(connection, kind, catalog_id)
            self.send_data(200, "application/json", json.dumps(body).encode(), cors=True)
        elif path.path.startswith("/stremio/meta/") and path.path.endswith(".json"):
            parts = path.path[len("/stremio/meta/"):-len(".json")].split("/")
            if len(parts) != 2:
                self.send_data(404, "application/json", b"{}", cors=True)
                return
            kind, meta_id = parts
            kind = "tv" if kind == "series" else kind
            try:
                body = addon.meta(db.connect(), kind, meta_id)
            except ValueError:
                body = {}
            self.send_data(404 if not body else 200, "application/json", json.dumps(body).encode(), cors=True)
        elif path.path == "/stremio/manifest.json":
            self.send_data(200, "application/json", json.dumps(addon.manifest()).encode(), cors=True)
        elif path.path.startswith("/stremio/stream/movie/") and path.path.endswith(".json"):
            imdb_id = path.path[len("/stremio/stream/movie/"):-len(".json")]
            try:
                body = addon.streams(imdb_id)
            except ValueError:
                self.send_data(404, "application/json", b'{"streams":[]}', cors=True)
                return
            except (OSError, RuntimeError, urllib.error.URLError) as error:
                self.log_error("Add-on lookup failed: %s", error)
                body = {"streams": []}
            self.send_data(200, "application/json", json.dumps(body).encode(), cors=True)
        else:
            self.send_data(404, "text/plain", b"Not found")

    def record_event(self) -> None:
        """Watch marks from the Fire TV agent. Authenticated with a shared token."""
        token = os.environ.get("TVSHELF_TOKEN", "")
        if not token or self.headers.get("X-TV-Shelf-Token") != token:
            self.send_data(403, "application/json", b'{"error":"Forbidden"}')
            return
        if self.headers.get_content_type() != "application/json":
            self.send_data(415, "application/json", b'{"error":"Expected JSON"}')
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 4096:
                raise ValueError("Invalid request length")
            payload = json.loads(self.rfile.read(length))
        except (ValueError, json.JSONDecodeError):
            self.send_data(400, "application/json", b'{"error":"Invalid request"}')
            return
        if not isinstance(payload, dict):
            self.send_data(400, "application/json", b'{"error":"Invalid request"}')
            return
        kind = payload.get("type", "movie")
        if kind not in ("movie", "tv"):
            self.send_data(400, "application/json", b'{"error":"Unknown type"}')
            return
        tmdb_id = payload.get("tmdb_id")
        attributed = False
        if type(tmdb_id) is not int:
            # No title: the television is playing something we did not open from
            # here. If a title was opened recently for this app, that is it.
            tmdb_id = pending_watch(payload.get("provider"))
            if tmdb_id is None:
                self.send_data(200, "application/json", b'{"ok":true,"attributed":false}')
                return
            attributed = True
        title = payload.get("title")
        if not title:
            with closing(db.connect()) as connection:
                row = connection.execute(
                    "SELECT title FROM titles WHERE type=? AND tmdb_id=?", (kind, tmdb_id)).fetchone() \
                    or connection.execute(
                    "SELECT title FROM candidates WHERE type=? AND tmdb_id=?", (kind, tmdb_id)).fetchone()
            title = row["title"] if row else None
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(db.connect()) as connection:
            with connection:
                connection.execute(
                    """INSERT INTO watched_titles (type, tmdb_id, watched_at) VALUES (?,?,?)
                       ON CONFLICT(type, tmdb_id) DO UPDATE SET watched_at=excluded.watched_at""",
                    (kind, tmdb_id, stamp))
                connection.execute(
                    """INSERT INTO history (source, started_at, title, detail, type, tmdb_id)
                       VALUES (?,?,?,?,?,?)""",
                    ("Fire TV", stamp, title or "Watched on the Fire TV",
                     "Automatic capture" if not attributed else "Automatic capture (attributed)",
                     kind, tmdb_id))
                connection.execute("DELETE FROM watchlist WHERE type=? AND tmdb_id=?", (kind, tmdb_id))
                connection.execute("DELETE FROM pending_watches WHERE type=? AND tmdb_id=?", (kind, tmdb_id))
        self.send_data(200, "application/json", b'{"ok":true}')

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/event":
            self.record_event()
            return
        host, port = self.server.server_address[:2]
        expected = f"{host}:{port}"
        allowed = ("/api/open", "/api/preference", "/api/watched", "/api/watchlist")
        if path not in allowed:
            self.send_data(403, "text/plain", b"Forbidden")
            return
        # Same-origin check: a browser may only drive the service from the page it
        # loaded. The Origin header has to match the Host header, which keeps working
        # behind a reverse proxy. A request without an Origin is not from a browser
        # page, and the JSON content type requirement below makes it harmless.
        origin = self.headers.get("Origin")
        host_header = self.headers.get("Host", "")
        if origin and urlsplit(origin).netloc != host_header:
            self.send_data(403, "text/plain", b"Forbidden")
            return
        if self.headers.get_content_type() != "application/json":
            self.send_data(415, "text/plain", b"Expected JSON")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 4096:
                raise ValueError("Invalid request length")
            payload = json.loads(self.rfile.read(length))
            if self.path == "/api/preference":
                save_preference(payload)
                self.send_data(200, "application/json", b'{"ok":true}')
                return
            if self.path == "/api/watched":
                save_watched(payload)
                self.send_data(200, "application/json", b'{"ok":true}')
                return
            if self.path == "/api/watchlist":
                body = save_watchlist(payload)
                self.send_data(200, "application/json", json.dumps(body).encode())
                return
            if not isinstance(payload, dict) or type(payload.get("id")) is not int or not isinstance(payload.get("provider"), str):
                raise ValueError("Invalid request")
            kind = payload.get("type", "movie")
            if kind != "movie":
                raise ValueError("Opening a series on a subscription app is not supported yet")
            with closing(db.connect()) as connection:
                movie = connection.execute(
                    """SELECT t.title FROM titles t JOIN availability a ON t.type=a.type AND t.tmdb_id=a.tmdb_id
                       WHERE t.tmdb_id=? AND a.provider=?""", (payload["id"], payload["provider"])
                ).fetchone()
            if not movie:
                raise ValueError("Movie is not listed for that service")
            # Remember that this title is about to be opened. The television does
            # not say what it is playing, so this is how a watch gets attributed.
            with closing(db.connect()) as connection:
                with connection:
                    connection.execute(
                        """INSERT INTO pending_watches (type, tmdb_id, title, provider, opened_at)
                           VALUES (?,?,?,?,?)
                           ON CONFLICT(type, tmdb_id) DO UPDATE SET provider=excluded.provider,
                               opened_at=excluded.opened_at""",
                        (kind, payload["id"], movie["title"], payload["provider"],
                         datetime.now(timezone.utc).isoformat(timespec="seconds")))
            tv.open_title(payload["id"], movie["title"], payload["provider"])
            self.send_data(200, "application/json", b'{"ok":true}')
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            self.send_data(400, "application/json", json.dumps({"error": str(error)}).encode())
        except (OSError, urllib.error.URLError, subprocess.TimeoutExpired) as error:
            self.log_error("Could not open movie: %s", error)
            self.send_data(502, "application/json", b'{"error":"Could not reach the streaming service or Fire TV; the TV may have opened the title"}')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=config()["host"])
    parser.add_argument("--port", type=int, default=config()["port"])
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        print(f"Listening on {args.host}:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
