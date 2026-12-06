"""Nightly refresh: candidate pool, taste model, cached recommendations.

    python -m tvshelf.refresh --all
    python -m tvshelf.refresh --candidates   # only rebuild the candidate pool
    python -m tvshelf.refresh --recommend    # only rescore what is already in the pool

Run this from a timer on whatever machine hosts the service. It is deliberately
sequential and quiet: the Fire TV and the browser read the cached result.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import db, notice, pool, recommend
from .catalogue import Tmdb, load_env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="catalogue, candidates and recommendations")
    parser.add_argument("--catalogue", action="store_true", help="rebuild the subscription catalogue")
    parser.add_argument("--candidates", action="store_true", help="rebuild the candidate pool")
    parser.add_argument("--recommend", action="store_true", help="rescore the candidate pool")
    parser.add_argument("--limit", type=int, default=100, help="recommendations per media type")
    parser.add_argument("--db", default=str(db.DEFAULT_DB))
    args = parser.parse_args(argv)
    if not (args.all or args.catalogue or args.candidates or args.recommend):
        args.all = True

    load_env()
    tmdb = Tmdb(os.environ.get("TMDB_TOKEN"), os.environ.get("TMDB_API_KEY"))
    connection = db.connect(args.db)
    try:
        if args.all or args.catalogue:
            from . import catalogue
            catalogue.build(connection, tmdb)
        if args.all or args.candidates:
            pool.gather(connection, tmdb)
        if args.all or args.recommend:
            for kind in ("movie", "tv"):
                recommend.generate(connection, kind, limit=args.limit)
    except Exception as error:
        notice.note_job(connection, "refresh", f"the refresh failed: {error}")
        notice.report("refresh", f"the refresh failed: {error}", detail=repr(error))
        raise
    notice.note_job(connection, "refresh", "ok")
    connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
