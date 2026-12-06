"""Local text vectors for every title.

A hosted embedding API is not the only way to know that two titles feel alike, and it
is a bad dependency for a machine that has to run this every night: hosted APIs
throttle, cost money, and change their models under you.

So the semantic layer is computed here, from the metadata TMDB gives us:

    genres · keywords · cast · directors · writers · creators · franchise ·
    country · language · runtime · rating · the full plot

Those are bag-of-words documents. They are turned into TF-IDF vectors, L2 normalised,
and compared by cosine. Two heist thrillers end up near each other because their plots
and their keywords say so; a heist thriller and a slow-burn crime drama end up near each
other because the words overlap even though no genre tag matches.

The same profile text is what a hosted embedder would see, so a hosted embedding can
still be added later (see :mod:`tvshelf.embed`) — it only replaces the vectors, not
the idea.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter, defaultdict

WORD = re.compile(r"[a-z0-9']+")
STOP = {
    "the", "a", "an", "and", "or", "of", "in", "on", "for", "with", "to", "at", "by",
    "is", "it", "as", "from", "his", "her", "their", "this", "that", "who", "what",
    "when", "but", "not", "they", "them", "he", "she", "we", "you", "i", "s", "t",
    "after", "before", "into", "over", "while", "than", "then", "so", "if", "no", "or",
}

# Fields that carry the most signal per token, so a name in the plot does not drown
# out the keyword list.
import os


def _weight(name: str, default: float) -> float:
    return float(os.environ.get(f"TVSHELF_W_{name.upper()}", default))


FIELD_WEIGHTS = {
    "genres": _weight("genres", 2.0),
    "keywords": _weight("keywords", 2.0),
    "directors": _weight("directors", 2.0),
    "writers": _weight("writers", 1.5),
    "creators": _weight("creators", 2.0),
    "starring": _weight("starring", 1.0),
    "collection": _weight("collection", 2.0),
    "overview": _weight("overview", 1.5),
    "title": _weight("title", 1.5),
}


def tokenize(text: str) -> list[str]:
    return [word for word in WORD.findall(text.lower())
            if len(word) > 2 and word not in STOP]


def profile_parts(row) -> list[tuple[str, str]]:
    """The text of a title, split into the fields that carry different weight."""
    columns = row.keys()
    parts: list[tuple[str, str]] = []
    if "title" in columns and row["title"]:
        parts.append(("title", row["title"]))
    for column in ("genres", "keywords", "starring", "directors", "writers", "creators",
                   "collection", "origin_country", "language", "overview"):
        if column in columns and row[column]:
            parts.append((column, row[column]))
    return parts


def documents(connection: sqlite3.Connection) -> dict[tuple[str, int], dict[str, dict[str, float]]]:
    """Every candidate as a bag of weighted terms, one bag per field."""
    docs: dict[tuple[str, int], dict[str, dict[str, float]]] = {}
    for row in connection.execute("SELECT * FROM candidates"):
        fields: dict[str, dict[str, float]] = {}
        for field, text in profile_parts(row):
            counts: Counter[str] = Counter()
            for word in tokenize(text):
                counts[word] += 1
            if counts:
                fields[field] = dict(counts)
        docs[(row["type"], row["tmdb_id"])] = fields
    return docs


def build_index(connection: sqlite3.Connection):
    """TF-IDF vectors for every candidate, plus the inverse document frequency.

    Three details matter more than they look:

    * **The inverse document frequency has no floor.** Words that appear in most
      titles ("film", "story", "series", "life") describe nothing, so they must
      contribute almost nothing. A floor of 1 leaves them loud enough to make every
      pair of titles look slightly similar.
    * **Words in more than half the corpus are dropped outright.** They are noise,
      and carrying them makes the vectors bigger for no gain.
    * **Each field is normalised before the fields are combined** (the BM25F
      idea). A plot is a hundred words long and the genre list is five, so without
      this the plot decides every comparison and the genres — which are the
      strongest taste signal there is — get drowned out.
    """
    docs = documents(connection)
    document_frequency: Counter[str] = Counter()
    for fields in docs.values():
        for terms in fields.values():
            for term in terms:
                document_frequency[term] += 1
    total = max(1, len(docs))
    ceiling = total * 0.5
    idf = {}
    for term, count in document_frequency.items():
        if count > ceiling:
            continue
        # BM25's inverse document frequency: always positive, zero for a term that
        # appears in every document.
        idf[term] = math.log(1.0 + (total - count + 0.5) / (count + 0.5))
    vectors: dict[tuple[str, int], dict[str, float]] = {}
    for key, fields in docs.items():
        combined: dict[str, float] = defaultdict(float)
        for field, terms in fields.items():
            weight = FIELD_WEIGHTS.get(field, 1.0)
            partial = {}
            for term, count in terms.items():
                idf_weight = idf.get(term)
                if idf_weight is None:
                    continue
                partial[term] = (count * idf_weight) ** 0.5
            norm = math.sqrt(sum(value * value for value in partial.values()))
            if not norm:
                continue
            for term, value in partial.items():
                combined[term] += weight * value / norm
        norm = math.sqrt(sum(value * value for value in combined.values())) or 1.0
        vectors[key] = {term: value / norm for term, value in combined.items()}
    return vectors, idf


def sparse_cosine(left: dict[str, float], right: dict[str, float]) -> float:
    """Cosine of two sparse vectors: only the shared terms matter."""
    if len(left) > len(right):
        left, right = right, left
    total = 0.0
    for term, value in left.items():
        other = right.get(term)
        if other is not None:
            total += value * other
    return total


def sparse_add(target: dict[str, float], source: dict[str, float], weight: float) -> None:
    for term, value in source.items():
        target[term] = target.get(term, 0.0) + value * weight


def sparse_normalise(vector: dict[str, float]) -> dict[str, float]:
    norm = math.sqrt(sum(value * value for value in vector.values())) or 1.0
    return {term: value / norm for term, value in vector.items()}


def centroid(vectors: list[tuple[dict[str, float], float]]) -> dict[str, float] | None:
    """The weighted centre of a set of vectors."""
    if not vectors:
        return None
    total: dict[str, float] = defaultdict(float)
    weights = 0.0
    for vector, weight in vectors:
        weights += weight
        for term, value in vector.items():
            total[term] += value * weight
    if weights <= 0:
        return None
    return sparse_normalise(dict(total))
