# The Fire TV

Three separate things happen over ADB, and it is worth keeping them apart:

| | what it does | needs ADB? |
|---|---|---|
| **watch capture** | notices what you watch and records it | yes |
| **open on TV** | opens a title in the provider's own app | yes |
| **install the add-on** | adds TV Shelf to Stremio | yes, once |

## Enabling ADB on the television

On a Fire TV: **Settings → My Fire TV → Developer options → ADB debugging: on**.
(Developer options are hidden until you have pressed the settings row about seven
times.) The TV then listens on port 5557 by default, or 5555 with wireless debugging.

Find its address — on the TV, **Settings → Network → Your IP** — and connect:

```sh
adb connect 192.0.2.50:5555
adb devices
```

The first connection shows `unauthorized` until the television asks you to allow
debugging. Accept the prompt. After that:

```
192.0.2.50:5555    device
```

Put the address in your config file so the service stops guessing:

```json
{ "device": "192.0.2.50:5555" }
```

### If ADB is refused

* Some televisions only allow ADB over the network while wireless debugging is on.
* If the television shows "unauthorized", run `adb kill-server && adb start-server`
  and connect again, then accept the prompt.
* A television that has never trusted a machine shows the pairing dialog on screen
  with a six-digit code.

## Watch capture

The capture agent is the piece that makes the recommender honest: it turns "what you
actually watched" into a signal, which is the thing a recommendation engine is
usually missing.

```sh
python -m tvshelf.capture --server http://127.0.0.1:8765 --once --dry-run
```

`--once --dry-run` prints what it would record and changes nothing — always do this
first. Remove those flags to run it continuously; add `--token` if you set
`TVSHELF_TOKEN`.

How it decides:

1. It polls the foreground activity over ADB.
2. While your media app is on screen, it reads the Android media session for the
   title that is playing.
3. While Stremio is on screen, it reads the view hierarchy for the title you are
   looking at.
4. A video app that holds the screen for two minutes after a title was on screen in
   Stremio is treated as a watch.

Only confident matches are recorded: a title has to match a title in the database by
name before anything is written. When it is unsure, it records nothing — a recommender
that learns from wrong data is worse than one that learns from less data.

Run it as a service:

```sh
cp deploy/tvshelf-capture.service ~/.config/systemd/user/
systemctl --user enable --now tvshelf-capture.service
```

## Opening a title on the television

The **Open on TV** button in the browser interface finds a verified watch link for the
service and opens it in that service's own app.

It is deliberately strict. A link is only followed when it is HTTPS, on one of the
hosts you listed for that service, with no credentials in it and no unusual port. The
link is then opened with an Android intent pinned to that app's package, so the
television lands on the title's page rather than a search result.

```sh
python -m tvshelf.catalogue   # refresh the availability data first
```

If a service has no deep link for a title, the button falls back to the service's
homepage and the television opens the app instead. Playback is never automatic: the
television shows you the page, and you press play.

## Installing the Stremio add-on on the television

See [STREMIO.md](STREMIO.md). In short, once the add-on is reachable over HTTPS:

```sh
adb shell am start -a android.intent.action.VIEW \
  -d "stremio://your-host:8444/stremio/manifest.json" com.stremio.one
```

and press **Install** on the television.

## Troubleshooting

**`adb devices` shows nothing.** The television and this machine are on different
networks, or wireless debugging is off, or the address is wrong.

**`failed to authenticate`.** The television has not accepted this machine's key.
Delete the key with `adb kill-server`, reconnect and accept the prompt.

**The capture agent records nothing.** Run it with `--once --dry-run` and read the
output. If it says the media session has no title, the app you watch in does not
publish one — use the browser interface's **Mark watched** instead, or import your
history.

**Captures the wrong title.** The agent matches on the last title Stremio showed. If
you browse a lot before playing something, the capture can be off by one. Delete it
in the history list and mark the right one.

**The television is asleep.** The agent never wakes it: it only reads state, and it
does not poll when ADB reports the device as unavailable.
