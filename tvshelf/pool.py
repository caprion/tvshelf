"""Build the candidate pool the recommender chooses from.

The catalogue only holds films that are on our streaming subscriptions. That is the
wrong universe for recommendations: the household watches through Stremio add-ons, so
almost everything is reachable. This module assembles a pool from

* TMDB's own "recommendations" and "similar" endpoints, seeded from the titles that
  were liked and watched,
* trending and top-rated lists for India,
* and the subscription catalogue itself,

for films *and* series, then stores enough metadata (genres, keywords, the people
behind it) for the taste model to reason about.
"""

from __future__ import annotations

import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .catalogue import Tmdb

DETAIL_EXTRA = "credits,keywords"
SEED_LIMIT = 20          # how many liked/watched titles seed the discovery
DETAIL_LIMIT = int(os.environ.get("TVSHELF_DETAIL_LIMIT", "1200"))  # candidates per type with full metadata
FRESH_HOURS = int(os.environ.get("TVSHELF_POOL_FRESH_HOURS", "20"))  # do not refetch a source this often


def _source_is_fresh(connection: sqlite3.Connection, key: str) -> bool:
    """Sources are fetched at most once a day, so the nightly run is cheap."""
    row = connection.execute("SELECT value FROM settings WHERE key=?", (f"pool:{key}",)).fetchone()
    if row is None:
        return False
    try:
        stamp = datetime.fromisoformat(row["value"])
    except ValueError:
        return False
    age = datetime.now(timezone.utc) - stamp
    return age.total_seconds() < FRESH_HOURS * 3600


def _mark_source(connection: sqlite3.Connection, key: str) -> None:
    with connection:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"pool:{key}", now_iso()))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _genre_names(tmdb: Tmdb, kind: str) -> dict[int, str]:
    key = "movie" if kind == "movie" else "tv"
    data = tmdb.get(f"/genre/{key}/list")
    return {item["id"]: item["name"] for item in data.get("genres", [])}


def _people(detail: dict) -> str:
    credits = detail.get("credits") or {}
    names = [c.get("name") for c in (credits.get("cast") or [])[:6] if c.get("name")]
    names += [c.get("name") for c in (credits.get("crew") or [])
              if c.get("job") in ("Director", "Writer") and c.get("name")][:3]
    return ", ".join(dict.fromkeys(names))


def _named(detail: dict, jobs: tuple[str, ...], limit: int) -> str:
    """Names of the people in specific roles: Director, Writer, Creator, Producer."""
    crew = (detail.get("credits") or {}).get("crew") or []
    names = []
    for person in crew:
        if person.get("job") in jobs and person.get("name"):
            names.append(person["name"])
    return ", ".join(list(dict.fromkeys(names))[:limit])


def _cast(detail: dict, limit: int = 8) -> str:
    cast = (detail.get("credits") or {}).get("cast") or []
    return ", ".join(dict.fromkeys(
        person["name"] for person in cast[:limit] if person.get("name")))


def _collection(detail: dict) -> str:
    collection = detail.get("belongs_to_collection")
    if isinstance(collection, dict):
        return collection.get("name") or ""
    return ""


