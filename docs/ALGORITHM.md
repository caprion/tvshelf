# The algorithm, in detail

This is the long version of [RECOMMENDER.md](RECOMMENDER.md): how the ranking is
actually computed, what it measures, where it fails, and which levers are worth
pulling next.

## The shape of it

```
signals            taste profile            candidate pool          ranking
───────            ─────────────            ──────────────          ───────
likes              weighted token sets      TMDB recommendations    score per title
dislikes           (genres, keywords,       trending                → filtered
watch marks        cast, crew, franchise)   acclaimed               → diversified
imported history   + a vector centroid      regional + global       → cached
Fire TV captures
```

## 1. Signals

Every interaction becomes a weight:

| signal | weight |
|---|---|
| Like | 1.0 |
| Dislike | −1.0, and it builds an anti-profile |
| Watched (marked, imported, captured) | 0.65 |
| Rating ≥ 7 | 1.0 |
| Rating 5–6 | 0.35 |
| Rating ≤ 3 | −0.9 |

Queued titles are **not** a signal: wanting to watch something is not liking it.
They are only kept out of the way.

## 2. The taste profile

Two views of the same thing:

**Tokens** — genres, keywords, cast, directors, writers, creators, franchise, each
prefixed so "same director" and "same actor" are different kinds of evidence.
Overlap is measured as `shared / sqrt(|left| * |right|)`, which stops a title with
fifty keywords from matching everything.

**Vectors** — every title becomes a TF-IDF vector over its metadata:

| field | weight | why |
|---|---|---|
| genres | 2.0 | the strongest single signal of audience overlap |
| keywords | 2.0 | "nonlinear timeline", "based on novel" — TMDB's own tags |
| directors / creators | 2.0 | a director's other films are a taste statement |
| writers | 1.5 | |
| collection | 2.0 | franchises cluster tightly |
| starring | 1.0 | useful, but actors recur across genres |
| overview | 1.5 | the plot in the director's own words |
| title | 1.5 | |

Two details decide whether this works at all:

* **The inverse document frequency has no floor.** Words in most titles ("film",
  "story", "life") describe nothing. With a floor of 1 they stay loud enough to make
  every pair of titles look slightly similar.
* **Each field is normalised before the fields are combined** (the BM25F idea). A
  plot is a hundred words and the genre list is five; without per-field
  normalisation the plot decides every comparison and the genres get drowned out.

Measured on the real catalogue: the cosine between a liked title and the taste
centroid averages **0.59**, a random title averages **0.12**, and the 95th percentile
of random titles is **0.34**. The liked titles sit above every random title — the
signal separates cleanly.

## 3. The score

```
0.44 · similarity to taste
      0.45 · the best single match  ("like this one")
      0.20 · the centroid of what you liked, minus what you rejected
      0.35 · token overlap
0.20 · quality          (Bayesian rating: 10/10 from 12 votes does not beat 8/10 from 9,000)
0.13 · genre affinity
0.07 · popularity prior  (log-scaled, so blockbusters are not the whole list)
0.06 · availability     (on a subscription → better)
0.05 · freshness
0.05 · language affinity
−0.90  already watched, already liked or queued
−1.50  rejected
```

### The part that is easy to get wrong

The raw similarities live in a narrow band — a good match is about 0.3, a random
title about 0.06. If you map a cosine from [−1, 1] onto [0, 1] before using it, the
semantic signal is left with a spread of about 0.17, and a crude heuristic like
freshness (spread 1.0) outranks it. The ranking then quietly becomes "new and
famous" with a garnish of taste.

So the taste component is stretched against the best match in the candidate set
before the weights are applied. `TVSHELF_TASTE_MODE=rank` spreads it evenly by
percentile instead, which is more even-handed but measurably worse (see below).

### Bayesian quality

A 10/10 from twelve people does not outrank an 8/10 from nine thousand. The rating
is pulled toward a prior of 6.8 with 1,500 votes of weight.

## 4. Diversity

A greedy MMR pass re-orders the row, trading a little score for variety. Redundancy
is measured in text space, so two films with different genres but the same story are
still recognised as redundant.

## 5. Measurement

Two instruments, and the second one is the one to trust.

**Leave-one-out** hides some of your likes, rebuilds the profile without them and
asks whether they come back:

```sh
python -m tvshelf.evaluate --holdout 5 --k 20
```

