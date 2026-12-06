"""Semantic fingerprints for every title.

The token fingerprint (genres, keywords, people) is good at "same people, same genre".
It is bad at "same feeling": a heist thriller and a slow-burn crime drama share no
tokens, yet they are the same taste. Embeddings close that gap.

The embedding provider is chosen at runtime and can be overridden:

    TVSHELF_EMBED_PROVIDER=gemini|voyage|openai

Gemini's batch endpoint is the fastest and the most generous with rate limits, so it
is the default when the key is present; Voyage is the fallback, OpenAI the last resort.
Without any key the recommender falls back to token similarity and keeps working.

    python -m tvshelf.embed --build
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

VOYAGE_URL = "https://api.voyageai.com/v1/embeddings"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents"
OPENAI_URL = "https://api.openai.com/v1/embeddings"
MODEL = os.environ.get("TVSHELF_VOYAGE_MODEL", "voyage-3-large")
GEMINI_MODEL = os.environ.get("TVSHELF_GEMINI_MODEL", "gemini-embedding-001")
OPENAI_MODEL = os.environ.get("TVSHELF_OPENAI_MODEL", "text-embedding-3-small")
DIM = int(os.environ.get("TVSHELF_EMBED_DIM", "768"))
PROVIDER = os.environ.get("TVSHELF_EMBED_PROVIDER", "auto")
BATCH = int(os.environ.get("TVSHELF_VOYAGE_BATCH", "48"))
MIN_INTERVAL = float(os.environ.get("TVSHELF_VOYAGE_INTERVAL", "1.1"))  # requests per second
_last_call = 0.0

try:  # numpy is a nice-to-have, not a requirement
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None


def profile_text(row) -> str:
    """The text that represents a title to the embedding model.

    A title and a genre list make a poor fingerprint: a heist thriller and a
    slow-burn crime drama share no tokens. So the profile carries the things that
    actually predict taste — who made it, who stars in it, the tone words, the
    shape of the story, the era, the language and how it was received.
    """
    kind = "film" if row["type"] == "movie" else "television series"
    genres = ", ".join(g.strip() for g in (row["genres"] or "").split(",") if g.strip())
    keywords = ", ".join(k.strip() for k in (row["keywords"] or "").split(",") if k.strip())
    cast = row["starring"] if "starring" in row.keys() else ""
    directors = row["directors"] if "directors" in row.keys() else ""
    writers = row["writers"] if "writers" in row.keys() else ""
    creators = row["creators"] if "creators" in row.keys() else ""
    collection = row["collection"] if "collection" in row.keys() else ""
    year = row["year"] or ""
    language = row["language"] or ""
    country = row["origin_country"] if "origin_country" in row.keys() else ""
    runtime = row["runtime"] or ""
    rating = row["rating"] or 0
    votes = row["votes"] or 0
    overview = (row["overview"] or "")[:1200]
    bits = [
        f"Title: {row['title']} ({year})",
        f"Type: {kind}",
        f"Genres: {genres}",
    ]
    if keywords:
        bits.append(f"Themes and keywords: {keywords}")
    if cast:
        bits.append(f"Starring: {cast}")
    if directors:
        bits.append(f"Directed by: {directors}")
    if writers:
        bits.append(f"Written by: {writers}")
    if creators:
        bits.append(f"Created by: {creators}")
    if collection:
        bits.append(f"Part of the {collection} collection")
    if country:
        bits.append(f"Country of origin: {country}")
    if language:
        bits.append(f"Original language: {language}")
    if runtime:
        bits.append(f"Running time: {runtime} minutes")
    if kind == "television series" and row["seasons"]:
        bits.append(f"Seasons: {row['seasons']}, episodes: {row['episodes']}")
    if rating and votes:
        bits.append(f"Received: {rating:.1f} out of 10 from {votes:,} viewers")
    bits.append(f"Plot: {overview}")
    return "\n".join(bit for bit in bits if bit.split(":", 1)[-1].strip())


def _key() -> str | None:
    from .catalogue import load_env
    load_env()
    for name in ("GEMINI_API_KEY", "VOYAGE_API_KEY", "OPENAI_API_KEY"):
        if os.environ.get(name):
            return os.environ[name]
    return None


def provider() -> str:
    """Which embedding backend to use."""
    if PROVIDER != "auto":
        return PROVIDER
    from .catalogue import load_env
    load_env()
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("VOYAGE_API_KEY"):
        return "voyage"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return "none"


def _gemini(texts: list[str], key: str, model: str = GEMINI_MODEL) -> list[list[float]]:
    requests = [{"model": f"models/{model}",
                 "content": {"parts": [{"text": text}]},
                 "outputDimensionality": DIM} for text in texts]
    payload = json.dumps({"requests": requests}).encode()
    url = f"{GEMINI_URL}?key={key}"
    request = urllib.request.Request(url, payload, {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.load(response)
    return [item["values"] for item in data["embeddings"]]


def _openai(texts: list[str], key: str, model: str = OPENAI_MODEL) -> list[list[float]]:
    payload = json.dumps({"model": model, "input": texts}).encode()
    request = urllib.request.Request(
        OPENAI_URL, payload,
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.load(response)
    ordered = sorted(data["data"], key=lambda item: item["index"])
    return [item["embedding"] for item in ordered]


def embed(texts: list[str], model: str = MODEL) -> list[list[float]]:
    """Embed a batch, throttled and with backoff: hosted APIs rate-limit hard."""
    global _last_call
    if not texts:
        return []
    key = _key()
    if not key:
        raise RuntimeError("no embedding key available (GEMINI_API_KEY, VOYAGE_API_KEY, OPENAI_API_KEY)")
    backend = provider()
    if backend == "none":
        raise RuntimeError("no embedding provider configured")
    payload = json.dumps({"model": model, "input": texts}).encode()
    for attempt in range(6):
        gap = time.time() - _last_call
        if gap < MIN_INTERVAL:
            time.sleep(MIN_INTERVAL - gap)
        try:
            if backend == "gemini":
                vectors = _gemini(texts, key)
            elif backend == "openai":
                vectors = _openai(texts, key)
            else:
                request = urllib.request.Request(
                    VOYAGE_URL, payload,
                    {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(request, timeout=180) as response:
                    data = json.load(response)
                ordered = sorted(data["data"], key=lambda item: item["index"])
                vectors = [item["embedding"] for item in ordered]
            _last_call = time.time()
            return vectors
        except urllib.error.HTTPError as error:
            _last_call = time.time()
            if error.code in (429, 500, 502, 503, 504) and attempt < 5:
                wait = min(60, 2 ** (attempt + 1))
                print(f"  {backend} said {error.code}, waiting {wait}s")
                time.sleep(wait)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as error:
            _last_call = time.time()
            if attempt < 5:
                time.sleep(2 ** (attempt + 1))
                continue
            raise RuntimeError(f"{backend} unreachable: {error}") from error
    raise RuntimeError("the embedding provider kept refusing the batch")


def pack(vector: list[float]) -> bytes:
    if _np is not None:
        return _np.asarray(vector, dtype=_np.float32).tobytes()
    import struct
    return struct.pack(f"{len(vector)}f", *vector)


def unpack(blob: bytes) -> list[float]:
    import struct
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


def build(connection: sqlite3.Connection, limit: int | None = None, log=print) -> int:
    """Embed every candidate that has no vector yet (or whose profile changed)."""
    rows = list(connection.execute(
        "SELECT * FROM candidates WHERE overview != '' OR genres != '' ORDER BY popularity DESC"))
    if limit:
        rows = rows[:limit]
    import hashlib
    pending = []
    for row in rows:
        text = profile_text(row)
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
        existing = connection.execute(
            "SELECT profile_hash FROM embeddings WHERE type=? AND tmdb_id=?",
            (row["type"], row["tmdb_id"])).fetchone()
        if existing and existing["profile_hash"] == digest:
            continue
        pending.append((row["type"], row["tmdb_id"], text, digest))
    if not pending:
        log("every candidate is embedded")
        return 0
    backend = provider()
    log(f"embedding {len(pending)} titles with {backend}")
    done = 0
    size = 100 if backend == "gemini" else BATCH
    for index in range(0, len(pending), size):
        chunk = pending[index:index + size]
        try:
            vectors = embed([text for _, _, text, _ in chunk])
        except (urllib.error.URLError, RuntimeError) as error:
            log(f"embedding failed: {error}")
            break
        for (type_, tmdb_id, _, digest), vector in zip(chunk, vectors):
            connection.execute(
                """INSERT INTO embeddings (type, tmdb_id, model, dim, profile_hash, vec)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(type, tmdb_id) DO UPDATE SET
                   model=excluded.model, dim=excluded.dim, profile_hash=excluded.profile_hash,
                   vec=excluded.vec""",
                (type_, tmdb_id, f"{backend}:{DIM}", len(vector), digest, pack(vector)))
        connection.commit()
        done += len(chunk)
        log(f"  embedded {done}/{len(pending)}")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)
    from . import db
    connection = db.connect()
    if args.build or not args.limit:
        build(connection, args.limit)
    connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