def upsert_candidate(connection: sqlite3.Connection, kind: str, item: dict,
                      detail: dict | None = None, origin: str = "", seeds: list[int] | None = None) -> None:
    """Store one candidate. ``detail`` is the full TMDB payload when we have it."""
    source = detail or item
    title = source.get("title") or source.get("name") or item.get("title") or item.get("name") or ""
    if not title:
        return
    release_date = source.get("release_date") or source.get("first_air_date") or item.get("release_date") \
        or item.get("first_air_date")
    year = None
    if release_date:
        try:
            year = int(release_date[:4])
        except ValueError:
            year = None
    genres = ""
    if detail is not None:
        genres = ", ".join(g["name"] for g in detail.get("genres") or [])
    else:
        names = GENRE_NAMES.get(kind, {})
        ids = item.get("genre_ids") or []
        if names:
            genres = ", ".join(names.get(g, "") for g in ids if g in names)
    keywords = ""
    if detail is not None:
        # TMDB returns {"keywords": {"keywords": [...]}} for the append_to_response form
        # and {"keywords": {"results": [...]}} for the standalone endpoint.
        block = detail.get("keywords") or {}
        names = block.get("results") or block.get("keywords") or []
        keywords = ", ".join(k.get("name", "") for k in names[:20] if k.get("name"))
    people = _people(detail) if detail is not None else ""
    starring = _cast(detail) if detail is not None else ""
    directors = _named(detail, ("Director",), 3) if detail is not None else ""
    writers = _named(detail, ("Writer", "Screenplay", "Story"), 3) if detail is not None else ""
    creators = _named(detail, ("Creator", "Original Story Creator"), 3) if detail is not None else ""
    collection = _collection(detail) if detail is not None else ""
    country = source.get("origin_country") or []
    if isinstance(country, str):
        country = [country]
    with connection:
        connection.execute(
            """INSERT INTO candidates (type, tmdb_id, title, original_title, overview, year, release_date,
                                       language, genres, keywords, people, starring, directors, writers, creators,
                                       collection, runtime, rating, votes, popularity, poster, seasons, episodes,
                                       origin_country, origin, seeds, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(type, tmdb_id) DO UPDATE SET
                   title=excluded.title, original_title=excluded.original_title, overview=excluded.overview,
                   year=excluded.year, release_date=excluded.release_date, language=excluded.language,
                   genres=excluded.genres, keywords=excluded.keywords, people=excluded.people,
                   starring=excluded.starring, directors=excluded.directors, writers=excluded.writers,
                   creators=excluded.creators, collection=excluded.collection,
                   runtime=excluded.runtime, rating=excluded.rating, votes=excluded.votes,
                   popularity=excluded.popularity, poster=excluded.poster, seasons=excluded.seasons,
                   episodes=excluded.episodes, origin_country=excluded.origin_country,
                   origin=excluded.origin, seeds=excluded.seeds, updated_at=excluded.updated_at""",
            (kind, item["id"], title, source.get("original_title") or source.get("original_name"),
             source.get("overview"), year, release_date, source.get("original_language"),
             genres, keywords, people, starring, directors, writers, creators, collection,
             source.get("runtime"), source.get("vote_average"),
             source.get("vote_count"), source.get("popularity"), source.get("poster_path"),
             source.get("number_of_seasons"), source.get("number_of_episodes"), ", ".join(country),
             origin, json.dumps(seeds or []), now_iso()))
        if detail is not None:
            connection.execute("DELETE FROM credits WHERE type=? AND tmdb_id=?", (kind, item["id"]))
            rows = []
            for person in (detail.get("credits") or {}).get("cast", [])[:25]:
                rows.append((kind, item["id"], person.get("id"), person.get("name"), None, "Acting",
                             person.get("order", 0)))
            for person in (detail.get("credits") or {}).get("crew", [])[:25]:
                rows.append((kind, item["id"], person.get("id"), person.get("name"), person.get("job"),
                             person.get("department"), 0))
            connection.executemany(
                """INSERT OR REPLACE INTO credits (type, tmdb_id, person_id, name, job, department, ord)
                   VALUES (?,?,?,?,?,?,?)""", rows)


GENRE_NAMES: dict[str, dict[int, str]] = {}


def _seed_titles(connection: sqlite3.Connection) -> dict[str, list[int]]:
    """The titles that seed discovery: what was liked and what was watched."""
    seeds: dict[str, list[int]] = {"movie": [], "tv": []}
    for row in connection.execute("SELECT type, tmdb_id FROM preferences WHERE rating=1"):
        if row["type"] not in seeds:
            seeds[row["type"]] = []
        if row["tmdb_id"] not in seeds[row["type"]]:
            seeds[row["type"]].append(row["tmdb_id"])
    for row in connection.execute("SELECT type, tmdb_id FROM watched_titles"):
        if row["type"] not in seeds:
            seeds[row["type"]] = []
        if row["tmdb_id"] not in seeds[row["type"]]:
            seeds[row["type"]].append(row["tmdb_id"])
    for kind in list(seeds):
        seeds[kind] = seeds[kind][:SEED_LIMIT]
    return seeds


def _discover(tmdb: Tmdb, kind: str, **params) -> list[dict]:
    out: list[dict] = []
    page = 1
    while page <= 6:
        data = tmdb.get(f"/discover/{kind}", page=page, include_adult="false", **params)
        results = data.get("results", [])
        out.extend(results)
        if len(results) < 20:
            break
        page += 1
    return out


