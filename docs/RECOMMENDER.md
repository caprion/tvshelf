# The recommender

## What it is trying to do

Find films and series you would watch but would never have found, and explain each
pick in one sentence.

## The signals

Everything you do becomes a weighted token set over the title's fingerprint —
genres, keywords, cast, directors, writers, creators, franchise:

| signal | weight |
|---|---|
| Like | 1.0 |
| Dislike | −1.0, and it builds an *anti*-profile |
| Watched (marked, imported, or captured) | 0.65 |
| Rating 7 or above | 1.0 |
| Rating 5 to 6 | 0.35 |
| Rating 3 or below | −0.9 |

## The candidate universe

Availability decides where something can be watched, not whether it is worth
suggesting. The pool is assembled from:

* TMDB's `recommendations` and `similar` endpoints, seeded with the titles you liked
  and watched;
* trending, for films and series;
* acclaimed lists (high rating, a real vote count) and popular lists, for your region
  and globally;
* the titles on your own subscriptions.

Sources are fetched at most once a day, so a nightly run stays cheap.

## The score

```
0.42 · similarity to taste
0.20 · quality          (Bayesian rating)
0.13 · genre affinity
0.07 · popularity prior
0.06 · availability
0.05 · freshness
0.05 · language affinity
−0.90  already watched, or already liked
−1.50  rejected
```

**Quality is Bayesian.** A 10/10 from twelve people does not outrank an 8/10 from
nine thousand.

**Each component is stretched against the best value in the candidate set** before
the weights are applied. Without that calibration, quality (already 0..1) drowns out
taste (whose best match is only about 0.3), and the ranking quietly becomes "popular
acclaimed films" with a garnish of taste. This is the single easiest thing to get
wrong.

**Similarity to taste** is a blend of:

* 0.45 — the best single match: the most similar title you liked. "Like this one" is a
  stronger claim than "like the average of everything you liked".
* 0.20 — the centroid of everything you liked, minus what you rejected.
* 0.35 — token overlap, which catches "same director", "same franchise".

## The semantic layer

Tokens cannot tell you that a heist thriller and a slow-burn crime drama are the same
taste — they share no tags. So each title also becomes a bag of weighted words drawn
from its metadata: genres, keywords, cast, directors, writers, creators, franchise,
country, language, runtime, rating and the full plot. Those are TF-IDF vectors,
L2-normalised, compared by cosine.

It is computed locally, on purpose: hosted embedding APIs throttle hard, cost money,
and change their models underneath you. If you want hosted vectors anyway:

```sh
python -m tvshelf.embed --build
```

The recommender uses whichever vectors are present.

## Diversity

A row of twenty recommendations should not be twenty variations of one theme. A greedy
MMR pass then re-orders the row, trading a little raw score for variety.

## The reason

Every pick carries one sentence: *"Because you liked Game of Thrones"* or *"Because
you liked Pulp Fiction — more crime"*. If a recommendation cannot be argued with, it
is not a recommendation.

## Tuning it

The weights are at the top of `tvshelf/recommend.py`:

```python
W_SIMILARITY = 0.42
W_QUALITY = 0.20
W_GENRE = 0.13
W_AVAILABILITY = 0.06
W_POPULARITY = 0.07
W_FRESHNESS = 0.05
W_LANGUAGE = 0.05
```

They sum to one. After changing them:

```sh
python -m tvshelf.refresh --recommend
```

Things worth trying:

* **Too mainstream?** Lower `W_POPULARITY`, raise `W_SIMILARITY`.
* **Too obscure?** Raise `W_QUALITY`, raise `W_POPULARITY`.
* **Everything in one genre?** That is the taste signal being too strong; lower
  `W_SIMILARITY`, or like something from a different genre.
* **Too many films in a subscription you do not use?** Lower `W_AVAILABILITY`, or
  remove the service from `subscriptions`.

For the full treatment — the text model, the measured numbers, the failure modes
and what to try next — see [ALGORITHM.md](ALGORITHM.md).

## Measuring it

A list full of famous films looks good and recommends nothing. So the ranking is
measured by hiding titles you liked, rebuilding the profile without them, and seeing
whether they come back:

```sh
python -m tvshelf.evaluate --holdout 5 --k 20
```

It reports hits@k, precision, recall, the rank each hidden title landed at, and how
many the popularity baseline found instead. Run it before and after a change: the
baseline is the number to beat.

With a handful of likes the numbers are noisy and the ranking is still partly
quality-led — that is expected. The evaluation becomes meaningful once you have
imported a real history.
