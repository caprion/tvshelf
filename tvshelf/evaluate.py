"""Measure the recommender instead of trusting it.

Two ways to measure, and they answer different questions.

**Leave-one-out** (the default) hides some of the titles you liked, rebuilds the
profile without them, and asks whether the recommender finds them again — against
the popularity baseline, which is what an unhelpful recommender looks like.

    python -m tvshelf.evaluate --holdout 5 --k 20

**Fixed history** builds a coherent synthetic history once, then evaluates any
model against it with many trials. This is the one to trust: leave-one-out on a
handful of likes is very noisy, and a fixed history lets two versions of the
algorithm be compared on exactly the same task.

    python -m tvshelf.evaluate make-history /tmp/history.json
    python -m tvshelf.evaluate run-history /tmp/history.json --trials 8
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import statistics
import sys

from . import db, recommend


def _load_history(path: pathlib.Path) -> list[tuple[str, int]]:
    data = json.loads(path.read_text())
    return [(item[0], int(item[1])) for item in data]


def make_history(connection, path: pathlib.Path, size: int = 90, seed: int = 17, log=print) -> int:
    """A synthetic history that looks like a household's: clusters plus a tail."""
    index = recommend.TextIndex(connection)
    index.set_taste(recommend.build_taste(connection))
    vectors = index.vectors
    random.seed(seed)
    movies = [key for key in vectors if key[0] == "movie"]
    history: list[tuple[str, int]] = []
    for centre_key in random.sample(movies, 4):
        centre = vectors[centre_key]
        neighbours = sorted(((recommend.text.sparse_cosine(vectors[key], centre), key)
                             for key in movies), reverse=True)[:18]
        history.extend(key for _, key in neighbours)
    history.extend(random.sample(movies, 40))
    history = list(dict.fromkeys(history))[:size]
    path.write_text(json.dumps(history))
    log(f"wrote {len(history)} titles to {path}")
    return len(history)


def run_history(connection, path: pathlib.Path, trials: int = 8, hidden: int = 10, log=print) -> dict:
    history = _load_history(path)
    results = []
    for trial in range(trials):
        rng = random.Random(100 + trial)
        held = rng.sample(history, hidden)
        kept = [item for item in history if item not in held]
        with connection:
            connection.execute("DELETE FROM preferences")
            for type_, tmdb_id in kept:
                connection.execute(
                    "INSERT OR REPLACE INTO preferences (type, tmdb_id, rating, updated_at)"
                    " VALUES (?,?,1,datetime('now'))", (type_, tmdb_id))
        scored = recommend.rank_for(connection, "movie", limit=800)
        ranks = {item.row["tmdb_id"]: number for number, item in enumerate(scored, start=1)}
        hidden_ids = [tmdb_id for type_, tmdb_id in held if type_ == "movie"]
        found = [ranks[tmdb_id] for tmdb_id in hidden_ids if tmdb_id in ranks]
        baseline = [number for number, row in enumerate(recommend.baseline(connection, "movie", 800), start=1)
                    if row["tmdb_id"] in hidden_ids]
        results.append({
            "hits@20": sum(1 for rank in found if rank <= 20),
            "hits@50": sum(1 for rank in found if rank <= 50),
            "of": len(hidden_ids),
            "mean_rank": statistics.mean(found) if found else None,
            "median_rank": statistics.median(found) if found else None,
            "baseline_hits@20": sum(1 for rank in baseline if rank <= 20),
            "baseline_mean": statistics.mean(baseline) if baseline else None,
        })
    with connection:
        connection.execute("DELETE FROM preferences")
    hits20 = sum(result["hits@20"] for result in results)
    hits50 = sum(result["hits@50"] for result in results)
    total = sum(result["of"] for result in results)
    baseline = sum(result["baseline_hits@20"] for result in results)
    means = [result["mean_rank"] for result in results if result["mean_rank"] is not None]
    medians = [result["median_rank"] for result in results if result["median_rank"] is not None]
    summary = {
        "history": len(history),
        "trials": trials,
        "hits@20": f"{hits20}/{total}",
        "hits@50": f"{hits50}/{total}",
        "popularity_baseline@20": f"{baseline}/{total}",
        "mean_rank": round(statistics.mean(means), 1) if means else None,
        "median_rank": round(statistics.median(medians), 1) if medians else None,
    }
    log(f"hits@20 {summary['hits@20']}  hits@50 {summary['hits@50']}  "
        f"popularity baseline {summary['popularity_baseline@20']}")
    log(f"mean rank {summary['mean_rank']}  median rank {summary['median_rank']}")
    return summary


def evaluate(connection, holdout: int = 5, k: int = 20, seed: int = 7, log=print) -> dict:
    """Leave-one-out: hide liked titles, rebuild without them, see if they come back."""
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
        for type_, tmdb_id in kept:
            connection.execute(
                "INSERT OR REPLACE INTO preferences (type, tmdb_id, rating, updated_at)"
                " VALUES (?,?,1,datetime('now'))", (type_, tmdb_id))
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
    parser.add_argument("command", choices=("evaluate", "make-history", "run-history"))
    parser.add_argument("--holdout", type=int, default=5)
    parser.add_argument("--k", type=int, default=20)
    parser.add_argument("--trials", type=int, default=8)
    parser.add_argument("--history", type=pathlib.Path, default=pathlib.Path("/tmp/tvshelf-history.json"))
    parser.add_argument("--db", default=str(db.DEFAULT_DB))
    args = parser.parse_args(argv)
    connection = db.connect(args.db)
    if args.command == "make-history":
        make_history(connection, args.history)
        return 0
    if args.command == "run-history":
        run_history(connection, args.history, args.trials)
        return 0
    result = evaluate(connection, args.holdout, args.k)
    if "error" in result:
        print(result["error"])
        return 1
    connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
