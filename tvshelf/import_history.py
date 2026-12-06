"""Import watch history from wherever it already lives.

    python -m tvshelf.import_history netflix path/to/netflix.csv --netflix-date-format mdy
    python -m tvshelf.import_history youtube path/to/watch-history.json
    python -m tvshelf.import_history trakt                 # needs TRAKT_CLIENT_ID
    python -m tvshelf.import_history tmdb --account 123456  # needs TMDB_TOKEN
    python -m tvshelf.import_history letterboxd path/to/ratings.csv
    python -m tvshelf.import_history imdb path/to/imdb.csv

Imported rows are also matched to TMDB so the recommender can learn from them: a
watched title is a positive signal even when nobody pressed a button.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .catalogue import Tmdb, load_env

TRAKT = "https://api.trakt.tv"


def import_file(connection, source: str, path: Path, netflix_date_format: str | None = None) -> int:
    if source == "netflix":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            fields = reader.fieldnames or []
            rows = list(reader)
        if not {"Date", "Title"} <= set(fields):
            raise ValueError("Netflix CSV must have Date and Title columns")
        records = []
        for row in rows:
            date = row["Date"].strip()
            try:
                date = datetime.fromisoformat(date).date().isoformat()
            except ValueError:
                if netflix_date_format not in ("mdy", "dmy"):
                    raise ValueError("Set --netflix-date-format to mdy or dmy for non-ISO dates")
                formats = ("%m/%d/%y", "%m/%d/%Y") if netflix_date_format == "mdy" else ("%d/%m/%y", "%d/%m/%Y")
                for date_format in formats:
                    try:
                        date = datetime.strptime(date, date_format).date().isoformat()
                        break
                    except ValueError:
                        continue
                else:
                    raise ValueError(f"Unrecognized Netflix date: {date}")
            records.append((source, date, row["Title"].strip(), "Date only"))
    elif source == "youtube":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, list):
            raise ValueError("YouTube Takeout JSON must contain a list")
        records = []
        for item in data:
            if not isinstance(item, dict) or not item.get("title") or not item.get("time"):
                raise ValueError("Each YouTube entry must contain title and time")
            records.append((source, item["time"], item["title"].removeprefix("Watched ").strip(), None))
    elif source == "letterboxd":
        records = []
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                title = (row.get("Name") or "").strip()
                if not title:
                    continue
                date = (row.get("Date") or "").strip() or None
                rating = (row.get("Rating") or "").strip()
                detail = f"Letterboxd rating {rating}" if rating else None
                records.append((source, date or datetime.now(timezone.utc).date().isoformat(), title, detail))
    elif source == "imdb":
        records = []
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                title = (row.get("title") or row.get("Title") or "").strip()
                if not title:
                    continue
                date = (row.get("watch_date") or row.get("Date") or "").strip() \
                    or datetime.now(timezone.utc).date().isoformat()
                rating = (row.get("your_rating") or row.get("Your Rating") or "").strip()
                records.append((source, date, title, f"IMDb rating {rating}" if rating else None))
    else:
        raise ValueError("Unsupported history source")
    if any(not title for _, _, title, _ in records):
        raise ValueError("History contains an empty title")
    before = connection.total_changes
    with connection:
        connection.executemany(
            "INSERT OR IGNORE INTO history (source, started_at, title, detail) VALUES (?, ?, ?, ?)",
            records,
        )
    return connection.total_changes - before


def _trakt(client_id: str) -> list[tuple[str, str, str, str | None]]:
    records = []
    for kind, media in (("movies", "movie"), ("shows", "tv")):
        page = 1
        while page <= 20:
            request = urllib.request.Request(
                f"{TRAKT}/sync/watched/{kind}?extended=n",
                headers={"Content-Type": "application/json", "trakt-api-version": "2",
                         "trakt-api-key": client_id},
                method="GET")
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    items = json.load(response)
            except urllib.error.HTTPError as error:
                raise ValueError(f"Trakt refused the request: {error}") from error
            for item in items:
                title = item.get("title")
                watched_at = (item.get("watched_at") or "")[:10]
                if title and watched_at:
                    records.append(("trakt", watched_at, title, media))
            if not items:
                break
            page += 1
    return records


def _tmdb_account(tmdb: Tmdb, account_id: int) -> list[tuple[str, str, str, str | None]]:
    records = []
    for kind, media in (("movies", "movie"), ("tv", "tv")):
        page = 1
        while page <= 20:
            data = tmdb.get(f"/account/{account_id}/watched/{kind}", page=page)
            results = data.get("results", [])
            for item in results:
                title = item.get("title") or item.get("name")
                watched_at = (item.get("watched_at") or "")[:10]
                if title and watched_at:
                    records.append(("tmdb", watched_at, title, media))
            if len(results) < 20:
                break
            page += 1
    return records


def import_remote(connection, source: str, account: int | None = None) -> int:
    """Trakt and TMDB account history, fetched live."""
    if source == "trakt":
        client_id = os.environ.get("TRAKT_CLIENT_ID", "")
        if not client_id:
            raise ValueError("Set TRAKT_CLIENT_ID in ~/.config/tv-shelf/env")
        records = _trakt(client_id)
    elif source == "tmdb":
        load_env()
        tmdb = Tmdb(os.environ.get("TMDB_TOKEN"), os.environ.get("TMDB_API_KEY"))
        if not account:
            raise ValueError("Pass --account with the numeric TMDB account id")
        records = _tmdb_account(tmdb, account)
    else:
        raise ValueError("Unsupported remote source")
    before = connection.total_changes
    with connection:
        connection.executemany(
            "INSERT OR IGNORE INTO history (source, started_at, title, detail) VALUES (?, ?, ?, ?)",
            records)
    return connection.total_changes - before


def link_history(connection, tmdb: Tmdb, limit: int = 500, log=print) -> int:
    """Match imported history to TMDB titles so the recommender can learn from it."""
    rows = connection.execute(
        """SELECT id, title FROM history WHERE tmdb_id IS NULL AND title IS NOT NULL
           ORDER BY started_at DESC LIMIT ?""", (limit,)).fetchall()
    linked = 0
    for row in rows:
        found = tmdb.get("/search/multi", query=row["title"], include_adult="false",
                         page=1).get("results", [])
        if not found:
            continue
        best = found[0]
        if best.get("media_type") not in ("movie", "tv"):
            continue
        type_ = "movie" if best["media_type"] == "movie" else "tv"
        with connection:
            connection.execute("UPDATE history SET type=?, tmdb_id=? WHERE id=?",
                              (type_, best["id"], row["id"]))
            connection.execute(
                """INSERT INTO taste_events (type, tmdb_id, kind, value, source, created_at)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(type, tmdb_id, kind, source) DO UPDATE SET
                   created_at=excluded.created_at""",
                (type_, best["id"], "watched", None, "history",
                 datetime.now(timezone.utc).isoformat(timespec="seconds")))
        linked += 1
    log(f"linked {linked} history entries to TMDB")
    return linked


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("netflix", "youtube", "letterboxd", "imdb", "trakt", "tmdb"))
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--netflix-date-format", choices=("mdy", "dmy"), help="Required for non-ISO Netflix dates")
    parser.add_argument("--account", type=int, help="TMDB account id, for source=tmdb")
    parser.add_argument("--link", action="store_true", help="match imported history to TMDB afterwards")
    args = parser.parse_args()
    with db.connect() as connection:
        if args.source in ("trakt", "tmdb"):
            count = import_remote(connection, args.source, args.account)
        else:
            if not args.file:
                parser.error(f"{args.source} needs a file")
            count = import_file(connection, args.source, args.file, args.netflix_date_format)
        print(f"Imported {count} new entries")
        if args.link:
            load_env()
            tmdb = Tmdb(os.environ.get("TMDB_TOKEN"), os.environ.get("TMDB_API_KEY"))
            link_history(connection, tmdb)


if __name__ == "__main__":
    main()
