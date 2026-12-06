"""Stremio add-on that adds "Watch on <service>" buttons for our India subscriptions."""

import os
import re
import urllib.error
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import db, recommend, tv
from .catalogue import Tmdb, load_env
from .config import addon as addon_config, subscriptions

IMDB_ID = re.compile(r"^tt\d{1,10}$")
LINK_TTL = timedelta(days=7)
MISS_TTL = timedelta(days=1)
def homepages() -> dict[str, str]:
    """Subscription name -> the service's site, for the fallback button."""
    return {name: info.get("homepage") for name, info in subscriptions().items() if info.get("homepage")}

def manifest() -> dict:
    """The add-on manifest. Identity comes from the config file."""
    meta = addon_config()
    return {
        "id": meta.get("id", "org.tvshelf.addon"),
        "version": meta.get("version", "1.0.0"),
        "name": meta.get("name", "TV Shelf"),
        "description": meta.get("description", "Personal film and series recommendations."),
        "logo": meta.get("logo") or None,
        "background": meta.get("background") or None,
        "resources": [
            {"name": "stream", "types": ["movie"], "idPrefixes": ["tt"]},
            {"name": "catalog", "types": ["movie", "series"], "idPrefixes": ["tmdb"]},
            {"name": "meta", "types": ["movie", "series"], "idPrefixes": ["tmdb"]},
        ],
        "types": ["movie", "series"],
        "catalogs": [
            {"type": "movie", "id": "tvshelf-picked", "name": "Picked for you", "extra": []},
            {"type": "tv", "id": "tvshelf-picked-series", "name": "Picked for you (series)", "extra": []},
            {"type": "movie", "id": "tvshelf-hidden", "name": "Underrated films", "extra": []},
            {"type": "tv", "id": "tvshelf-hidden-series", "name": "Underrated series", "extra": []},
            {"type": "movie", "id": "tvshelf-acclaimed", "name": "Acclaimed films", "extra": []},
            {"type": "movie", "id": "tvshelf-queue", "name": "Watch later", "extra": []},
            {"type": "tv", "id": "tvshelf-queue-series", "name": "Watch later (series)", "extra": []},
        ],
        "behaviorHints": {"configurable": False, "configurationRequired": False},
    }


CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS imdb_map (imdb_id TEXT PRIMARY KEY, tmdb_id INTEGER, checked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS offer_links (
    tmdb_id INTEGER NOT NULL, provider TEXT NOT NULL, url TEXT, checked_at TEXT NOT NULL,
    PRIMARY KEY (tmdb_id, provider)
);
"""


def _fresh(checked_at: str, ttl: timedelta) -> bool:
    return datetime.now(timezone.utc) - datetime.fromisoformat(checked_at) < ttl


def android_tv_intent(url: str, package: str) -> str:
    """Turn an https link into an Android intent pinned to the provider's Fire TV app."""
    parsed = urlsplit(url)
    target = parsed.netloc + parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return f"intent://{target}#Intent;scheme=https;package={package};end"


def launcher_intent(package: str) -> str:
    return f"intent:#Intent;action=android.intent.action.MAIN;category=android.intent.category.LAUNCHER;package={package};end"


def tmdb_id_for(connection, imdb_id: str) -> int | None:
    row = connection.execute("SELECT tmdb_id, checked_at FROM imdb_map WHERE imdb_id=?", (imdb_id,)).fetchone()
    if row and (row["tmdb_id"] is not None or _fresh(row["checked_at"], MISS_TTL)):
        return row["tmdb_id"]
    load_env()
    found = Tmdb(os.environ.get("TMDB_TOKEN"), os.environ.get("TMDB_API_KEY")).get(
        f"/find/{imdb_id}", attempts=2, external_source="imdb_id"
    ).get("movie_results", [])
    tmdb_id = found[0]["id"] if found else None
    connection.execute("INSERT OR REPLACE INTO imdb_map VALUES (?, ?, ?)", (imdb_id, tmdb_id, datetime.now(timezone.utc).isoformat()))
    connection.commit()
    return tmdb_id


def link_for(connection, tmdb_id: int, title: str, provider: str) -> str | None:
    row = connection.execute("SELECT url, checked_at FROM offer_links WHERE tmdb_id=? AND provider=?", (tmdb_id, provider)).fetchone()
    if row and _fresh(row["checked_at"], LINK_TTL if row["url"] else MISS_TTL):
        return row["url"]
    try:
        url = tv.offer_url(tmdb_id, title, provider)
    except ValueError:
        url = None
    except (OSError, urllib.error.URLError):
        return row["url"] if row else None
    connection.execute("INSERT OR REPLACE INTO offer_links VALUES (?, ?, ?, ?)", (tmdb_id, provider, url, datetime.now(timezone.utc).isoformat()))
    connection.commit()
    return url


def streams(imdb_id: str) -> dict:
    if not IMDB_ID.match(imdb_id):
        raise ValueError("Invalid IMDb id")
    with closing(db.connect()) as connection:
        connection.executescript(CACHE_SCHEMA)
        tmdb_id = tmdb_id_for(connection, imdb_id)
        if tmdb_id is None:
            return {"streams": []}
        rows = connection.execute(
            "SELECT t.title, a.provider FROM titles t JOIN availability a USING (tmdb_id) WHERE t.tmdb_id=? ORDER BY a.provider",
            (tmdb_id,),
        ).fetchall()
        results = []
        for row in rows:
            provider = row["provider"]
            if provider not in homepages():
                continue
            package = subscriptions()[provider].get("package", "")
            url = link_for(connection, tmdb_id, row["title"], provider)
            if url:
                results.append({
                    "name": "TV Shelf",
                    "title": f"Watch on {provider}\nIncluded in our subscription",
                    "externalUrl": url,
                    "androidTvUrl": android_tv_intent(url, package),
                })
            else:
                results.append({
                    "name": "TV Shelf",
                    "title": f"Open {provider} app\nIncluded in our subscription, search for {row['title']}",
                    "externalUrl": homepages()[provider],
                    "androidTvUrl": launcher_intent(package),
                })
    return {"streams": results, "cacheMaxAge": 6 * 3600}


# --------------------------------------------------------------------------- catalogue rows


def _meta_for(connection, kind: str, tmdb_id: int) -> dict | None:
    """A Stremio meta object for one title."""
    row = connection.execute(
        "SELECT * FROM titles WHERE type=? AND tmdb_id=?", (kind, tmdb_id)).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT * FROM candidates WHERE type=? AND tmdb_id=?", (kind, tmdb_id)).fetchone()
    if row is None:
        return None
    genres = [g.strip() for g in (row["genres"] or "").split(",") if g.strip()]
    providers = [r["provider"] for r in connection.execute(
        "SELECT DISTINCT provider FROM availability WHERE type=? AND tmdb_id=?", (kind, tmdb_id))]
    description = row["overview"] or ""
    if providers:
        description += "\n\nOn our subscriptions: " + ", ".join(providers)
    columns = row.keys()
    backdrop = row["backdrop"] if "backdrop" in columns else None
    return {
        "id": f"tmdb:{tmdb_id}",
        "type": "movie" if kind == "movie" else "series",
        "name": row["title"],
        "poster": f"https://image.tmdb.org/t/p/w342{row['poster']}" if row["poster"] else None,
        "background": f"https://image.tmdb.org/t/p/w780{backdrop}" if backdrop else None,
        "description": description,
        "releaseInfo": str(row["year"] or ""),
        "imdbRating": round(row["rating"] or 0, 1),
        "genres": genres,
        "year": row["year"],
        "runtime": f"{row['runtime']} min" if row["runtime"] else None,
    }


def meta(connection, kind: str, meta_id: str) -> dict:
    """Meta endpoint: /stremio/meta/<type>/<id>.json"""
    raw = meta_id.split(":")[-1]
    if not raw.isdigit():
        raise ValueError("Unsupported meta id")
    return _meta_for(connection, kind, int(raw)) or {}


def catalog(connection, kind: str, catalog_id: str) -> dict:
    """Catalog endpoint: /stremio/catalog/<type>/<id>.json

    ``tvshelf-picked`` serves the cached ranking from the recommender. The other rows
    are filters over the candidate pool, so a new row is useful even before the
    recommender has learned anything.
    """
    metas: list[dict] = []
    rejected = {(row["type"], row["tmdb_id"]) for row in connection.execute(
        "SELECT type, tmdb_id FROM preferences WHERE rating=-1")}

    def rejected_row(row) -> bool:
        """Nothing the household rejected appears in any row."""
        return (kind, row["tmdb_id"]) in rejected

    if catalog_id.startswith("tvshelf-picked"):
        for item in recommend.recommendations(connection, kind, limit=60):
            if rejected_row(item):
                continue
            entry = _meta_for(connection, kind, item["tmdb_id"])
            if entry:
                entry["description"] = (entry.get("description") or "") + \
                    ("\n\n" + item["reason"] if item.get("reason") else "")
                metas.append(entry)
    elif catalog_id.startswith("tvshelf-hidden"):
        rows = connection.execute(
            """SELECT * FROM candidates WHERE type=? AND rating >= 7.2 AND votes >= 120
               AND (popularity IS NULL OR popularity < 28)
               ORDER BY rating DESC, votes DESC LIMIT 60""", (kind,)).fetchall()
        for row in rows:
            if rejected_row(row):
                continue
            entry = _meta_for(connection, kind, row["tmdb_id"])
            if entry:
                metas.append(entry)
    elif catalog_id.startswith("tvshelf-queue") or catalog_id.startswith("watchlist"):
        for item in recommend.queue(connection, kind, limit=60):
            if rejected_row(item):
                continue
            entry = _meta_for(connection, kind, item["tmdb_id"])
            if entry:
                metas.append(entry)
    elif catalog_id.startswith("tvshelf-acclaimed"):
        rows = connection.execute(
            "SELECT * FROM candidates WHERE type=? AND rating >= 7.5 AND votes >= 500"
            " ORDER BY rating DESC LIMIT 60", (kind,)).fetchall()
        for row in rows:
            if (kind, row["tmdb_id"]) in rejected:
                continue
            entry = _meta_for(connection, kind, row["tmdb_id"])
            if entry:
                metas.append(entry)
    return {"metas": metas}
