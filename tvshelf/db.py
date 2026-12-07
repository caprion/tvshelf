"""Local catalogue, taste signals and cached recommendations.

Schema history
--------------
v1 stored movies only, keyed by TMDB id alone. TMDB ids are unique per media type but
movie 1399 and series 1399 are different titles, so v2 keys everything by
``(type, tmdb_id)`` where type is ``movie`` or ``tv``. :func:`migrate` upgrades a v1
database in place, keeping every title, preference and watch mark.
"""

import sqlite3
from pathlib import Path

from .config import database_path

DEFAULT_DB = database_path()

SCHEMA = """
CREATE TABLE IF NOT EXISTS titles (
    type TEXT NOT NULL DEFAULT 'movie',
    tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    language TEXT,
    release_date TEXT,
    year INTEGER,
    overview TEXT,
    rating REAL,
    votes INTEGER,
    popularity REAL,
    genres TEXT,
    keywords TEXT,
    people TEXT,
    runtime INTEGER,
    poster TEXT,
    seasons INTEGER,
    episodes INTEGER,
    origin_country TEXT,
    updated_at TEXT,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS availability (
    type TEXT NOT NULL DEFAULT 'movie',
    tmdb_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (type, tmdb_id, provider),
    FOREIGN KEY (type, tmdb_id) REFERENCES titles(type, tmdb_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    package TEXT,
    title TEXT,
    detail TEXT,
    type TEXT,
    tmdb_id INTEGER,
    UNIQUE (source, started_at, title)
);
CREATE INDEX IF NOT EXISTS idx_history_started ON history(started_at);
CREATE TABLE IF NOT EXISTS preferences (
    type TEXT NOT NULL DEFAULT 'movie',
    tmdb_id INTEGER NOT NULL,
    rating INTEGER NOT NULL CHECK (rating IN (-1, 1)),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS watched_titles (
    type TEXT NOT NULL DEFAULT 'movie',
    tmdb_id INTEGER NOT NULL,
    watched_at TEXT NOT NULL,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS candidates (
    type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    overview TEXT,
    year INTEGER,
    release_date TEXT,
    language TEXT,
    genres TEXT,
    keywords TEXT,
    people TEXT,
    starring TEXT,
    directors TEXT,
    writers TEXT,
    creators TEXT,
    collection TEXT,
    runtime INTEGER,
    rating REAL,
    votes INTEGER,
    popularity REAL,
    poster TEXT,
    seasons INTEGER,
    episodes INTEGER,
    origin_country TEXT,
    origin TEXT NOT NULL,
    seeds TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS taste_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('like', 'dislike', 'watched', 'rated')),
    value REAL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (type, tmdb_id, kind, source)
);
CREATE TABLE IF NOT EXISTS embeddings (
    type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    profile_hash TEXT NOT NULL,
    vec BLOB NOT NULL,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS recommendations (
    type TEXT NOT NULL,
    rank INTEGER NOT NULL,
    tmdb_id INTEGER NOT NULL,
    score REAL NOT NULL,
    reason TEXT,
    parts TEXT,
    generated_at TEXT NOT NULL,
    PRIMARY KEY (type, rank)
);
CREATE INDEX IF NOT EXISTS idx_recommendations_type ON recommendations(type, rank);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS pending_watches (
    type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    title TEXT,
    provider TEXT,
    opened_at TEXT NOT NULL,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS watchlist (
    type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    added_at TEXT NOT NULL,
    note TEXT,
    source TEXT,
    PRIMARY KEY (type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS credits (
    type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    person_id INTEGER,
    name TEXT NOT NULL,
    job TEXT,
    department TEXT,
    ord INTEGER,
    PRIMARY KEY (type, tmdb_id, name, job)
);
CREATE INDEX IF NOT EXISTS idx_credits_person ON credits(person_id);
CREATE INDEX IF NOT EXISTS idx_credits_title ON credits(type, tmdb_id);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open the database. The path is resolved at call time so it can be overridden."""
    path = Path(path or DEFAULT_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(SCHEMA)
    migrate(connection)
    return connection


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _add_columns(connection: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    """Add columns that a newer schema expects but an older database does not have."""
    existing = _columns(connection, table)
    if not existing:
        return
    for name, definition in columns.items():
        if name in existing:
            continue
        try:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        except sqlite3.Error:
            pass


def migrate(connection: sqlite3.Connection) -> bool:
    """Upgrade a v1 (movies only) database to the v2 schema. Returns True when it changed."""
    columns = _columns(connection, "titles")
    if columns and "type" not in columns:
        _migrate_v1(connection)
        columns = _columns(connection, "titles")
    _add_columns(connection, "candidates", {
        "starring": "TEXT", "directors": "TEXT", "writers": "TEXT", "creators": "TEXT",
        "collection": "TEXT", "people": "TEXT", "keywords": "TEXT",
    })
    _add_columns(connection, "titles", {"people": "TEXT", "keywords": "TEXT"})
    return True


def _migrate_v1(connection: sqlite3.Connection) -> None:
    with connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.executescript("""
            ALTER TABLE titles RENAME TO titles_v1;
            ALTER TABLE availability RENAME TO availability_v1;
            ALTER TABLE preferences RENAME TO preferences_v1;
            ALTER TABLE watched_titles RENAME TO watched_titles_v1;
        """)
        connection.executescript(SCHEMA)
        connection.executescript("""
            INSERT OR IGNORE INTO titles (type, tmdb_id, title, original_title, language, release_date,
                                         year, overview, rating, votes, popularity, genres, poster, updated_at)
            SELECT 'movie', tmdb_id, title, original_title, language, release_date, year, overview,
                   rating, votes, popularity, genres, poster, updated_at FROM titles_v1;
            INSERT OR IGNORE INTO availability (type, tmdb_id, provider, seen_at)
            SELECT 'movie', tmdb_id, provider, seen_at FROM availability_v1;
            INSERT OR IGNORE INTO preferences (type, tmdb_id, rating, updated_at)
            SELECT 'movie', tmdb_id, rating, updated_at FROM preferences_v1;
            INSERT OR IGNORE INTO watched_titles (type, tmdb_id, watched_at)
            SELECT 'movie', tmdb_id, watched_at FROM watched_titles_v1;
            DROP TABLE titles_v1;
            DROP TABLE availability_v1;
            DROP TABLE preferences_v1;
            DROP TABLE watched_titles_v1;
        """)
        connection.execute("PRAGMA foreign_keys=ON")
    return True