With a handful of likes this is very noisy — the numbers move more when you change
the sample than when you change the algorithm.

**Fixed history** builds a coherent synthetic history once (four taste clusters plus
a tail of popular films), then runs many trials against it:

```sh
python -m tvshelf.evaluate make-history --history /tmp/h.json
python -m tvshelf.evaluate run-history --history /tmp/h.json --trials 8
```

### What it says today

A 90-title history, 8 trials, 80 hidden titles:

| | hits@20 | hits@50 | mean rank | median rank |
|---|---|---|---|---|
| **this algorithm** | **6/80** | **14/80** | 187 | **70** |
| popularity baseline | 0/80 | — | 455 | — |
| the previous version | 0/80 | 3/80 | 299 | 288 |

Read honestly: the recommender beats "popular and famous" by a wide margin, and it
finds a hidden title inside the top 20 about one time in thirteen. That is a
respectable result for a single household with no collaborative data — and it is
the number to beat when you change anything.

### What the measurements changed

* **Field normalisation (BM25F)** — before, a long plot swamped the genre list.
  Measured on the same fixed history: mean rank 299 → 187, hits@50 3/80 → 14/80.
* **Raw similarities instead of a squashed cosine** — the squashing was hiding the
  taste signal behind a heuristic.
* **Stretching against the best match** — finds 6/80 in the top 20 against 3/80 for
  the percentile spread, and a median rank of 70 against 112.
* **Field weights** — measured, and the differences were inside the noise. The
  defaults were kept; nothing was over-fitted to the benchmark.

## 6. Where it fails

* **A thin profile.** Five likes cannot support a taste model. The ranking is
  quality-led and mostly sensible, but it is not yet *yours*. This is the single
  biggest lever: importing a real history (see [HISTORY.md](HISTORY.md)) takes the
  profile from a handful of signals to hundreds.
* **Bag of words is coarse.** "Heist thriller" and "slow-burn crime drama" share no
  tags. The plot text helps, but a real embedding model would help more. Hosted
  embedding APIs were measured and throttled hard (see below), so the local layer
  is what ships; `tvshelf.embed` can replace the vectors when a provider is
  available.
* **One household, one taste.** There is no collaborative signal at all. Every
  judgement is about what this household watches.
* **Popularity is still a prior.** With no signal it decides everything, and even
  with a signal it keeps a small share of the vote.
* **The candidate pool is the ceiling.** A title the pool never saw cannot be
  recommended. The pool is built from the subscription catalogue, TMDB's
  recommendations seeded from your taste, trending and acclaimed lists — but it is
  a long tail of what exists.

## 7. What to try next

In rough order of value:

1. **Import the real history.** Netflix, YouTube, Trakt, Letterboxd. More signal
   beats every clever tweak.
2. **Watch capture on the television.** The most accurate signal there is: what you
   actually watched, with a date.
3. **Episode-level series.** "Next episode of what I am halfway through" beats
   "another series like it".
4. **Embeddings, when a provider allows it.** `tvshelf.embed --build` writes hosted
   vectors into the same table the local layer uses; the recommender uses whichever
   is present.
5. **A second taste centre.** Households often have two or three (a crime taste and
   a comedy taste). Clustering the positives and scoring against the nearest
   cluster would beat one averaged centroid.
6. **Reasons that mention why.** The reason is currently the closest liked title;
   "because you liked X, and it has the same director" would be better.

## 8. Tuning it

```sh
python -m tvshelf.evaluate make-history --history /tmp/h.json   # once
python -m tvshelf.evaluate run-history --history /tmp/h.json     # after every change
```

Knobs, all environment variables:

| variable | default | what it does |
|---|---|---|
| `TVSHELF_TASTE_MODE` | `linear` | `linear` stretches against the best match; `rank` spreads by percentile |
| `TVSHELF_TASTE_GAMMA` | `1.0` | sharpens the percentile spread |
| `TVSHELF_W_OVERVIEW` | `1.5` | weight of the plot text |
| `TVSHELF_W_GENRES` | `2.0` | weight of the genre list |
| `TVSHELF_W_KEYWORDS` | `2.0` | weight of the keyword list |
| `TVSHELF_DETAIL_LIMIT` | `1200` | how many candidates get full metadata |

The weights in `tvshelf/recommend.py` sum to one. Change them, then measure.
