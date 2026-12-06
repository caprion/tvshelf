# TV Shelf

A private film and series recommender for your household, built on TMDB, exposed to
your television through Stremio.

It does three things:

1. **Learns what you like.** Likes, dislikes, watch marks and imported viewing history
   all become signals, not just filters.
2. **Recommends past your subscriptions.** The candidate pool is the considered
   universe — TMDB's own recommendations seeded from your taste, trending, acclaimed,
   in your region and globally — while your subscriptions decide *where* something can
   be watched, not *whether* it is worth suggesting.
3. **Shows up where you actually watch.** The same service publishes a Stremio add-on
   with personal catalogue rows, so the recommendations appear on the television inside
   Stremio, not only in a browser page.
4. **Remembers what you meant to come back to.** A watch-later queue: queue a film from
   your phone, find it waiting on the television. Watching it retires it.

Everything runs on one small machine — a spare box, a mini PC, a VPS, a phone that
never sleeps. No cloud service, no account, no telemetry.

```
                    ┌────────────────── your host ──────────────────┐
  TMDB ──────────►  │ catalogue.py   films and series on your plans │
  provider site ──► │ pool.py        the wider candidate universe    │
                    │ text.py        local semantic vectors         │
                    │ recommend.py   taste model → scored ranking   │
                    │ db.py          SQLite, keyed by (type, id)    │
                    │ server.py      web UI + JSON API + add-on     │
                    │ addon.py       Stremio manifest and rows      │
                    │ capture.py     Fire TV watch logging          │
                    └──────────────┬─────────────────────────────────┘
                                   │ tailscale serve (or any reverse proxy)
                                   ▼
                https://your-host:8444/stremio/manifest.json
```

## What is in the box

| | |
|---|---|
| `tvshelf/catalogue.py` | the films and series on your subscriptions, for your region and languages |
| `tvshelf/pool.py` | the candidate universe: TMDB recommendations and similarity seeded from your taste, trending, acclaimed, regional and global |
| `tvshelf/text.py` | local TF-IDF vectors over genres, keywords, cast, crew, franchise and plot |
| `tvshelf/recommend.py` | the taste model, the score, the diversity pass and the reason for every pick |
| `tvshelf/addon.py` | the Stremio add-on: manifest, catalogue rows, metadata and "watch on" buttons |
| `tvshelf/capture.py` | watches the Fire TV over ADB and records what was watched |
| `tvshelf/import_history.py` | imports Netflix, YouTube, Trakt, TMDB, Letterboxd and IMDb history |
| `tvshelf/evaluate.py` | hides liked titles and measures whether the recommender finds them again |
| `web/` | a small dark interface for browsing, rating, queueing and marking watched |

Python 3.10 or newer. Standard library only — no dependencies to install, which is
what lets it run on a Raspberry Pi as happily as on a cloud VM.

## Setup

The full walkthrough is in [docs/SETUP.md](docs/SETUP.md). The short version:

```sh
git clone https://github.com/OWNER/tvshelf.git
cd tvshelf
cp examples/config.example.json ~/.config/tv-shelf/config.json   # edit it
mkdir -p ~/.config/tv-shelf && printf 'TMDB_TOKEN=...\n' > ~/.config/tv-shelf/env && chmod 600 ~/.config/tv-shelf/env
python -m tvshelf.refresh --all          # catalogue → candidates → recommendations
python -m tvshelf.server --host 127.0.0.1 --port 8765
```

Then, in [docs/](docs/):

| | |
|---|---|
| [SETUP.md](docs/SETUP.md) | the whole thing, start to finish |
| [FIRETV.md](docs/FIRETV.md) | ADB, watch capture, and opening a title in the provider's app |
| [STREMIO.md](docs/STREMIO.md) | installing the add-on on a Fire TV, on the web, on a phone |
| [TAILSCALE.md](docs/TAILSCALE.md) | exposing the add-on privately, and the alternatives |
| [RECOMMENDER.md](docs/RECOMMENDER.md) | how the score works, and how to tune it |
| [ALGORITHM.md](docs/ALGORITHM.md) | the long version: the text model, the measurements, where it fails, what to try next |
| [HISTORY.md](docs/HISTORY.md) | getting your viewing history in, from anywhere |
| [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | when it does not work |

## Seeing the errors

The interface shows every failure it knows about — from the page, from the service
and from the background jobs — in a panel at the top, with a badge in the header.
Repeated identical failures are folded into one entry with a count. The same list is
available as JSON at `/api/errors`, and `scripts/check_interface.sh` drives the
whole interface with a real browser against a throwaway copy of the data.

## Privacy

* The database is a single SQLite file you own. It holds your ratings and your
  history. It is never uploaded anywhere.
* No analytics, no telemetry, no crash reporting, no user accounts.
* Credentials live in `~/.config/tv-shelf/env` with mode 0600, or in your own secret
  store. Nothing secret is ever committed: `scripts/check_release.py` refuses to
  publish a tree that contains an address from a private range, a tailnet hostname,
  an API key, a database file or a stray personal name.

## Licence

MIT. See [LICENSE](LICENSE).
