"""The recommender.

The old "For you" filter counted how many genres a film shared with the titles you
liked. That is a filter, not a recommendation. This module builds a real one:

1. A candidate pool that is *not* limited to the streaming subscriptions. TMDB's
   recommendation and similarity endpoints are seeded from the titles you liked and
   watched, and joined with trending and top-rated lists, for films and series.
2. A taste profile: positive and negative tokens (genres, keywords, people, language,
   decade) collected from your likes, watch marks and imported history.
3. A score that blends similarity-to-taste, critic quality, availability, freshness
   and a popularity prior, then a greedy MMR pass so one row is not 24 variations of
   the same film.
4. A plain-English reason for every pick, so a recommendation can be argued with.

Everything is stdlib only: a nightly job refreshes it and the Fire TV reads the
cached result.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
from dataclasses import dataclass, field
from collections import Counter

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None
from datetime import datetime, timezone

from . import embed, text

W_SIMILARITY = 0.44
W_QUALITY = 0.20
W_GENRE = 0.13
W_AVAILABILITY = 0.06
W_POPULARITY = 0.07
W_FRESHNESS = 0.03
W_LANGUAGE = 0.05

# How sharply the taste signal separates candidates. 1.0 spreads it evenly; higher
# values pull the closest matches further ahead. Measured, not guessed - see
# docs/ALGORITHM.md.
TASTE_GAMMA = float(os.environ.get("TVSHELF_TASTE_GAMMA", "1.0"))
# How the taste signal is spread across the catalogue. "linear" stretches it against
# the best match; "rank" spreads it evenly by percentile. Measured on a fixed
# 90-title history: linear finds 6 of 80 hidden titles in the top 20 and a median
# rank of 70, rank finds 3 and a median of 112. See docs/ALGORITHM.md.
TASTE_MODE = os.environ.get("TVSHELF_TASTE_MODE", "linear")

BAYES_COUNT = 1500.0
BAYES_RATING = 6.8
SEEN_PENALTY = 0.90
DISLIKED_PENALTY = 1.50
QUEUE_PENALTY = 0.60
MMR_LAMBDA = 0.74


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- tokens


def tokens_of(row) -> set[str]:
    """The fingerprint of a title: genres, keywords, the people behind it, the franchise.

    Prefixes keep the roles apart, so "same director" and "same actor" are different
    kinds of evidence.
    """
    out: set[str] = set()
    columns = row.keys()
    for genre in (row["genres"] or "").split(","):
        if genre.strip():
            out.add("g:" + genre.strip().lower())
    for keyword in (row["keywords"] or "").split(","):
        if keyword.strip():
            out.add("k:" + keyword.strip().lower())
    for column, prefix in (("starring", "a:"), ("directors", "d:"), ("writers", "w:"),
                            ("creators", "cr:"), ("people", "p:")):
        if column in columns:
            for name in (row[column] or "").split(","):
                if name.strip():
                    out.add(prefix + name.strip().lower())
    if "collection" in columns:
        collection = (row["collection"] or "").strip().lower()
        if collection:
            out.add("c:" + collection)
    return out


def similarity(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    shared = len(left & right)
    if not shared:
        return 0.0
    return shared / math.sqrt(len(left) * len(right))


def bayesian(rating: float | None, votes: int | None) -> float:
    """Vote count weighted rating, so one 10/10 from 12 people cannot top a 8/10 from 9,000."""
    if not rating or not votes:
        return 0.30
    votes = float(votes)
    return (votes / (votes + BAYES_COUNT)) * float(rating) + \
           (BAYES_COUNT / (votes + BAYES_COUNT)) * BAYES_RATING


# --------------------------------------------------------------------------- taste


@dataclass
class TasteProfile:
    positive: list[tuple[int, str, set[str], float]] = field(default_factory=list)
    negative: list[tuple[int, str, set[str], float]] = field(default_factory=list)
    positive_vectors: list[tuple[int, str, list[float], float]] = field(default_factory=list)
    negative_vectors: list[tuple[int, str, list[float], float]] = field(default_factory=list)
    genres: dict[str, float] = field(default_factory=dict)
    languages: dict[str, float] = field(default_factory=dict)
    decades: dict[int, float] = field(default_factory=dict)
    seen: set[tuple[str, int]] = field(default_factory=set)
    disliked: set[tuple[str, int]] = field(default_factory=set)
    liked: set[tuple[str, int]] = field(default_factory=set)
    queued: set[tuple[str, int]] = field(default_factory=set)
    providers: set[str] = field(default_factory=set)

    @property
    def is_cold(self) -> bool:
        return not self.positive and not self.negative


def _cosine(left: list[float], right: list[float]) -> float:
    """Cosine similarity of two vectors, without numpy."""
    total = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right):
        total += a * b
        left_norm += a * a
        right_norm += b * b
    if left_norm <= 0 or right_norm <= 0:
        return 0.0
    return total / ((left_norm ** 0.5) * (right_norm ** 0.5))


def _centroid(vectors: list[tuple[int, str, list[float], float]]) -> list[float] | None:
    if not vectors:
        return None
    dim = len(vectors[0][2])
    total = [0.0] * dim
    weights = 0.0
    for _, _, vector, weight in vectors:
        weights += weight
        for index in range(min(dim, len(vector))):
            total[index] += vector[index] * weight
    if weights <= 0:
        return None
    return [value / weights for value in total]


def _vector_for(connection: sqlite3.Connection, type_: str, tmdb_id: int) -> list[float] | None:
    row = connection.execute(
        "SELECT vec FROM embeddings WHERE type=? AND tmdb_id=?", (type_, tmdb_id)).fetchone()
    if row is None:
        return None
    return embed.unpack(row["vec"])


def _tokens_for(connection: sqlite3.Connection, type_: str, tmdb_id: int) -> set[str]:
    row = connection.execute(
        "SELECT genres, keywords, people FROM candidates WHERE type=? AND tmdb_id=?",
        (type_, tmdb_id)).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT genres, keywords, people FROM titles WHERE type=? AND tmdb_id=?",
            (type_, tmdb_id)).fetchone()
    if row is None:
        return set()
    return tokens_of(row)


def build_taste(connection: sqlite3.Connection) -> TasteProfile:
    """Collect every signal we have about what the household likes and dislikes."""
    profile = TasteProfile()
    weights: list[tuple[str, int, str, float]] = []

    for row in connection.execute("SELECT type, tmdb_id, rating FROM preferences"):
        kind = "like" if row["rating"] > 0 else "dislike"
        weights.append((row["type"], row["tmdb_id"], kind, 1.0))
    for row in connection.execute("SELECT type, tmdb_id FROM watched_titles"):
        weights.append((row["type"], row["tmdb_id"], "watched", 0.65))
    for row in connection.execute("SELECT type, tmdb_id FROM taste_events WHERE kind='rated' AND value IS NOT NULL"):
        weights.append((row["type"], row["tmdb_id"], "rated", 0.0))
    for row in connection.execute("SELECT type, tmdb_id, value FROM taste_events WHERE kind='rated'"):
        if row["value"] is None:
            continue
        value = float(row["value"])
        if value >= 7:
            weights.append((row["type"], row["tmdb_id"], "like", 1.0))
        elif value >= 5:
            weights.append((row["type"], row["tmdb_id"], "watched", 0.4))
        elif value <= 3:
            weights.append((row["type"], row["tmdb_id"], "dislike", 0.9))
    # History that we managed to link to a TMDB title counts as watched.
    for row in connection.execute(
            "SELECT type, tmdb_id FROM history WHERE type IS NOT NULL AND tmdb_id IS NOT NULL"):
        weights.append((row["type"], row["tmdb_id"], "watched", 0.5))

    seen: set[tuple[str, int]] = set()
    for type_, tmdb_id, kind, weight in weights:
        key = (type_, tmdb_id)
        if kind == "watched":
            if key in seen:
                continue
            seen.add(key)
            profile.seen.add(key)
        if kind == "dislike":
            profile.disliked.add(key)
        if kind == "like":
            profile.liked.add(key)
        tokens = _tokens_for(connection, type_, tmdb_id)
        if not tokens:
            continue
        if kind == "dislike":
            profile.negative.append((tmdb_id, type_, tokens, weight))
        else:
            profile.positive.append((tmdb_id, type_, tokens, weight))
        vector = _vector_for(connection, type_, tmdb_id)
        if vector is not None:
            if kind == "dislike":
                profile.negative_vectors.append((tmdb_id, type_, vector, weight))
            else:
                profile.positive_vectors.append((tmdb_id, type_, vector, weight))
        meta = connection.execute(
            "SELECT genres, language, year FROM titles WHERE type=? AND tmdb_id=?", (type_, tmdb_id)).fetchone()
        if meta is None:
            meta = connection.execute(
                "SELECT genres, language, year FROM candidates WHERE type=? AND tmdb_id=?",
                (type_, tmdb_id)).fetchone()
        if meta:
            sign = -1.0 if kind == "dislike" else 1.0
            for genre in (meta["genres"] or "").split(","):
                if genre.strip():
                    profile.genres[genre.strip()] = profile.genres.get(genre.strip(), 0.0) + sign * weight
            if meta["language"]:
                profile.languages[meta["language"]] = \
                    profile.languages.get(meta["language"], 0.0) + sign * weight
            if meta["year"]:
                decade = int(meta["year"]) // 10 * 10
                profile.decades[decade] = profile.decades.get(decade, 0.0) + sign * weight

    for row in connection.execute("SELECT DISTINCT provider FROM availability"):
        profile.providers.add(row["provider"])
    # Queued titles are not a taste signal: wanting to watch something is not the
    # same as liking it. They are only kept out of the way of new suggestions.
    for row in connection.execute("SELECT type, tmdb_id FROM watchlist"):
        profile.queued.add((row["type"], row["tmdb_id"]))
    return profile


# --------------------------------------------------------------------------- scoring


@dataclass
class Scored:
    row: sqlite3.Row
    score: float
    parts: dict
    reason: str = ""
    tokens: set[str] = field(default_factory=set)


def _genre_affinity(genres: str, profile: TasteProfile) -> float:
    if not genres or not profile.genres:
        return 0.0
    values = [profile.genres.get(g.strip(), 0.0) for g in genres.split(",") if g.strip()]
    values = [v for v in values if v]
    if not values:
        return 0.0
    return max(-1.0, min(1.0, max(values) / 1.5))


def _language_affinity(language: str | None, profile: TasteProfile) -> float:
    if not language or not profile.languages:
        return 0.0
    return max(-1.0, min(1.0, profile.languages.get(language, 0.0) / 1.5))


def _freshness(year: int | None) -> float:
    if not year:
        return 0.0
    age = datetime.now(timezone.utc).year - year
    if age <= 2:
        return 1.0
    if age >= 12:
        return 0.0
    return max(0.0, 1.0 - (age - 2) / 10.0)


def _popularity(popularity: float | None) -> float:
    if not popularity:
        return 0.15
    return min(1.0, math.log10(popularity + 1) / 2.5)


def _available(connection: sqlite3.Connection, type_: str, tmdb_id: int) -> bool:
    return connection.execute(
        "SELECT 1 FROM availability WHERE type=? AND tmdb_id=?", (type_, tmdb_id)).fetchone() is not None


class VectorStore:
    """Every embedded title, and fast cosine similarity against a taste centroid."""

    def __init__(self, connection: sqlite3.Connection):
        self.vectors: dict[tuple[str, int], list[float]] = {}
        self._matrix = None
        self._index: dict[tuple[str, int], int] = {}
        rows = list(connection.execute("SELECT type, tmdb_id, vec FROM embeddings"))
        if not rows:
            return
        keys = []
        vectors = []
        dimensions = Counter()
        for row in rows:
            vector = embed.unpack(row["vec"])
            dimensions[len(vector)] += 1
            keys.append((row["type"], row["tmdb_id"]))
            vectors.append(vector)
        # Vectors of different dimensions cannot be compared; keep the common one.
        common = dimensions.most_common(1)[0][0] if dimensions else 0
        self.dim = common
        keep = [(key, vector) for key, vector in zip(keys, vectors) if len(vector) == common]
        self.vectors = dict(keep)
        keys = [key for key, _ in keep]
        vectors = [vector for _, vector in keep]
        if _np is not None and vectors:
            matrix = _np.asarray(vectors, dtype=_np.float32)
            norms = _np.linalg.norm(matrix, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            self._matrix = matrix / norms
            self._index = {key: index for index, key in enumerate(keys)}

    def cosine_to(self, key: tuple[str, int], centroid: list[float] | None) -> float:
        if centroid is None or len(centroid) != self.dim:
            return 0.0
        if self._matrix is not None:
            index = self._index.get(key)
            if index is None:
                return 0.0
            vector = _np.asarray(centroid, dtype=_np.float32)
            norm = float(_np.linalg.norm(vector))
            if norm == 0:
                return 0.0
            return float(self._matrix[index] @ (vector / norm))
        vector = self.vectors.get(key)
        if vector is None:
            return 0.0
        return _cosine(vector, centroid)


    def nearest(self, key: tuple[str, int], seeds: list[tuple[int, str, list[float], float]]):
        """The liked (or rejected) title closest to this candidate, by embedding."""
        if not seeds or key not in self.vectors:
            return None
        best = None
        best_score = -2.0
        for tmdb_id, type_, vector, weight in seeds:
            if len(vector) != self.dim:
                continue
            score = self.cosine_to(key, vector) * weight
            if score > best_score:
                best, best_score = (tmdb_id, type_, score), score
        return best


class TextIndex:
    """Local TF-IDF vectors for every candidate, with the taste centroids."""

    def __init__(self, connection: sqlite3.Connection):
        self.vectors, self.idf = text.build_index(connection)
        self.positive_centroid: dict[str, float] | None = None
        self.negative_centroid: dict[str, float] | None = None

    def set_taste(self, profile: TasteProfile):
        positives = []
        negatives = []
        for tmdb_id, type_, _, weight in profile.positive:
            vector = self.vectors.get((type_, tmdb_id))
            if vector:
                positives.append((vector, weight))
        for tmdb_id, type_, _, weight in profile.negative:
            vector = self.vectors.get((type_, tmdb_id))
            if vector:
                negatives.append((vector, weight))
        self.positive_centroid = text.centroid(positives)
        self.negative_centroid = text.centroid(negatives)

    def cosine_to(self, key: tuple[str, int], centroid: dict[str, float] | None) -> float:
        if not centroid:
            return 0.0
        vector = self.vectors.get(key)
        if not vector:
            return 0.0
        return text.sparse_cosine(vector, centroid)

    def nearest(self, key: tuple[str, int], seeds: list[tuple[int, str, set[str], float]]):
        """The liked title closest to this candidate, in text space."""
        vector = self.vectors.get(key)
        if not vector:
            return None
        best = None
        best_score = 0.0
        for tmdb_id, type_, _, weight in seeds:
            seed_vector = self.vectors.get((type_, tmdb_id))
            if not seed_vector:
                continue
            score = text.sparse_cosine(vector, seed_vector) * weight
            if score > best_score:
                best, best_score = (tmdb_id, type_, score), score
        return best


def score_candidate(connection, profile: TasteProfile, row,
                    store: VectorStore | None = None,
                    positive_centroid: list[float] | None = None,
                    negative_centroid: list[float] | None = None,
                    index: TextIndex | None = None) -> Scored:
    tokens = tokens_of(row)
    best_positive = (0.0, None, None)
    best_negative = (0.0, None, None)
    for tmdb_id, type_, seed_tokens, weight in profile.positive:
        sim = similarity(tokens, seed_tokens) * weight
        if sim > best_positive[0]:
            best_positive = (sim, tmdb_id, type_)
    for tmdb_id, type_, seed_tokens, weight in profile.negative:
        sim = similarity(tokens, seed_tokens) * weight
        if sim > best_negative[0]:
            best_negative = (sim, tmdb_id, type_)
    token_similarity = max(0.0, best_positive[0] - 0.6 * best_negative[0])

    # The similarities are kept raw, on their own scale, and stretched later.
    # Squashing a cosine from [-1, 1] onto [0, 1] here would leave the semantic
    # signal with a spread of about 0.17, which a crude heuristic like freshness
    # (spread 1.0) would then outrank: the recommender would quietly become a
    # "new and famous" list with a garnish of taste.
    semantic = 0.0
    nearest_score = 0.0
    key = (row["type"], row["tmdb_id"])
    if index is not None:
        semantic = index.cosine_to(key, index.positive_centroid)
        negative = index.cosine_to(key, index.negative_centroid)
        nearest = index.nearest(key, profile.positive)
        if nearest is not None:
            nearest_score = nearest[2]
        semantic = max(0.0, semantic - 0.6 * negative)
    if store is not None:
        positive = store.cosine_to(key, positive_centroid)
        nearest = store.nearest(key, profile.positive_vectors)
        if nearest is not None and nearest[2] > nearest_score:
            nearest_score = nearest[2]
        semantic = max(semantic, max(0.0, positive))
    # The best single match matters more than the centroid: "like this one" is a
    # stronger claim than "like the average of everything you liked".
    taste_similarity = 0.45 * nearest_score + 0.20 * semantic + 0.35 * token_similarity

    quality = min(1.0, bayesian(row["rating"], row["votes"]) / 10.0)
    genre = (_genre_affinity(row["genres"] or "", profile) + 1) / 2
    language = (_language_affinity(row["language"], profile) + 1) / 2
    popularity = _popularity(row["popularity"])
    freshness = _freshness(row["year"])
    available = 1.0 if _available(connection, row["type"], row["tmdb_id"]) else 0.45

    score = 0.0
    key = (row["type"], row["tmdb_id"])

    parts = {
        "taste": round(taste_similarity, 3),
        "semantic": round(semantic, 3),
        "nearest": round(nearest_score, 3),
        "tokens": round(token_similarity, 3),
        "quality": round(quality, 3),
        "genre": round(genre, 3),
        "availability": available,
        "popularity": round(popularity, 3),
        "freshness": round(freshness, 3),
        "language": round(language, 3),
    }
    return Scored(row=row, score=score, parts=parts, tokens=tokens)


def _finalize(scored: list[Scored], profile: TasteProfile) -> list[Scored]:
    """Turn the raw components into a score.

    The components live on different scales: quality is already 0..1, but the taste
    similarity of a good match is only ~0.2, so an uncalibrated score is really a
    quality score with taste as a garnish. Each component is therefore stretched
    against the best value seen in this candidate set before the weights are applied.
    """
    if not scored:
        return scored
    # The taste signal is normalised against the best match in this candidate set.
    #
    # The raw similarities live in a narrow band (a good match is ~0.3, a random
    # title ~0.06), and they are squashed further if a cosine is mapped from
    # [-1, 1] onto [0, 1] first. Left alone, quality and freshness would outrank
    # taste and the ranking would quietly become "new and famous". Stretching
    # against the best match puts the closest matches where they belong.
    # TVSHELF_TASTE_MODE=rank spreads the signal evenly by percentile instead.
    tastes = sorted(item.parts["taste"] for item in scored)
    spread = (tastes[int(len(tastes) * 0.95)] - tastes[len(tastes) // 2]) if tastes else 0.0
    has_signal = spread > 0.02
    if has_signal and tastes:
        if TASTE_MODE == "linear":
            best = max(tastes)
            for item in scored:
                item.parts["taste_rank"] = min(1.0, item.parts["taste"] / best) if best else 0.0
        else:
            ordered = sorted(range(len(scored)), key=lambda index: scored[index].parts["taste"])
            total = max(1, len(ordered) - 1)
            for position, index in enumerate(ordered):
                # ordered is ascending, so position 0 is the weakest and the last is
                # the strongest: the percentile is the fraction of the catalogue beaten.
                percentile = position / total
                scored[index].parts["taste_rank"] = percentile ** TASTE_GAMMA
    scale = 1.0 if has_signal else 0.0
    cold = profile.is_cold
    for item in scored:
        taste = item.parts.get("taste_rank", 0.0) if scale else 0.0
        key = (item.row["type"], item.row["tmdb_id"])
        # With no taste signal yet, quality leads and popularity is damped: a
        # cold household is better served by "critically acclaimed" than by
        # "what everyone is watching this week".
        popularity = item.parts["popularity"] * (0.5 if cold else 1.0)
        quality = item.parts["quality"] * (1.1 if cold else 1.0)
        score = (W_SIMILARITY * taste
                 + W_QUALITY * min(1.0, quality)
                 + W_GENRE * item.parts["genre"]
                 + W_AVAILABILITY * item.parts["availability"]
                 + W_POPULARITY * popularity
                 + W_FRESHNESS * item.parts["freshness"]
                 + W_LANGUAGE * item.parts["language"])
        if key in profile.seen:
            score -= SEEN_PENALTY
        if key in profile.disliked:
            score -= DISLIKED_PENALTY
        if key in profile.liked:
            score -= SEEN_PENALTY
        if key in profile.queued:
            score -= QUEUE_PENALTY
        item.parts["taste_scaled"] = round(taste, 3)
        item.parts["taste_raw"] = round(item.parts["taste"], 3)
        item.score = score
    return scored


def _title_of(connection: sqlite3.Connection, type_: str, tmdb_id: int) -> str | None:
    row = connection.execute("SELECT title FROM titles WHERE type=? AND tmdb_id=?",
                             (type_, tmdb_id)).fetchone()
    if row:
        return row["title"]
    row = connection.execute("SELECT title FROM candidates WHERE type=? AND tmdb_id=?",
                             (type_, tmdb_id)).fetchone()
    return row["title"] if row else None


def explain(connection: sqlite3.Connection, profile: TasteProfile, row, scored: Scored,
            store: VectorStore | None = None, index: TextIndex | None = None) -> str:
    """One sentence, in the household's own language, about why this was picked."""
    genres = [g.strip() for g in (row["genres"] or "").split(",") if g.strip()]
    key = (row["type"], row["tmdb_id"])
    nearest = store.nearest(key, profile.positive_vectors) if store is not None else None
    if nearest is None and index is not None:
        nearest = index.nearest(key, profile.positive)
    if nearest is not None and nearest[2] > 0.12:
        name = _title_of(connection, nearest[1], nearest[0])
        if name:
            return f"Because you liked {name}"
    for tmdb_id, type_, seed_tokens, _ in profile.positive:
        shared = scored.tokens & seed_tokens
        if len(shared) < 2:
            continue
        name = _title_of(connection, type_, tmdb_id)
        if not name:
            continue
        genre = next((t[2:] for t in sorted(shared) if t.startswith("g:")), None)
        person = next((t[2:] for t in sorted(shared) if t.startswith("p:")), None)
        if genre:
            return f"Because you liked {name} — more {genre.lower()}"
        if person:
            return f"Because you liked {name} — same people behind it"
    if profile.is_cold:
        if row["votes"] and row["votes"] >= 400 and (row["popularity"] or 0) < 25:
            return "Critically rated and under-hyped — a good bet"
        return "Widely loved and well rated"
    if row["votes"] and row["votes"] >= 800 and (row["popularity"] or 0) < 30:
        return f"High rated ({row['rating']:.1f}) but not over-exposed"
    if genres:
        return f"A {genres[0].lower()} pick that matches your taste"
    return "Picked for you"


