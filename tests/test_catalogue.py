"""The refresh path has to be tested.

A nightly job that fails at 03:30 and nobody notices until the recommendations
stop changing is worse than no job at all. These tests run the catalogue build
against a stubbed TMDB, so a NameError in the refresh path fails here rather than
in the small hours.
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tvshelf import catalogue, config, db


class FakeTmdb:
    """Just enough of the TMDB client to drive the catalogue build."""

    def __init__(self, pages: int = 1):
        self.pages = pages
        self.calls = []

    def get(self, path, attempts=5, **params):
        self.calls.append((path, params))
        if path.startswith("/watch/providers/"):
            return {"results": [{"provider_id": 8, "provider_name": "Example Streaming"}]}
        if path.startswith("/genre/"):
            return {"genres": [{"id": 18, "name": "Drama"}, {"id": 28, "name": "Action"}]}
        if path.startswith("/discover/"):
            results = []
            for number in range(20):
                results.append({
                    "id": 1000 + number + params.get("page", 1) * 100,
                    "title": f"Film {params.get('page', 1)}-{number}",
                    "original_title": f"Film {params.get('page', 1)}-{number}",
                    "original_language": params.get("with_original_language", "en"),
                    "release_date": "2021-05-01",
                    "overview": "A film.",
                    "vote_average": 7.5,
                    "vote_count": 1200,
                    "popularity": 12.0,
                    "genre_ids": [18, 28],
                    "poster_path": "/p.jpg",
                })
            return {"results": results, "total_pages": self.pages, "page": params.get("page", 1)}
        raise AssertionError(f"unexpected TMDB path: {path}")


class CatalogueBuildTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.original_db = db.DEFAULT_DB
        db.DEFAULT_DB = Path(self.folder.name) / "catalogue.db"
        self.original_subscriptions = config.subscriptions
        config._config = {
            "subscriptions": [{"name": "Example Streaming", "aliases": ["example streaming"],
                               "package": "com.example"}],
            "regions": ["IN"],
            "languages": {"en": "English"},
        }

    def tearDown(self):
        config._config = None
        config.subscriptions = self.original_subscriptions
        db.DEFAULT_DB = self.original_db
        self.folder.cleanup()

    def test_the_catalogue_build_uses_the_configured_region(self):
        connection = db.connect()
        tmdb = FakeTmdb()
        counts = catalogue.build(connection, tmdb, max_pages=1)
        self.assertTrue(counts)
        # The region must reach TMDB on every call that needs it.
        regions = {params.get("watch_region") for path, params in tmdb.calls if "watch_region" in params}
        self.assertEqual(regions, {"IN"})
        titles = connection.execute("SELECT COUNT(*) FROM titles").fetchone()[0]
        self.assertGreater(titles, 0)
        availability = connection.execute("SELECT COUNT(*) FROM availability").fetchone()[0]
        self.assertEqual(availability, titles)
        connection.close()

    def test_series_are_built_too(self):
        connection = db.connect()
        tmdb = FakeTmdb()
        catalogue.build(connection, tmdb, max_pages=1, kinds=("tv",))
        kinds = {row["type"] for row in connection.execute("SELECT DISTINCT type FROM titles")}
        self.assertEqual(kinds, {"tv"})
        connection.close()

    def test_a_failure_during_the_build_is_visible(self):
        """A broken refresh must be reported, not swallowed."""
        from tvshelf import notice

        class BrokenTmdb(FakeTmdb):
            def get(self, path, attempts=5, **params):
                raise RuntimeError("TMDB is down")

        connection = db.connect()
        with self.assertRaises(RuntimeError):
            catalogue.build(connection, BrokenTmdb(), max_pages=1)
        connection.close()


if __name__ == "__main__":
    unittest.main()
