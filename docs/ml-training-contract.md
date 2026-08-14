# ML training contract (QV-088)

What "out-of-sample" means in this system, written down once so the champion/challenger gate
(QV-089) inherits a definition instead of re-deriving one.

Companion to the generated [`feature-catalog.md`](feature-catalog.md), which documents the *inputs*.
This document covers the *target*, the *split*, and the *record*.

## The label

| | |
|---|---|
| Column | `label_fwd_return_{horizon}` (e.g. `label_fwd_return_21`) |
| Definition | Forward return of adjusted close over the next `horizon` **trading sessions** |
| Row dated `D` | Carries the return realised over `D+1 … D+horizon` |
| Source | `market_data.repositories.adjusted_close_panel` — adjusted, so splits and dividends are not mistaken for returns |
| Built by | `quantvista.ml.labels.build_labels` |

Three rules, each test-enforced:

1. **The horizon is sessions, not rows or calendar days.** Every stock is reindexed onto the
   canonical session spine (`trading_calendar.sessions_in_range`) first, so a halted or thinly
   traded name cannot receive a shorter horizon than its peers.
2. **Unobservable labels are dropped, never imputed.** A row whose `D+horizon` lies beyond the data
   has no label and leaves the training set. Filling it invents a target the model will learn.
3. **The label is returned in its own frame**, joined at training time — so a feature-selection bug
   cannot pick it up by accident.

The forward shift in `labels.py` is deliberate and is the only forward-looking operation in the
pipeline. In `features.py` the same shift would be a leak.

## The split

Walk-forward, expanding window, with two independent subtractions
(`quantvista.ml.splits.walk_forward_splits`):

```
 ── train ──────────────────┐  embargo │  purge  │──── test ────
                            └──────────┴─────────┘
                              (removed from training)
```

| Control | Default | Removes | Because |
|---|---|---|---|
| **Purge** | `= horizon` | Sessions whose label window overlaps the test period | A row dated `D` observes returns through `D+horizon`; if that reaches the test window it has already seen part of the outcome |
| **Embargo** | 5 sessions | A further band immediately before the test window | Even after purging, adjacent rows share regime, fundamentals and overlapping rolling features |
| **`min_train`** | 63 sessions | — | Below the longest feature window, rolling columns are partially null |

Guaranteed by construction, not convention:

- `max(train) < min(test)` for every fold — `Fold.__post_init__` raises otherwise.
- No training row's label window intersects the test window.
- A configuration too short to produce honest folds **raises** rather than returning an empty list.
  An empty fold list would otherwise read as "no leakage found".

There is no shuffle parameter and no random state. Random K-fold on this panel is not a
configuration option.

### What purge and embargo do *not* do

They remove training **rows**, not **columns**. A feature that encodes the label (or is computed
with a forward-looking window) stays leaky after purging — that is feature engineering's
responsibility, guarded in QV-087. Keeping this boundary explicit matters: an early draft of the
leakage test asserted a statistical collapse that does not occur, and would have been theatre.

## The metric

Cross-sectional, because the question is "which stocks rank best today":

- **rank IC** — Spearman correlation between predicted and realised ranks **within each test date**,
  averaged across dates.
- **rank ICIR** — mean IC / std IC across folds. A good average IC with large fold-to-fold variance
  is not a usable signal.
- **hit rate** — share of test dates with positive IC.

A high pooled R² is not reported on purpose: across dates it mostly measures the market's common
movement, not stock selection.

## The record

Every run is written to `ml_training_runs` (global table, no RLS — a trained model is reference
data). `model_version` is a deterministic fingerprint over the feature set, split parameters, model
and seed, so:

- the same experiment always produces the same version, and re-running **upserts**;
- two runs sharing a version really are the same experiment.

`n_folds`, `horizon` and `embargo` are stored as **queryable columns**, not buried in JSON, so the
promotion gate can reject a challenger evaluated with a weaker embargo than the champion.

Artifacts go to the object store (QV-067 seam) under `ml/models/{model_version}/model.bin`, with the
URI recorded on the run.

> **Non-finite metrics are stored as `null`.** `rank_icir` is genuinely undefined with a single fold
> or zero IC variance. JSON has no `NaN`, and `jsonb` rejects it — `null` is the honest encoding.

## The promotion rule (QV-089)

A model is promoted only when it **beats the factor composite** on the same bias-controlled
backtest. The comparison runs through the existing engine via `ml.ranking.MLRankedData`, so QV-063's
PIT firewall, QV-064's survivorship-free universe and the QV-066 counterfactual guards apply to the
challenger unchanged — there is deliberately no second backtest path.

Rules run in order and short-circuit (`ml.promotion.evaluate`):

| # | Rule | Why it is where it is |
|---|---|---|
| 1 | Leakage controls at least as strict as the champion's | **First, before any metric.** A challenger evaluated at `embargo=0` usually beats one at `embargo=5` *because* it is leakier. Compare metrics first and the gate rewards leakage |
| 2 | Both metrics present and finite | "Could not evaluate" is a rejection, never a `0.0` that reads as a legitimate loss |
| 3 | Challenger beats baseline by more than `min_margin` (default 0.05) | `>` not `>=` — a tie does not promote |

Strictness is compared **per control**: a longer embargo does not buy fewer folds, and a different
`horizon` is not comparable at all (a 63-session label is a different question, not a stricter
21-session one).

**Primary metric: `information_ratio`** vs the benchmark. It asks "better *risk-adjusted* than what
we have", which raw return does not — a challenger can beat the baseline purely by taking more risk.

Every decision is recorded in `ml_promotions`, **rejections included**: a log of winners cannot
answer "why was that model not shipped". At most one champion is live, enforced by a partial unique
index rather than by application code, because demote-then-promote is a race.

## Scope

This document covers training and evaluation only. Promotion is QV-089; batch serving is QV-090;
drift monitoring is QV-091. ML output remains a **secondary, clearly labelled** signal — the
transparent factor composite stays the explainable default (`plans/05` §5).