def diversify(scored: list[Scored], limit: int, index: "TextIndex | None" = None) -> list[Scored]:
    """Greedy MMR: keep the row varied rather than 24 variations of one theme.

    Redundancy is measured in text space when the vectors are available, so two
    films with different genres but the same story are still recognised as
    redundant, and a row of one idea does not happen under a different name.
    """
    chosen: list[Scored] = []
    pool = list(scored)
    while pool and len(chosen) < limit:
        best, best_value = None, -1e9
        for candidate in pool:
            redundancy = 0.0
            for already in chosen:
                value = 0.0
                if index is not None:
                    value = index.cosine_to(
                        (candidate.row["type"], candidate.row["tmdb_id"]),
                        index.vectors.get((already.row["type"], already.row["tmdb_id"])))
                else:
                    value = similarity(candidate.tokens, already.tokens)
                redundancy = max(redundancy, value)
            value = MMR_LAMBDA * candidate.score - (1 - MMR_LAMBDA) * redundancy
            if value > best_value:
                best, best_value = candidate, value
        chosen.append(best)
        pool.remove(best)
    return chosen


def rank_for(connection: sqlite3.Connection, kind: str, limit: int = 400) -> list[Scored]:
    """Score and rank candidates without writing the result to the cache."""
    profile = build_taste(connection)
    store = VectorStore(connection)
    index = TextIndex(connection)
    index.set_taste(profile)
    positive_centroid = _centroid(profile.positive_vectors)
    negative_centroid = _centroid(profile.negative_vectors)
    rows = list(connection.execute(
        "SELECT * FROM candidates WHERE type=? AND (votes IS NULL OR votes >= 15) ORDER BY popularity DESC",
        (kind,)))
    scored = [score_candidate(connection, profile, row, store, positive_centroid, negative_centroid, index)
              for row in rows]
    scored = _finalize(scored, profile)
    scored = [item for item in scored if item.score > 0]
    scored.sort(key=lambda item: -item.score)
    return scored[:limit]


