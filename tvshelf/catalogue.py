"""Build the local catalogue from TMDB's watch-provider data (sourced from JustWatch) for India."""

import argparse
import http.client
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .config import languages, regions, subscriptions
from .providers import match_subscriptions

API = "https://api.themoviedb.org/3"
ENV_FILES = [Path.home() / ".config" / "tv-shelf" / "env", Path(__file__).resolve().parent.parent / ".env"]


def ipv4_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    last_error = None
    for _, _, _, _, resolved in socket.getaddrinfo(address[0], address[1], socket.AF_INET, socket.SOCK_STREAM):
        try:
            return socket.create_connection(resolved, timeout, source_address)
        except OSError as error:
            last_error = error
    if last_error:
        raise last_error
    raise OSError(f"No IPv4 address for {address[0]}")


class IPv4HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = ipv4_connection


class IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(IPv4HTTPSConnection, request, context=self._context)


def load_env() -> None:
    for env_file in ENV_FILES:
        if not env_file.exists():
            continue
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip('"'))


class Tmdb:
    def __init__(self, token: str | None = None, api_key: str | None = None):
        self.token = token
        self.api_key = api_key
        self.opener = urllib.request.build_opener(IPv4HTTPSHandler()) if os.environ.get("TVSHELF_IPV4") == "1" else urllib.request.build_opener()
        if not (token or api_key):
            raise SystemExit("Set TMDB_TOKEN (API read access token) or TMDB_API_KEY in ~/.config/tv-shelf/env")

    def get(self, path: str, attempts: int = 5, **params) -> dict:
        if self.api_key and not self.token:
            params["api_key"] = self.api_key
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        for attempt in range(attempts):
            try:
                with self.opener.open(urllib.request.Request(url, headers=headers), timeout=30) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                if error.code == 429 or error.code >= 500:
                    time.sleep(2 ** attempt)
                    continue
                raise
            except urllib.error.URLError:
                time.sleep(2 ** attempt)
        raise RuntimeError(f"TMDB request kept failing: {path}")


def discover(tmdb: Tmdb, provider_id: int, language: str, max_pages: int, kind: str = "movie",
             region: str | None = None) -> tuple[list[dict], bool]:
    """Page through a provider's catalogue for one language."""
    region = region or regions()[0]
    page, total_pages = 1, 1
    results: list[dict] = []
    while page <= min(total_pages, max_pages, 500):
        data = tmdb.get(
            f"/discover/{kind}",
            watch_region=region,
            with_watch_providers=provider_id,
            with_watch_monetization_types="flatrate",
            with_original_language=language,
            sort_by="popularity.desc",
            include_adult="false",
            page=page,
        )
        total_pages = data.get("total_pages", 1)
        results.extend(data.get("results", []))
        page += 1
    return results, total_pages <= min(max_pages, 500)


def upsert_title(connection, kind: str, movie: dict, genre_names: dict[int, str], now: str) -> None:
    release_date = movie.get("release_date") or movie.get("first_air_date") or None
    title = movie.get("title") or movie.get("name") or movie.get("original_title") or "Untitled"
    original_title = movie.get("original_title") or movie.get("original_name")
    connection.execute(
        """INSERT INTO titles (type, tmdb_id, title, original_title, language, release_date, year, overview,
                               rating, votes, popularity, genres, poster, seasons, episodes, origin_country,
                               updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(type, tmdb_id) DO UPDATE SET title=excluded.title, original_title=excluded.original_title,
               language=excluded.language, release_date=excluded.release_date, year=excluded.year,
               overview=excluded.overview, rating=excluded.rating, votes=excluded.votes,
               popularity=excluded.popularity, genres=excluded.genres, poster=excluded.poster,
               seasons=excluded.seasons, episodes=excluded.episodes, origin_country=excluded.origin_country,
               updated_at=excluded.updated_at""",
        (
            kind, movie["id"], title, original_title,
            movie.get("original_language"), release_date, int(release_date[:4]) if release_date else None,
            movie.get("overview"), movie.get("vote_average"), movie.get("vote_count"), movie.get("popularity"),
            ", ".join(genre_names.get(genre_id, "") for genre_id in movie.get("genre_ids", []) if genre_id in genre_names),
            movie.get("poster_path"), movie.get("number_of_seasons"), movie.get("number_of_episodes"),
            ", ".join(movie.get("origin_country") or []), now,
        ),
    )


def build(connection, tmdb: Tmdb, max_pages: int = 500, log=print, kinds=("movie", "tv")) -> dict[str, int]:
    counts: dict[str, int] = {}
    for kind in kinds:
        counts.update(build_kind(connection, tmdb, kind, max_pages, log))
    return counts


def build_kind(connection, tmdb: Tmdb, kind: str, max_pages: int = 500, log=print) -> dict[str, int]:
    region = regions()[0]
    providers = tmdb.get(f"/watch/providers/{kind}", watch_region=region)["results"]
    matched = match_subscriptions(providers)
    missing = sorted(set(subscriptions()) - set(matched))
    if missing:
        log(f"TMDB has no India listing for {kind}: {', '.join(missing)}")
    genre_names = {item["id"]: item["name"] for item in tmdb.get(f"/genre/{kind}/list")["genres"]}
    run_started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    counts: dict[str, int] = {}
    for subscription, provider_id in matched.items():
        items: list[dict] = []
        complete = True
        for language in languages():
            batch, language_complete = discover(tmdb, provider_id, language, max_pages, kind, region)
            items.extend(batch)
            complete = complete and language_complete
        with connection:
            for item in items:
                upsert_title(connection, kind, item, genre_names, run_started)
                connection.execute(
                    """INSERT INTO availability (type, tmdb_id, provider, seen_at) VALUES (?,?,?,?)
                       ON CONFLICT(type, tmdb_id, provider) DO UPDATE SET seen_at=excluded.seen_at""",
                    (kind, item["id"], subscription, run_started),
                )
            if complete:
                connection.execute("DELETE FROM availability WHERE type=? AND provider=? AND seen_at<?",
                                   (kind, subscription, run_started))
        counts[subscription] = len(items)
        log(f"{kind}/{subscription}: {len(items)} titles"
            + ("" if complete else " (partial; old entries retained)"))
    connection.execute("DELETE FROM titles WHERE type=? AND tmdb_id NOT IN "
                       "(SELECT tmdb_id FROM availability WHERE type=?)", (kind, kind))
    connection.commit()
    return {f"{kind}:{key}": value for key, value in counts.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(db.DEFAULT_DB))
    parser.add_argument("--max-pages", type=int, default=500, help="Pages per provider and language (20 movies each)")
    args = parser.parse_args(argv)
    load_env()
    tmdb = Tmdb(os.environ.get("TMDB_TOKEN"), os.environ.get("TMDB_API_KEY"))
    counts = build(db.connect(args.db), tmdb, args.max_pages)
    return 0 if counts else 1


if __name__ == "__main__":
    sys.exit(main())
