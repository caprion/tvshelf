"""Measure the recommender instead of trusting it.

Taste profiles are easy to fool yourself with: a ranking that looks good because it
is full of famous films is not a recommender. So: hide some of the titles the
household liked, rebuild the profile without them, and see whether the recommender
finds them again — against the popularity baseline, which is what an unhelpful
recommender looks like.

    python -m tvshelf.evaluate --holdout 5 --k 20
"""

from __future__ import annotations

import argparse
import random
import sys
from dataclasses import replace

from . import db, recommend


def evaluate(connection, holdout: int = 5, k: int = 20, seed: int = 7, log=print) -> dict:
    rows = list(connection.execute(
        "SELECT type, tmdb_id FROM preferences WHERE rating=1 ORDER BY RANDOM()"))
    if len(rows) <= holdout:
        return {"error": "not enough likes to hold out"}
    random.seed(seed)
    hidden = rows[:holdout]
    kept = rows[holdout:]
    originals = list(connection.execute("SELECT type, tmdb_id, rating FROM preferences"))
    with connection:
        connection.execute("DELETE FROM preferences")
        for row in kept:
            connection.execute(
                "INSERT OR REPLACE INTO preferences (type, tmdb_id, rating, updated_at)"
                " VALUES (?,?,1,datetime('now'))", (row["type"], row["tmdb_id"]))

    results = {}
    try:
        for kind in ("movie", "tv"):
            hidden_ids = {tmdb_id for type_, tmdb_id in hidden if type_ == kind}
            if not hidden_ids:
                continue
            scored = recommend.rank_for(connection, kind, limit=400)
            ranks = {item.row["tmdb_id"]: number for number, item in enumerate(scored, start=1)}
            picked = [item for item in scored[:k] if item.row["tmdb_id"] in hidden_ids]
            popularity = [item["tmdb_id"] for item in
                          recommend.baseline(connection, kind, k) if item["tmdb_id"] in hidden_ids]
            found_ranks = [ranks[tmdb_id] for tmdb_id in hidden_ids if tmdb_id in ranks]
            results[kind] = {
                "hidden": len(hidden_ids),
                "hits@k": len(picked),
                "precision@k": round(len(picked) / k, 3),
                "recall@k": round(len(picked) / len(hidden_ids), 3),
                "baseline_hits@k": len(popularity),
                "ranks": found_ranks,
                "mean_rank": round(sum(found_ranks) / len(found_ranks), 1) if found_ranks else None,
            }
            log(f"{kind}: {len(picked)}/{len(hidden_ids)} hidden likes in the top {k}; "
                f"ranks {found_ranks}; popularity baseline found {len(popularity)}")
    finally:
        with connection:
            connection.execute("DELETE FROM preferences")
            for type_, tmdb_id, rating in originals:
                connection.execute(
                    "INSERT OR REPLACE INTO preferences (type, tmdb_id, rating, updated_at)"
                    " VALUES (?,?,?,datetime('now'))", (type_, tmdb_id, rating))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", type=int, default=5)
    parser.add_argument("--k", type=int, default=20)
    parser.add_argument("--db", default=str(db.DEFAULT_DB))
    args = parser.parse_args(argv)
    connection = db.connect(args.db)
    result = evaluate(connection, args.holdout, args.k)
    if "error" in result:
        print(result["error"])
        return 1
    connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
