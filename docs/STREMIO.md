# Stremio

The service publishes a Stremio add-on. It does two jobs:

* **catalogue rows** — "Picked for you", "Underrated films", "Underrated series",
  "Acclaimed films" — so your recommendations appear on the home screen of Stremio on
  the television;
* **watch buttons** — for films on your subscriptions, a button that opens the title in
  the provider's own app.

## Reachability first

Stremio fetches the add-on over HTTPS from wherever it is running. On a Fire TV that
means the address has to be reachable from the television's network. A `127.0.0.1`
service on the server is not reachable from the television.

Put it behind a private HTTPS address first — [TAILSCALE.md](TAILSCALE.md) covers
the options. The examples below use:

```
https://your-host:8444/stremio/manifest.json
```

The add-on base URL is the part **before** `/manifest.json`. Stremio appends
`manifest.json`, `catalog/...` and `meta/...` to it.

## Install on a Fire TV

The television cannot type a long URL, so push it across with ADB:

```sh
adb shell am start -a android.intent.action.VIEW \
  -d "stremio://your-host:8444/stremio/manifest.json" com.stremio.one
```

Stremio opens its add-on installer. Press **Install**.

Other ways that work:

* Stremio Web on a laptop or phone on the same tailnet: paste the manifest URL into
  **Settings → Add-ons → Install from URL**.
* Any browser on the tailnet: `https://your-host:8444/stremio/manifest.json` opens the
  manifest, and Stremio's protocol handler takes over if Stremio is installed.

## Install on Stremio Web or a phone

Same URL, same flow. On a phone, add the PWA to your home screen and the rows sit
one tap away.

## What the rows contain

| row | type | what it is |
|---|---|---|
| Picked for you | film, series | the cached ranking, with the reason attached to the description |
| Underrated films / series | film, series | well rated by the people who voted, not famous |
| Acclaimed films | film | high rated with a real vote count |
| Watch later / Watch later (series) | film, series | your queue — things you meant to come back to |

### The watch-later queue

Queue a title in the browser interface, or with:

```sh
curl -X POST http://127.0.0.1:8765/api/watchlist \
  -H "Content-Type: application/json" \
  -d '{"tmdb_id": 680, "type": "movie", "queued": true}'
```

It appears in the **Watch later** row on the television, newest first. Marking it
watched — by hand, by import, or by the capture agent — retires it from the queue.

Queued titles are not a taste signal: wanting to watch something is not the same as
liking it. They are simply kept out of the way of new suggestions.

Every item also carries its metadata, so clicking one opens a normal detail page with
the poster, the genres, the rating and the list of your services that have it.

## Adding your own rows

Rows are declared in `tvshelf/addon.py` and served from `addon.catalog()`. A row is a
function of the type and the catalog id; the caching helpers make it cheap:

```python
CATALOGS = [
    {"id": "tvshelf-picked", "name": "Picked for you", "extra": []},
]
```

Then add it to the manifest's `catalogs` list with the matching `type`.

## The watch buttons

For a film on one of your subscriptions, the add-on returns a stream entry with an
`externalUrl` pointing at the provider's watch page and an `androidTvUrl` intent
pinned to that provider's app.

Fire TV Stremio opens `externalUrl`, and Android shows an "Open with" chooser. It does
not use `androidTvUrl`. That is a limitation of the television's Stremio build, not
of the add-on; on other platforms the intent is used.

If no deep link exists for a title, the button falls back to the provider's homepage
and says so in its title.

## When a row is empty

* **The rows are empty but the browser interface has recommendations.** The add-on
  reads the cached ranking; refresh it with `python -m tvshelf.refresh --recommend`.
* **A row is missing entirely.** Check that the add-on is installed after a version
  change: Stremio caches the manifest, and a new row needs a reinstall.
* **"Picked for you" looks like a popularity chart.** There is not enough taste
  signal yet. Like a few things, mark what you have watched, or import your history.