def baseline(connection: sqlite3.Connection, kind: str, limit: int = 20) -> list[dict]:
    """What an unhelpful recommender looks like: the most popular titles."""
    rows = connection.execute(
        "SELECT tmdb_id, title FROM candidates WHERE type=? AND (votes IS NULL OR votes >= 15)"
        " ORDER BY popularity DESC LIMIT ?", (kind, limit)).fetchall()
    return [dict(row) for row in rows]


def generate(connection: sqlite3.Connection, kind: str, limit: int = 100, log=print) -> int:
    """Score the candidate pool for one media type and cache the ranking."""
    profile = build_taste(connection)
    store = VectorStore(connection)
    positive_centroid = _centroid(profile.positive_vectors)
    negative_centroid = _centroid(profile.negative_vectors)
    index = TextIndex(connection)
    index.set_taste(profile)
    rows = list(connection.execute(
        "SELECT * FROM candidates WHERE type=? AND (votes IS NULL OR votes >= 15) ORDER BY popularity DESC",
        (kind,)))
    scored = [score_candidate(connection, profile, row, store, positive_centroid, negative_centroid, index)
              for row in rows]
    scored = _finalize(scored, profile)
    # Titles you have already judged are not suggestions: rejected, watched, liked
    # or queued. The penalties are a second line of defence, not the mechanism.
    excluded = profile.disliked | profile.seen | profile.liked | profile.queued
    scored = [item for item in scored
              if item.score > 0 and (item.row["type"], item.row["tmdb_id"]) not in excluded]
    scored.sort(key=lambda item: -item.score)
    picked = diversify(scored, limit, index=index)
    stamp = now_iso()
    with connection:
        connection.execute("DELETE FROM recommendations WHERE type=?", (kind,))
        for rank, item in enumerate(picked, start=1):
            connection.execute(
                """INSERT INTO recommendations (type, rank, tmdb_id, score, reason, parts, generated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (kind, rank, item.row["tmdb_id"], item.score,
                 explain(connection, profile, item.row, item, store, index),
                 json.dumps(item.parts), stamp))
    log(f"{kind}: {len(picked)} recommendations from {len(rows)} candidates"
        + ("" if not profile.is_cold else " (cold start)"))
    return len(picked)


def queued_ids(connection: sqlite3.Connection) -> set[tuple[str, int]]:
    """Every queued title, so the interface can show what is already in the queue."""
    return {(row["type"], row["tmdb_id"]) for row in connection.execute("SELECT type, tmdb_id FROM watchlist")}


def queue(connection: sqlite3.Connection, kind: str, limit: int = 60) -> list[dict]:
    """The watch-later queue, most recently added first."""
    rows = connection.execute(
        """SELECT w.tmdb_id, w.added_at, w.note FROM watchlist w
           WHERE w.type=? ORDER BY w.added_at DESC LIMIT ?""", (kind, limit)).fetchall()
    return [dict(row) for row in rows]


def recommendations(connection: sqlite3.Connection, kind: str, limit: int = 50) -> list[dict]:
    """The cached ranking, joined with the title details.

    The cache is a ranking, not a decision. Anything you have judged since it was
    built — rejected, watched, liked, queued — is filtered out here, so a click
    takes effect immediately instead of waiting for the next rebuild.
    """
    hidden = {(row["type"], row["tmdb_id"]) for row in connection.execute(
        "SELECT type, tmdb_id FROM preferences WHERE rating IN (-1, 1)")}
    hidden |= {(row["type"], row["tmdb_id"]) for row in connection.execute(
        "SELECT type, tmdb_id FROM watched_titles")}
    hidden |= {(row["type"], row["tmdb_id"]) for row in connection.execute(
        "SELECT type, tmdb_id FROM watchlist")}
    rows = connection.execute(
        """SELECT r.rank, r.tmdb_id, r.score, r.reason, r.parts, r.generated_at,
                  c.title, c.original_title, c.overview, c.year, c.release_date, c.language, c.genres,
                  c.keywords, c.runtime, c.rating, c.votes, c.popularity, c.poster, c.seasons, c.episodes,
                  t.type AS type
           FROM recommendations r
           LEFT JOIN candidates c ON c.type=r.type AND c.tmdb_id=r.tmdb_id
           LEFT JOIN titles t ON t.type=r.type AND t.tmdb_id=r.tmdb_id
           WHERE r.type=? ORDER BY r.rank LIMIT ?""", (kind, limit)).fetchall()
    out = []
    queued = queued_ids(connection)
    for row in rows:
        if (row["type"], row["tmdb_id"]) in hidden:
            continue
        providers = [r["provider"] for r in connection.execute(
            "SELECT DISTINCT provider FROM availability WHERE type=? AND tmdb_id=?",
            (row["type"], row["tmdb_id"]))]
        out.append({
            "type": row["type"],
            "tmdb_id": row["tmdb_id"],
            "title": row["title"],
            "original_title": row["original_title"],
            "overview": row["overview"],
            "year": row["year"],
            "release_date": row["release_date"],
            "language": row["language"],
            "genres": [g.strip() for g in (row["genres"] or "").split(",") if g.strip()],
            "runtime": row["runtime"],
            "rating": row["rating"],
            "votes": row["votes"],
            "popularity": row["popularity"],
            "poster": row["poster"],
            "seasons": row["seasons"],
            "episodes": row["episodes"],
            "score": row["score"],
            "reason": row["reason"],
            "parts": json.loads(row["parts"]) if row["parts"] else {},
            "providers": providers,
            "queued": (row["type"], row["tmdb_id"]) in queued,
            "rank": row["rank"],
            "generated_at": row["generated_at"],
        })
    return out
