"""Every button, and what it does to every list.

The rules the interface promises:

* **Like** — the title stops being recommended, but stays in the catalogue.
* **Not for me** — the title disappears from every list: recommendations, the
  underrated row, the subscription catalogue, the queue, and the add-on rows.
* **Mark watched** — it stops being recommended, leaves the queue, and stays in the
  catalogue marked as watched.
* **Watch later** — it joins the queue, shows in the add-on's *Watch later* row, and
  stops being recommended.

These are the rules a household actually notices, so they are tested rather than
assumed.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tvshelf import config, db, notice, recommend, server
from tvshelf.config import subscriptions


class ButtonTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "buttons.db"
        self.connection = db.connect()
        self.provider = next(iter(subscriptions()))
        now = "2026-01-01T00:00:00+00:00"
        for tmdb_id, title, rating, votes in ((1, "Liked Film", 8.0, 5000),
                                              (2, "Rejected Film", 7.5, 4000),
                                              (3, "Seen Film", 8.5, 9000),
                                              (4, "Queued Film", 7.8, 3000),
                                              (5, "Plain Film", 7.0, 2000)):
            self.connection.execute(
                """INSERT INTO titles (type, tmdb_id, title, language, year, genres, rating, votes,
                                       popularity, overview, updated_at)
                   VALUES ('movie', ?, ?, 'en', 2020, 'Drama, Thriller', ?, ?, 20.0, 'A film.', ?)""",
                (tmdb_id, title, rating, votes, now))
            self.connection.execute(
                "INSERT INTO availability (type, tmdb_id, provider, seen_at) VALUES ('movie', ?, ?, ?)",
                (tmdb_id, self.provider, now))
            self.connection.execute(
                """INSERT INTO candidates (type, tmdb_id, title, genres, rating, votes, popularity, year,
                                           origin, keywords, overview, updated_at)
                   VALUES ('movie', ?, ?, 'Drama, Thriller', ?, ?, 20.0, 2020, 'test', 'crime', 'A film.', ?)""",
                (tmdb_id, title, rating, votes, now))
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    # -- helpers -------------------------------------------------------
    def catalogue_ids(self, **params):
        query = {"page": ["1"]}
        query.update({key: [value] for key, value in params.items()})
        return {row["tmdb_id"] for row in server.movies(query)["results"]}

    def recommended_ids(self):
        recommend.generate(self.connection, "movie", limit=50, log=lambda *a: None)
        return {item["tmdb_id"] for item in recommend.recommendations(self.connection, "movie", 50)}

    def addon_ids(self, catalog_id):
        from tvshelf import addon
        return {int(meta["id"].split(":")[1]) for meta in addon.catalog(self.connection, "movie", catalog_id)["metas"]}

    # -- tests ---------------------------------------------------------
    def test_like_stops_the_recommendations_but_keeps_the_catalogue(self):
        server.save_preference({"id": 1, "type": "movie", "rating": 1})
        self.assertNotIn(1, self.recommended_ids())
        self.assertIn(1, self.catalogue_ids())

    def test_not_for_me_hides_the_title_everywhere(self):
        server.save_preference({"id": 2, "type": "movie", "rating": -1})
        self.assertNotIn(2, self.recommended_ids())
        self.assertNotIn(2, self.catalogue_ids())
        self.assertNotIn(2, self.catalogue_ids(for_you="1"))
        self.assertNotIn(2, self.addon_ids("tvshelf-picked"))
        self.assertNotIn(2, self.addon_ids("tvshelf-hidden"))

    def test_watching_hides_it_from_suggestions_and_the_queue(self):
        server.save_watchlist({"tmdb_id": 4, "type": "movie", "queued": True})
        self.assertIn(4, [item["tmdb_id"] for item in server.watchlist()])
        server.save_watched({"id": 4, "type": "movie", "watched": True})
        self.assertNotIn(4, [item["tmdb_id"] for item in server.watchlist()])
        self.assertNotIn(4, self.recommended_ids())

    def test_queue_leaves_the_queue_when_rejected(self):
        server.save_watchlist({"tmdb_id": 3, "type": "movie", "queued": True})
        server.save_preference({"id": 3, "type": "movie", "rating": -1})
        self.assertNotIn(3, [item["tmdb_id"] for item in server.watchlist()])

    def test_queued_titles_are_not_recommended_again(self):
        server.save_watchlist({"tmdb_id": 4, "type": "movie", "queued": True})
        self.assertNotIn(4, self.recommended_ids())
        self.assertIn(4, [item["tmdb_id"] for item in server.watchlist()])

    def test_the_queue_reaches_the_add_on_row(self):
        server.save_watchlist({"tmdb_id": 4, "type": "movie", "queued": True})
        self.assertIn(4, self.addon_ids("tvshelf-queue"))

    def test_undo_restores_a_title(self):
        server.save_preference({"id": 2, "type": "movie", "rating": -1})
        self.assertNotIn(2, self.catalogue_ids())
        server.save_preference({"id": 2, "type": "movie", "rating": 1})
        self.assertIn(2, self.catalogue_ids())

    def test_watched_titles_stay_in_the_catalogue_marked(self):
        server.save_watched({"id": 3, "type": "movie", "watched": True})
        rows = {row["tmdb_id"]: row for row in server.movies({"page": ["1"]})["results"]}
        self.assertIn(3, rows)
        self.assertTrue(rows[3]["watched"])

    def test_the_filters_still_work(self):
        self.assertEqual(self.catalogue_ids(provider=self.provider), {1, 2, 3, 4, 5})
        self.assertEqual(self.catalogue_ids(q="Rejected"), {2})
        self.assertEqual(self.catalogue_ids(genre="Thriller"), {1, 2, 3, 4, 5})
        with self.assertRaises(ValueError):
            self.catalogue_ids(provider="Not A Provider")
        with self.assertRaises(ValueError):
            self.catalogue_ids(language="zz")


if __name__ == "__main__":
    unittest.main()


class TypeFilterTests(unittest.TestCase):
    """The type filter has to actually filter."""

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "types.db"
        self.connection = db.connect()
        now = "2026-01-01T00:00:00+00:00"
        for tmdb_id, title in ((1, "A Film"), (2, "A Series")):
            kind = "movie" if tmdb_id == 1 else "tv"
            self.connection.execute(
                """INSERT INTO titles (type, tmdb_id, title, language, year, genres, rating, votes,
                                       popularity, overview, updated_at)
                   VALUES (?, ?, ?, 'en', 2020, 'Drama', 7.5, 900, 20.0, 'A thing.', ?)""",
                (kind, tmdb_id, title, now))
            self.connection.execute(
                "INSERT INTO availability (type, tmdb_id, provider, seen_at) VALUES (?, ?, 'Example', ?)",
                (kind, tmdb_id, now))
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def ids(self, **params):
        query = {"page": ["1"]}
        query.update({key: [value] for key, value in params.items()})
        return {row["tmdb_id"] for row in server.movies(query)["results"]}

    def test_series_filter_returns_only_series(self):
        self.assertEqual(self.ids(type="tv"), {2})
        self.assertEqual(self.ids(type="movie"), {1})

    def test_no_filter_returns_both(self):
        self.assertEqual(self.ids(type=""), {1, 2})

    def test_the_total_reflects_the_filter(self):
        self.assertEqual(server.movies({"type": ["tv"], "page": ["1"]})["total"], 1)
        self.assertEqual(server.movies({"type": ["movie"], "page": ["1"]})["total"], 1)
        self.assertEqual(server.movies({"type": [""], "page": ["1"]})["total"], 2)

    def test_an_unknown_type_is_refused(self):
        with self.assertRaises(ValueError):
            self.ids(type="film")


class ApiShapeTests(unittest.TestCase):
    """The browser expects lists; the database stores strings."""

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "shape.db"
        self.connection = db.connect()
        self.connection.execute(
            """INSERT INTO titles (type, tmdb_id, title, language, year, genres, rating, votes,
                                   popularity, overview, updated_at)
               VALUES ('movie', 1, 'A Film', 'en', 2020, 'Drama, Thriller, Crime', 7.5, 900, 20.0, 'A film.', 'now')""")
        self.connection.execute(
            "INSERT INTO availability (type, tmdb_id, provider, seen_at) VALUES ('movie', 1, 'Example', 'now')")
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def test_genres_and_providers_are_lists(self):
        rows = server.movies({"page": ["1"], "type": ["movie"]})["results"]
        self.assertIsInstance(rows[0]["genres"], list)
        self.assertIsInstance(rows[0]["providers"], list)
        self.assertEqual(rows[0]["genres"], ["Drama", "Thriller", "Crime"])
        self.assertEqual(rows[0]["providers"], ["Example"])
        self.assertIsInstance(rows[0]["queued"], bool)


class NoticeTests(unittest.TestCase):
    """Errors have to be recorded where the interface can find them."""

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "notices.db"
        self.original_data = config.data_dir
        config.data_dir = lambda: Path(self.folder.name)
        notice.clear()

    def tearDown(self):
        notice.clear()
        config.data_dir = self.original_data
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def test_a_notice_is_recorded_and_read_back(self):
        notice.report("refresh", "the catalogue could not be built", "timeout")
        entries = notice.recent()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["source"], "refresh")
        self.assertEqual(entries[0]["message"], "the catalogue could not be built")
        self.assertEqual(entries[0]["detail"], "timeout")

    def test_the_same_failure_folds_into_one_entry(self):
        notice.report("capture", "the television is not answering")
        notice.report("capture", "the television is not answering")
        entries = notice.recent()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["count"], 2)

    def test_different_failures_are_kept_apart(self):
        notice.report("capture", "the television is not answering")
        notice.report("refresh", "the catalogue could not be built")
        self.assertEqual(len(notice.recent()), 2)

    def test_clearing_empties_the_log(self):
        notice.report("refresh", "something went wrong")
        notice.clear()
        self.assertEqual(notice.recent(), [])

    def test_a_job_records_how_it_went(self):
        connection = db.connect()
        notice.note_job(connection, "refresh", "ok")
        status = notice.job_status(connection)
        self.assertEqual(status["refresh"]["last_result"], "ok")
        self.assertIsNotNone(status["refresh"]["last_run"])
        connection.close()


class PendingWatchTests(unittest.TestCase):
    """A title opened from the interface is remembered, so a watch can be attributed."""

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "pending.db"
        self.connection = db.connect()
        self.connection.execute(
            """INSERT INTO titles (type, tmdb_id, title, language, year, genres, rating, votes,
                                   popularity, overview, updated_at)
               VALUES ('movie', 1, 'A Film', 'en', 2020, 'Drama', 7.5, 900, 20.0, 'A film.', 'now')""")
        self.connection.commit()

    def tearDown(self):
        self.connection.close()
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def test_a_pending_watch_is_found_by_provider_or_package(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connection:
            self.connection.execute(
                "INSERT INTO pending_watches (type, tmdb_id, title, provider, opened_at)"
                " VALUES ('movie', 1, 'A Film', 'Prime Video', ?)", (now,))
        server.pending_watch("Prime Video")
        self.assertEqual(server.pending_watch("Prime Video"), 1)
        # The Android package of the app is accepted too.
        self.assertEqual(server.pending_watch("com.amazon.firebat"), 1)

    def test_an_old_pending_watch_is_not_used(self):
        with self.connection:
            self.connection.execute(
                "INSERT INTO pending_watches (type, tmdb_id, title, provider, opened_at)"
                " VALUES ('movie', 1, 'A Film', 'Prime Video', '2020-01-01T00:00:00+00:00')")
        self.assertIsNone(server.pending_watch("Prime Video"))


class SeverityTests(unittest.TestCase):
    """Errors and notes are different things and are shown as such."""

    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "severity.db"
        self.original_data = config.data_dir
        config.data_dir = lambda: Path(self.folder.name)
        notice.clear()

    def tearDown(self):
        notice.clear()
        config.data_dir = self.original_data
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def test_a_note_is_not_an_error(self):
        notice.report("capture", "something was noted", severity="info")
        notice.report("server", "something broke")
        entries = notice.recent()
        severities = {entry["message"]: entry["severity"] for entry in entries}
        self.assertEqual(severities["something was noted"], "info")
        self.assertEqual(severities["something broke"], "error")

    def test_the_default_is_an_error(self):
        notice.report("server", "it broke")
        self.assertEqual(notice.recent()[0]["severity"], "error")
