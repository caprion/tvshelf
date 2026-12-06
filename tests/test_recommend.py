"""Tests for the taste model, the scorer and the database migration."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tvshelf import db, recommend


def make_titles(connection, rows):
    for row in rows:
        connection.execute(
            """INSERT OR REPLACE INTO titles (type, tmdb_id, title, language, year, genres, rating, votes,
                                              popularity, overview)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (row["type"], row["tmdb_id"], row["title"], row.get("language", "en"), row.get("year"),
             row.get("genres", ""), row.get("rating"), row.get("votes"), row.get("popularity"),
             row.get("overview", "")))
    connection.commit()


class MigrationTests(unittest.TestCase):
    def test_v1_database_is_upgraded_in_place(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            connection = sqlite3.connect(path)
            connection.executescript("""
                CREATE TABLE titles (tmdb_id INTEGER PRIMARY KEY, title TEXT NOT NULL, original_title TEXT,
                    language TEXT, release_date TEXT, year INTEGER, overview TEXT, rating REAL, votes INTEGER,
                    popularity REAL, genres TEXT, poster TEXT, updated_at TEXT);
                CREATE TABLE availability (tmdb_id INTEGER NOT NULL, provider TEXT NOT NULL, seen_at TEXT NOT NULL,
                    PRIMARY KEY (tmdb_id, provider));
                CREATE TABLE preferences (tmdb_id INTEGER PRIMARY KEY, rating INTEGER NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE watched_titles (tmdb_id INTEGER PRIMARY KEY, watched_at TEXT NOT NULL);
            """)
            connection.execute("INSERT INTO titles VALUES (550, 'Fight Club', NULL, 'en', '1999-10-15', 1999,"
                               " 'A ticking-time-bomb insomniac.', 8.8, 29000, 60.0, 'Drama', '/p.jpg', 'then')")
            connection.execute("INSERT INTO availability VALUES (550, 'Prime Video', 'then')")
            connection.execute("INSERT INTO preferences VALUES (550, 1, 'then')")
            connection.execute("INSERT INTO watched_titles VALUES (550, 'then')")
            connection.commit()
            connection.close()

            upgraded = db.connect(path)
            self.assertEqual(upgraded.execute("SELECT COUNT(*) FROM titles").fetchone()[0], 1)
            row = upgraded.execute("SELECT type, title FROM titles").fetchone()
            self.assertEqual(row["type"], "movie")
            self.assertEqual(row["title"], "Fight Club")
            self.assertEqual(upgraded.execute("SELECT rating FROM preferences").fetchone()[0], 1)
            self.assertEqual(upgraded.execute("SELECT provider FROM availability").fetchone()[0], "Prime Video")
            # A series may use the same TMDB id as a film.
            upgraded.execute("INSERT INTO titles (type, tmdb_id, title) VALUES ('tv', 550, 'Fifty Fifty')")
            self.assertEqual(upgraded.execute("SELECT COUNT(*) FROM titles").fetchone()[0], 2)


class TasteTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.connection = db.connect(Path(self.folder.name) / "test.db")

    def tearDown(self):
        self.connection.close()
        self.folder.cleanup()

    def test_likes_and_dislikes_build_a_taste_profile(self):
        make_titles(self.connection, [
            {"type": "movie", "tmdb_id": 1, "title": "Liked", "genres": "Drama, Thriller"},
            {"type": "movie", "tmdb_id": 2, "title": "Rejected", "genres": "Comedy"},
        ])
        self.connection.execute("INSERT INTO preferences VALUES ('movie', 1, 1, 'now')")
        self.connection.execute("INSERT INTO preferences VALUES ('movie', 2, -1, 'now')")
        self.connection.commit()
        profile = recommend.build_taste(self.connection)
        self.assertFalse(profile.is_cold)
        self.assertEqual(len(profile.positive), 1)
        self.assertEqual(len(profile.negative), 1)
        self.assertIn((("movie", 1)), profile.liked)
        self.assertIn((("movie", 2)), profile.disliked)
        self.assertGreater(profile.genres.get("Drama", 0), 0)

    def test_scoring_prefers_similar_titles_and_ignores_seen_ones(self):
        make_titles(self.connection, [
            {"type": "movie", "tmdb_id": 1, "title": "Seed", "genres": "Drama, Thriller", "rating": 8.0,
             "votes": 5000, "popularity": 40.0},
            {"type": "movie", "tmdb_id": 2, "title": "Similar", "genres": "Drama, Thriller", "rating": 7.5,
             "votes": 900, "popularity": 8.0},
            {"type": "movie", "tmdb_id": 3, "title": "Different", "genres": "Comedy, Family", "rating": 7.5,
             "votes": 900, "popularity": 8.0},
        ])
        self.connection.execute("INSERT INTO preferences VALUES ('movie', 1, 1, 'now')")
        self.connection.commit()
        profile = recommend.build_taste(self.connection)
        rows = {row["tmdb_id"]: row for row in self.connection.execute("SELECT * FROM titles")}
        similar = recommend.score_candidate(self.connection, profile, rows[2])
        different = recommend.score_candidate(self.connection, profile, rows[3])
        recommend._finalize([similar, different], profile)
        self.assertGreater(similar.score, different.score)

        self.connection.execute("INSERT INTO watched_titles VALUES ('movie', 2, 'now')")
        self.connection.commit()
        profile = recommend.build_taste(self.connection)
        seen = recommend.score_candidate(self.connection, profile, rows[2])
        recommend._finalize([seen], profile)
        self.assertLess(seen.score, similar.score)

    def test_bayesian_rating_does_not_reward_tiny_vote_counts(self):
        self.assertLess(recommend.bayesian(10.0, 5), recommend.bayesian(8.0, 9000))
        # With few votes the prior pulls the score down; with many it moves to the real value.
        self.assertLess(recommend.bayesian(8.0, 100), 8.0)
        self.assertGreater(recommend.bayesian(8.0, 100000), 7.9)

    def test_generate_caches_a_ranking(self):
        make_titles(self.connection, [
            {"type": "movie", "tmdb_id": 1, "title": "Seed", "genres": "Drama", "rating": 8.0, "votes": 5000},
            {"type": "movie", "tmdb_id": 2, "title": "Pick", "genres": "Drama", "rating": 7.6, "votes": 800},
        ])
        for tmdb_id in (1, 2):
            self.connection.execute(
                """INSERT OR REPLACE INTO candidates (type, tmdb_id, title, genres, rating, votes, popularity,
                                                     year, origin, updated_at)
                   VALUES ('movie', ?, ?, 'Drama', 7.5, 800, 10.0, 2020, 'test', 'now')""", (tmdb_id, f"Title {tmdb_id}"))
        self.connection.execute("INSERT INTO preferences VALUES ('movie', 1, 1, 'now')")
        self.connection.commit()
        count = recommend.generate(self.connection, "movie", limit=5, log=lambda *a: None)
        self.assertEqual(count, 1)
        rows = recommend.recommendations(self.connection, "movie")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["reason"])
        # The liked title itself is not recommended back to the household.
        self.assertNotEqual(rows[0]["tmdb_id"], 1)


