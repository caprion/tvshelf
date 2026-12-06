# Troubleshooting

## The service will not start

```sh
journalctl --user -u tvshelf.service -n 50
```

* **`TMDB_TOKEN` is not set.** The service reads `~/.config/tv-shelf/env`. Check it
  exists and has mode 0600.
* **Address already in use.** Another copy is running: `ss -tlnp | grep 8765`.
* **The database is locked.** Two services against the same file. Stop the other one.

## The catalogue is empty

```sh
python -m tvshelf.refresh --catalogue
```

* **No subscriptions matched.** TMDB does not list your services in your region, or
  the names in `aliases` do not match exactly. The log says
  `TMDB has no India listing for: ...`. Find TMDB's names for your services:
  `https://api.themoviedb.org/3/watch/providers/movie?watch_region=IN`.
* **Nothing in your language.** `languages` is a mapping of ISO code to a name. The
  original language of a title must match one of them.

## The recommendations look like a popularity chart

There is not enough taste signal. Like a few things, mark what you have watched, or
import your history ([HISTORY.md](HISTORY.md)). Then:

```sh
python -m tvshelf.refresh --recommend
```

If it still looks flat, check what the model thinks you like:

```sh
curl -s http://127.0.0.1:8765/api/taste | python3 -m json.tool
```

If `cold` is true, no signal has arrived yet.

## The Stremio rows are empty

* Rescore: `python -m tvshelf.refresh --recommend`.
* Check the add-on directly:
  `curl -s https://your-host:8444/stremio/catalog/movie/tvshelf-picked.json | head`.
* Stremio caches the manifest. After a version change, reinstall the add-on.

## The Fire TV will not accept ADB

See [FIRETV.md](FIRETV.md). In short: wireless debugging on, `adb connect
host:5555`, accept the prompt on the television.

## The capture agent records nothing

```sh
python -m tvshelf.capture --server http://127.0.0.1:8765 --once --dry-run
```

* `device offline` — the television is asleep or the address is wrong.
* The media session has no title — the app you watch in does not publish one. Use
  **Mark watched** in the browser interface instead.
* Nothing is recorded when the match is uncertain. That is deliberate.

## Requests fail with 403

Write endpoints check the `Host` and `Origin` headers against the address the service
is bound to. If you publish through a proxy, forward `Host`:

```nginx
proxy_set_header Host $host;
```

## The browser interface shows old recommendations

The interface reads the cached ranking, which is rebuilt by the timer or by
`python -m tvshelf.refresh --recommend`. The cache is deliberate: scoring eight
thousand candidates on every page load would be silly.

## Everything is slow

* The service is single-threaded per request and the scoring is CPU-bound. It is
  cached for exactly this reason.
* A cold candidate pool takes minutes to build the first time. Later runs only fetch
  what changed.
* If the machine is small, lower the pool size with `TVSHELF_DETAIL_LIMIT=600`.

## The database is growing

The candidate pool keeps every title it has seen. To prune it, delete rows from the
`candidates` table that are not on your subscriptions and not in the recommendations:

```sh
sqlite3 ~/tv-shelf/data/tvshelf.db \
  "DELETE FROM candidates WHERE origin='popular' AND popularity < 5;"
python -m tvshelf.refresh --recommend
```
