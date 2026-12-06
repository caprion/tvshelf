"""Bring an older database forward.

An older version of this application stored only films, keyed by TMDB id alone. This
copies such a database into the current one, keeping the likes, the dislikes, the
watch marks and the history rows.

    python -m tvshelf.migrate_legacy /path/to/old.db
    python -m tvshelf.migrate_legacy tvshelf-dump.sql.gz
"""

from __future__ import annotations

import argparse
import gzip
import os
import sqlite3
import sys
from pathlib import Path

from . import db


def _open_source(path: Path) -> sqlite3.Connection:
    """Open the old database, whether it arrived as a file or as a SQL dump."""
    if path.suffix in (".gz", ".sql", ".dump"):
        text = ""
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8", errors="replace") as stream:
            text = stream.read()
        memory = sqlite3.connect(":memory:")
        memory.executescript(text)
        return memory
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def migrate(source_path: Path, target_path: str | None = None, log=print) -> dict[str, int]:
    source = _open_source(source_path)
    target = db.connect(target_path or db.DEFAULT_DB)
    counts = {"preferences": 0, "watched": 0, "history": 0, "titles": 0, "availability": 0}
    legacy = "type" not in _table_columns(source, "titles")
    kind = "movie" if legacy else None

    try:
        with target:
            if legacy:
                for row in source.execute("SELECT tmdb_id, title, original_title, language, release_date, year,"
                                         " overview, rating, votes, popularity, genres, poster, updated_at"
                                         " FROM titles"):
                    target.execute(
                        """INSERT OR IGNORE INTO titles (type, tmdb_id, title, original_title, language,
                                                         release_date, year, overview, rating, votes, popularity,
                                                         genres, poster, updated_at)
                           VALUES ('movie',?,?,?,?,?,?,?,?,?,?,?,?,?)""", tuple(row))
                    counts["titles"] += 1
                for row in source.execute("SELECT tmdb_id, provider, seen_at FROM availability"):
                    target.execute("INSERT OR IGNORE INTO availability (type, tmdb_id, provider, seen_at)"
                                   " VALUES ('movie',?,?,?)", tuple(row))
                    counts["availability"] += 1
                for row in source.execute("SELECT tmdb_id, rating, updated_at FROM preferences"):
                    target.execute("INSERT OR REPLACE INTO preferences (type, tmdb_id, rating, updated_at)"
                                   " VALUES ('movie',?,?,?)", tuple(row))
                    counts["preferences"] += 1
                for row in source.execute("SELECT tmdb_id, watched_at FROM watched_titles"):
                    target.execute("INSERT OR REPLACE INTO watched_titles (type, tmdb_id, watched_at)"
                                   " VALUES ('movie',?,?)", tuple(row))
                    counts["watched"] += 1
            else:
                for row in source.execute("SELECT type, tmdb_id, rating, updated_at FROM preferences"):
                    target.execute("INSERT OR REPLACE INTO preferences (type, tmdb_id, rating, updated_at)"
                                   " VALUES (?,?,?,?)", tuple(row))
                    counts["preferences"] += 1
                for row in source.execute("SELECT type, tmdb_id, watched_at FROM watched_titles"):
                    target.execute("INSERT OR REPLACE INTO watched_titles (type, tmdb_id, watched_at)"
                                   " VALUES (?,?,?)", tuple(row))
                    counts["watched"] += 1
            for row in source.execute("SELECT source, started_at, ended_at, package, title, detail FROM history"):
                target.execute(
                    """INSERT OR IGNORE INTO history (source, started_at, ended_at, package, title, detail)
                       VALUES (?,?,?,?,?,?)""", tuple(row))
                counts["history"] += 1
    finally:
        source.close()
        target.close()
    log(", ".join(f"{key}: {value}" for key, value in counts.items()))
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--db", default=str(db.DEFAULT_DB))
    args = parser.parse_args(argv)
    migrate(args.source, args.db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
