# Setup, start to finish

This takes an hour the first time and about ten minutes after that.

## 0. What you need

* A machine that stays on: a spare PC, a mini PC, a Raspberry Pi 4, a small VPS.
  Python 3.10+ and about 2 GB of disk. No GPU, no pip packages.
* A [TMDB API read access token](https://www.themoviedb.org/settings/api).
  Free, and it is the only credential you strictly need.
* An Android TV or Fire TV, if you want the television side.
* [Tailscale](https://tailscale.com), if you want to reach the service from your
  phone without opening a port to the internet.

## 1. Get the code and a home for it

```sh
git clone https://github.com/OWNER/tvshelf.git ~/tvshelf
cd ~/tvshelf
```

## 2. Configure

Everything specific to you goes in one JSON file and one env file.

```sh
mkdir -p ~/.config/tv-shelf
cp examples/config.example.json ~/.config/tv-shelf/config.json
$EDITOR ~/.config/tv-shelf/config.json
```

```json
{
  "host": "127.0.0.1",
  "port": 8765,
  "device": "192.0.2.50:5555",
  "regions": ["IN"],
  "languages": {"en": "English", "hi": "Hindi"},
  "subscriptions": [
    {
      "name": "Example Streaming",
      "aliases": ["example streaming"],
      "extra_aliases": [],
      "package": "com.example.streaming",
      "homepage": "https://example.com/",
      "hosts": ["example.com", "www.example.com"]
    }
  ],
  "addon": {
    "id": "org.tvshelf.addon",
    "name": "TV Shelf",
    "version": "1.0.0",
    "description": "Personal film and series recommendations.",
    "logo": "",
    "background": ""
  }
}
```

What each field does:

| field | meaning |
|---|---|
| `host`, `port` | where the HTTP service binds. Keep it on `127.0.0.1` unless you intend to expose it directly. The systemd unit reads these from the config file. |
| `device` | your TV's address for ADB, `host:5555`. Only needed for watch capture and "open on TV". |
| `regions` | TMDB region codes. The first one is used for availability; the rest are stored as extra providers. |
| `languages` | the original languages you watch, as ISO codes. |
| `subscriptions` | your streaming services — see below. |
| `addon` | the identity Stremio shows. Change `id` if you install it twice. |

### Subscriptions

For each service you pay for:

* `name` — what you call it. Shown in the interface.
* `aliases` — the names TMDB uses for it. Match exactly; the code refuses fuzzy
  matches on purpose, because TMDB also lists channel add-ons such as
  "Lionsgate Play Amazon Channel", and you do not want those in your catalogue.
* `extra_aliases` — optional extra spellings to accept.
* `package` — the Android package of the service's TV app, so a title can be opened
  in it. Find it with `adb shell pm list packages | grep -i <service>`.
* `homepage` — where the "open the app" button goes when no deep link exists.
* `hosts` — the hosts a verified watch link may point at. The link check refuses
  anything else, so this list is a safety boundary, not a preference.

Add your own:

```json
{
  "name": "My Service",
  "aliases": ["my service"],
  "package": "com.example.myservice",
  "homepage": "https://myservice.example/",
  "hosts": ["myservice.example"]
}
```

## 3. Credentials

```sh
umask 077
printf 'TMDB_TOKEN=%s\n' 'your-tmdb-read-access-token' > ~/.config/tv-shelf/env
chmod 600 ~/.config/tv-shelf/env
```

Optional, and only if you want them:

| variable | for |
|---|---|
| `TRAKT_CLIENT_ID` | importing your Trakt watch history |
| `GEMINI_API_KEY`, `VOYAGE_API_KEY`, `OPENAI_API_KEY` | hosted embeddings instead of the local vectors. Hosted APIs throttle hard; the local layer needs none of this. |
| `TVSHELF_TOKEN` | shared secret for the watch-capture agent |

If you would rather not keep a file, export the variables in your service manager
instead — the env file is only a convenience.

## 4. Build the catalogue and the first recommendations

```sh
cd ~/tvshelf
python -m tvshelf.refresh --all
```

This runs four stages and prints what it did:

* **catalogue** — every film and series on your subscriptions, in your region and
  languages. A few thousand titles, a couple of minutes.
* **candidates** — the wider universe: TMDB's `recommendations` and `similar`
  endpoints seeded from what you have liked and watched, plus trending, acclaimed and
  popular lists. Sources are fetched at most once a day, so later runs are cheap.
* **embeddings** — optional hosted vectors. Skip it if you have no key.
* **recommendations** — scores the pool and caches the ranking. About 15 seconds for
  eight thousand candidates.

Individual stages:

```sh
python -m tvshelf.refresh --catalogue
python -m tvshelf.refresh --candidates
python -m tvshelf.refresh --recommend --limit 200
```

## 5. Run the service

```sh
python -m tvshelf.server --host 127.0.0.1 --port 8765
```

Check it:

```sh
curl -s http://127.0.0.1:8765/api/stats
```

You should see your catalogue, your candidate pool and the cached recommendations.

## 6. Teach it your taste

A recommender with no signals recommends popular films. Give it something:

* Press **Like** or **Not for me** on anything in the browser interface.
* Press **Mark watched** on what you have seen.
* Press **Watch later** on anything you want to come back to. It shows up as a
  *Watch later* row on the television, and drops off the queue when you watch it.
* Import your real history — see [HISTORY.md](HISTORY.md). This is the single biggest
  improvement you can make: a hundred watched titles beat ten likes by a wide margin.

Then rebuild the ranking:

```sh
python -m tvshelf.refresh --recommend
```

## 7. Keep it running

```sh
cp deploy/*.service* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now tvshelf.service
systemctl --user enable --now tvshelf-refresh.timer
```

The timer rescores the catalogue nightly and picks up new candidates. The service
unit reads your config and env files, so it sees changes on restart:

```sh
systemctl --user restart tvshelf.service
journalctl --user -u tvshelf.service -f
```

For a system-wide install, copy the units to `/etc/systemd/system/` and replace
`%h` with your home directory.

## 8. Reach it from your phone and your television

The service is on `127.0.0.1`, which is correct: nothing should be exposed to the
internet by accident. To reach it privately, put it behind Tailscale Serve — see
[TAILSCALE.md](TAILSCALE.md). Then install the add-on on the television — see
[STREMIO.md](docs/STREMIO.md).

## 9. Watch capture (optional but the best feature)

Once your TV accepts ADB from this machine, the capture agent notices what you watch
and turns it into signals — see [FIRETV.md](FIRETV.md).

## Where things are

| | |
|---|---|
| `~/.config/tv-shelf/config.json` | your subscriptions, regions, languages, device |
| `~/.config/tv-shelf/env` | your secrets, mode 0600 |
| `~/tvshelf/data/tvshelf.db` | everything the service knows |
| `~/tvshelf/data/` | also where the database lives if you set `"database"` |
| `~/.config/systemd/user/tvshelf*.service` | the units |

## Backing up

The whole state is one file:

```sh
sqlite3 ~/tvshelf/data/tvshelf.db ".backup '/tmp/tvshelf-backup.db'"
```

Copy that anywhere you like. There is nothing else to back up.