if __name__ == "__main__":
    unittest.main()


class QueueTests(unittest.TestCase):
    """The watch-later queue."""

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "queue.db"
        self.connection = db.connect()
        self.connection.execute(
            """INSERT INTO titles (type, tmdb_id, title, genres, rating, votes) VALUES
               ('movie', 1, 'Queued Film', 'Drama', 7.5, 900)""")
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def test_queue_round_trip(self):
        from tvshelf import server
        server.save_watchlist({"tmdb_id": 1, "type": "movie", "queued": True})
        items = server.watchlist()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["tmdb_id"], 1)
        self.assertTrue(items[0]["queued"])
        server.save_watchlist({"tmdb_id": 1, "type": "movie", "queued": False})
        self.assertEqual(server.watchlist(), [])

    def test_queue_rejects_unknown_titles(self):
        from tvshelf import server
        with self.assertRaises(ValueError):
            server.save_watchlist({"tmdb_id": 999, "type": "movie", "queued": True})
        with self.assertRaises(ValueError):
            server.save_watchlist({"tmdb_id": 1, "type": "tv", "queued": True})

    def test_queued_titles_sink_in_the_ranking(self):
        from tvshelf import recommend
        self.connection.execute(
            """INSERT OR REPLACE INTO candidates (type, tmdb_id, title, genres, rating, votes,
                                                 popularity, year, origin, updated_at)
               VALUES ('movie', 1, 'Queued Film', 'Drama', 7.5, 900, 10.0, 2020, 'test', 'now')""")
        self.connection.execute("INSERT INTO watchlist VALUES ('movie', 1, 'now', NULL, 'ui')")
        self.connection.commit()
        profile = recommend.build_taste(self.connection)
        self.assertIn(("movie", 1), profile.queued)
        row = self.connection.execute("SELECT * FROM candidates WHERE tmdb_id=1").fetchone()
        item = recommend.score_candidate(self.connection, profile, row)
        recommend._finalize([item], profile)
        self.assertLess(item.score, 0.5)
