# Getting your viewing history in

This is the highest-value thing you can do for the recommendations. Ten likes teach
the model very little; a hundred watched titles teach it what you are.

Everything lands in the same place: the `history` table, with a source and a date.
With `--link`, each entry is also matched to a TMDB title and recorded as a *watched*
signal, which is what the taste model reads.

## The sources

### Trakt — the best one

Trakt tracks both films and series, with dates, and has a long history. It needs a
client id:

```sh
export TRAKT_CLIENT_ID=your-client-id
python -m tvshelf.import_history trakt --link
```

### TMDB

If you have used TMDB's "watched" list:

```sh
python -m tvshelf.import_history tmdb --account 123456 --link
```

The account id is the number in your TMDB profile URL.

### Netflix

Download "Viewing Activity" from your Netflix account as CSV:

```sh
python -m tvshelf.import_history netflix viewing.csv --netflix-date-format mdy --link
```

`--netflix-date-format` is `mdy` or `dmy`, matching your export.

### YouTube

Your Google Takeout watch history JSON:

```sh
python -m tvshelf.import_history youtube watch-history.json --link
```

### Letterboxd

Your Letterboxd ratings CSV:

```sh
python -m tvshelf.import_history letterboxd ratings.csv --link
```

Ratings are read as a score out of ten, and high scores also count as likes.

### IMDb

Your IMDb watch history CSV:

```sh
python -m tvshelf.import_history imdb imdb.csv --link
```

### Anything else

A JSON file of your own:

```json
[
  {"tmdb_id": 680, "type": "movie", "kind": "watched"},
  {"tmdb_id": 1399, "type": "tv", "kind": "watched"}
]
```

```sh
python -m tvshelf.import_history json my-history.json
```

## Then rescore

```sh
python -m tvshelf.refresh --recommend
```

## Automatic capture

Imports only cover what someone else recorded. The capture agent watches the
television over ADB and records what you actually watch, continuously — see
[FIRETV.md](FIRETV.md).

## Checking what landed

```sh
sqlite3 ~/tv-shelf/data/tvshelf.db \
  "SELECT source, COUNT(*) FROM history GROUP BY source;"
```

and in the browser interface, the watch history section at the bottom of the page.

## Notes

* Imports are idempotent: running the same import twice does not duplicate rows.
* `--link` matches titles by name and year. Obvious remakes and foreign titles can
  match the wrong entry; check the history list and mark the wrong ones with
  **Not for me** in the browser interface, which the recommender does read.
* Imported history is also shown in the interface, next to your own marks, with the
  source it came from.