def gather(connection: sqlite3.Connection, tmdb: Tmdb, log=print) -> dict[str, int]:
    """Refresh the candidate pool. Returns how many candidates exist per type."""
    global GENRE_NAMES
    for kind in ("movie", "tv"):
        GENRE_NAMES[kind] = _genre_names(tmdb, kind)
    seeds = _seed_titles(connection)
    counts: dict[str, int] = {}

    for kind in ("movie", "tv"):
        found: dict[int, dict] = {}

        def remember(items, origin, seed_ids=None):
            for item in items:
                if item.get("id") and item.get("id") not in found:
                    found[item["id"]] = {"item": item, "origin": origin, "seeds": seed_ids or []}

        try:
            remember(tmdb.get(f"/trending/{kind}/week").get("results", []), "trending")
        except Exception as error:
            log(f"  trending {kind} failed: {error}")
        for seed_id in seeds.get(kind, []):
            for path, origin in ((f"/{kind}/{seed_id}/recommendations", "recommended"),
                                 (f"/{kind}/{seed_id}/similar", "similar")):
                key = f"seed:{kind}:{seed_id}:{origin}"
                if _source_is_fresh(connection, key):
                    continue
                try:
                    remember(tmdb.get(path).get("results", []), origin, [seed_id])
                except Exception:
                    continue
                _mark_source(connection, key)
        for key, origin, params in (
                ("acclaimed:IN", "acclaimed", dict(sort_by="vote_average.desc", vote_count_gte=300,
                                                   region="IN", with_watch_monetization_types="flatrate,free")),
                ("popular:IN", "popular", dict(sort_by="popularity.desc", region="IN",
                                                with_watch_monetization_types="flatrate,free")),
                ("acclaimed:WORLD", "acclaimed", dict(sort_by="vote_average.desc", vote_count_gte=1500)),
                ("popular:WORLD", "popular", dict(sort_by="popularity.desc", vote_count_gte=500)),
        ):
            source_key = f"discover:{kind}:{key}"
            if _source_is_fresh(connection, source_key):
                continue
            try:
                remember(_discover(tmdb, kind, **params), origin)
            except Exception as error:
                log(f"  {key} {kind} failed: {error}")
                continue
            _mark_source(connection, source_key)

        # The subscription catalogue is a candidate source too.
        for row in connection.execute("SELECT tmdb_id FROM titles WHERE type=?", (kind,)):
            found.setdefault(row["tmdb_id"], {"item": {"id": row["tmdb_id"]}, "origin": "subscription",
                                              "seeds": []})
        # The seeds themselves carry the taste signal, so their own metadata is needed.
        for seed_id in seeds.get(kind, []):
            found.setdefault(seed_id, {"item": {"id": seed_id}, "origin": "seed", "seeds": []})

        # Anything already known but still missing its metadata is fetched too.
        for row in connection.execute(
                """SELECT type, tmdb_id FROM candidates WHERE keywords IS NULL OR keywords = ''
                   OR starring IS NULL OR starring = ''"""):
            found.setdefault(row["tmdb_id"], {"item": {"id": row["tmdb_id"]}, "origin": "backfill",
                                              "seeds": []})

        log(f"{kind}: {len(found)} candidates found")
        entries = list(found.items())
        seed_ids = set(seeds.get(kind, []))
        seeds_first = [entry for entry in entries if entry[0] in seed_ids]

        def needs_detail(entry) -> bool:
            tmdb_id, payload = entry
            if payload["origin"] != "subscription":
                return True
            row = connection.execute(
                "SELECT keywords, people, starring, directors FROM candidates WHERE type=? AND tmdb_id=?",
                (kind, tmdb_id)).fetchone()
            return row is None or not row["keywords"] or not (row["starring"] or row["directors"])

        rest = [entry for entry in entries if entry[0] not in seed_ids and needs_detail(entry)]
        entries = seeds_first + rest[:DETAIL_LIMIT]

        def enrich(entry):
            tmdb_id, payload = entry
            try:
                return tmdb_id, tmdb.get(f"/{kind}/{tmdb_id}", append_to_response=DETAIL_EXTRA)
            except Exception:
                return tmdb_id, None

        with ThreadPoolExecutor(max_workers=4) as pool:
            for tmdb_id, detail in pool.map(enrich, entries):
                entry = found[tmdb_id]
                upsert_candidate(connection, kind, entry["item"], detail=detail,
                                 origin=entry["origin"], seeds=entry["seeds"])
        connection.commit()
        counts[kind] = connection.execute(
            "SELECT COUNT(*) FROM candidates WHERE type=?", (kind,)).fetchone()[0]
        log(f"{kind}: {counts[kind]} candidates stored")
    return counts
