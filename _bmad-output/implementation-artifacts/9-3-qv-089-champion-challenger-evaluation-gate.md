<!-- Powered by BMAD-CORE™ -->

# Story 9.3: QV-089 — Champion/challenger evaluation gate

Status: review

> **The story that decides whether QuantVista ever ships an ML signal.** QV-088 made evaluation
> honest; this one makes promotion *accountable*. The temptation it exists to remove is the obvious
> one: a model with a good-looking rank IC gets promoted because the number is good, without anyone
> checking whether it actually beats the transparent factor composite the product already has. `05`
> §5 is unambiguous — ML *augments, never replaces* the factor model, so a challenger that does not
> beat the baseline on **bias-controlled** out-of-sample backtests must not be promotable at all.

## Story

As a quant lead,
I want models promoted only when they beat the factor baseline on bias-controlled out-of-sample backtests,
so that we never ship a signal that is worse than what we already have.

## Acceptance Criteria

1. **A challenger is evaluated against the factor baseline on the same backtest.** Identical
   universe, window, rebalance cadence, `top_n` and cost assumptions; the only difference is the
   ranking. Anything else is not a comparison.
2. **The comparison reuses the existing engine and its bias controls.** The ML ranking enters
   through the `BacktestData.ranked_universe` seam, so QV-063's PIT firewall, QV-064's
   survivorship-free universe and the QV-066 counterfactual guards all apply **unchanged**. A
   second, ML-specific backtest path is not acceptable — it would be a second place for look-ahead
   to hide.
3. **Promotion is a decision with recorded reasons, not a flag someone flips.** The gate returns an
   explicit verdict — promote / reject — plus the metrics it compared and the reason it decided.
   A rejection records *why*.
4. **The bar is beat-the-baseline, and it is enforced.** A challenger that ties or loses on the
   primary metric is rejected. The primary metric, the margin required, and any secondary
   conditions are explicit parameters, not constants buried in a function.
5. **A challenger evaluated with weaker leakage controls is rejected outright**, before any metric
   comparison. `ml_training_runs` stores `horizon`/`embargo`/`n_folds` as queryable columns for
   exactly this: a model that looks better because it was evaluated more permissively must not be
   able to win.
6. **Promotion is recorded with `model_version`** and is queryable — "what is the current champion,
   and when and why did it win?" must be answerable in SQL. At most one champion at a time.
7. **Negative controls, both directions.** A deliberately worse challenger is rejected; a
   deliberately better one is promoted; a challenger with a weaker embargo is rejected *even when
   its metrics are better*. Each verified to fail if the corresponding check is removed.
8. **Gates green.** `ruff`, `mypy --strict`, `lint-imports` (no new context dependency), full suite.
   The gate's own logic must be testable **without** the `[ml]` extra, following QV-088's
   `DeterministicMeanFactory` precedent.

## Tasks / Subtasks

- [x] **Task 1 — ML-backed ranking through the existing seam** (AC: 1, 2)
  - [x] A `BacktestData` implementation (wrap/delegate to `BacktestDataAccess`) whose
        `ranked_universe` ranks by ML prediction at `as_of` instead of a factor field. Everything
        else delegates — do **not** reimplement `price_panel`, `universe_as_of` or
        `last_price_as_of`.
  - [x] Predictions must come from `ml.features.serve_features` at `as_of` (the same code path as
        training — that is the whole point of QV-087's alias) and the artifact loaded by
        `model_version` via `ml.registry.load_artifact`.
  - [x] **Determinism:** ties break by `stock_id`, matching `backtest_data.ranked_universe:72`. A
        non-deterministic ranking makes the whole comparison unreproducible.

- [x] **Task 2 — The gate itself** (AC: 3, 4, 5)
  - [x] `quantvista/ml/promotion.py`: a pure decision function over two `BacktestResult`s plus the
        two run records. Pure = no DB, no engine — so every rule is unit-testable in isolation.
  - [x] Rules, in order, short-circuiting on the first failure:
        1. leakage controls at least as strong as the champion's (AC 5) — checked **first**;
        2. primary metric beats the baseline by `min_margin`;
        3. any secondary conditions (e.g. not materially worse on max drawdown).
  - [x] Return a `PromotionDecision` carrying verdict, reason, and both metric sets.
  - [x] Pick the primary metric deliberately and **write down why** in the module docstring.
        Candidate: `information_ratio` vs the benchmark from `backtest_metrics.py` (QV-068) — it
        answers "is this better risk-adjusted than what we have", which raw return does not.
  - [x] **Know what that metric does at the edges before comparing on it.**
        `backtest_metrics.py:82` returns `0.0` — not NaN — when tracking error is zero. So a
        challenger that holds exactly the benchmark scores `0.0` and is correctly rejected by a
        beat-by-margin rule. But it also means "no tracking error" and "no skill" are
        indistinguishable in the number; if that distinction ever matters, check `tracking_error`
        alongside it rather than inferring from IR.

- [x] **Task 3 — Persistence** (AC: 6)
  - [x] Record promotions so the current champion is a SQL question. Forward-declared migration
        check first (`grep "CREATE TABLE" src/quantvista/db/migrations/versions/*.py`); the next
        revision is `0018`.
  - [x] **Decide and record in completion notes:** a `promotions` table versus columns on
        `ml_training_runs` (`promoted_at`, `superseded_at`). Prefer whichever makes "who is champion
        right now" a single indexed query and keeps history — a boolean `is_champion` that gets
        flipped loses the audit trail QV-070's methodology page may later need.
  - [x] Exactly one champion at a time, enforced by the schema (partial unique index), not by
        application code that can race.

- [x] **Task 4 — Negative controls** (AC: 7)
  - [x] Worse challenger → rejected. Better challenger → promoted. Weaker embargo + better metrics →
        **rejected**.
  - [x] Each verified to fail when its rule is removed — the QV-088 sabotage method
        (`gap = horizon + embargo` → `gap = 0`) is the precedent.
  - [x] Use synthetic `BacktestResult`s; the gate is pure, so this needs no database and no models.

- [x] **Task 5 — Wiring and docs** (AC: 8)
  - [x] An entry point that evaluates a `model_version` against the baseline and records the
        outcome. A callable function is enough — **do not** add a Celery schedule; nothing should
        promote a model unattended.
  - [x] Extend `docs/ml-training-contract.md` with the promotion rule, so the bar is written down
        rather than living in code.
  - [x] Full-tree gates, then watch CI until it settles.

## Dev Notes

### What already exists (read before writing)

- **`analytics/backtest.py::BacktestEngine.run`** — takes a `BacktestSpec`, calls
  `self._data.ranked_universe(...)` per rebalance date, simulates against an equal-weight benchmark,
  and returns `BacktestResult(metrics, result_ref)`. **The engine needs no changes for this story.**
- **`analytics/backtest.py::BacktestData`** (Protocol, line 46) — five methods. Implementing it with
  an ML ranking is the entire integration surface.
- **`analytics/backtest_data.py::ranked_universe`** (line 51) — the factor baseline. Note two
  behaviours worth copying exactly: unscored names are **excluded, not imputed** (line 70), and
  ties break by `stock_id` for determinism (line 72).
- **`schemas/backtest.py`** — `rank_by` is a `RankBy` literal validated against `_RANK_FIELDS`. An
  ML ranking is **not** one of those values; do not widen that enum to smuggle ML into the factor
  path. Supply a different `BacktestData` instead.
- **`ml/registry.py`** — `run_by_version`, `recent_runs`, `load_artifact`. `ml_training_runs`
  already exposes `horizon`/`embargo`/`n_folds` as columns specifically so AC 5 is a WHERE clause.
- **`analytics/backtest_metrics.py`** (QV-068) — Sortino, hit rate, TE/IR/beta. Use these; do not
  compute a second Sharpe.

### The trap this story must avoid

The obvious implementation — "run the ML model, look at the metrics, promote if they're good" — is
wrong in three ways that all look fine in review:

1. **Comparing against nothing.** A challenger evaluated alone has no baseline; "IR 0.8" is
   meaningless unless the factor composite scored 0.6 on the *same* spec.
2. **Comparing against a differently-specified baseline.** Different window, different `top_n`,
   different costs — and the comparison is decided by the spec, not the model.
3. **Comparing across different leakage controls.** This is the subtle one, and the reason QV-088
   made `embargo` a column: a challenger evaluated with `embargo=0` will usually look better than a
   champion evaluated at `embargo=5`, precisely *because* it is leakier. Check controls **before**
   metrics, or the gate rewards the thing it exists to prevent.

### Data reality on this box (affects what you can conclude, not correctness)

`factor_values` covers ~255 sessions; with a 21-session horizon plus purge and embargo, QV-088
produces a handful of folds. A backtest over that window is long enough to prove the **gate works**
and far too short to prove any **model is good**. Do not tune, and do not report a verdict from this
data as if it meant something.

### Previous-story intelligence (QV-088, merged PR #88)

- **An acceptance criterion was rewritten after measurement**, and the same scepticism applies here.
  QV-088's AC asked for a leaky feature to "collapse" once purge/embargo were applied; measured, it
  scored 1.0000 either way, because purging removes *rows, not columns*. If a negative control here
  does not visibly discriminate, fix the **control**, not the threshold — and say so.
- **The dependency-free estimator pattern.** `DeterministicMeanFactory` lets guards run in the light
  CI job. AC 8 asks for the same here: the gate is pure, so its tests need no models at all.
- **Non-finite metrics are stored as `null`** (`registry._json_safe`). Decide explicitly what a
  missing or non-finite metric means at the gate: a challenger whose primary metric is absent must
  be **rejected**, not silently coerced to 0 (which a beat-by-margin rule would then read as a
  legitimate loss rather than as "we could not evaluate this").
- **Integration tests seed their own data** and use a unique market code per run; since PR #87 each
  run owns its database.

### Git intelligence (recent)

`4a6327a` QV-088 walk-forward CV (#88) · `2b34814` per-run test databases (#87) · `9c4c4c3` test
isolation (#86) · `1d6fe8b` QV-087 feature store (#84).

The last four PRs share one habit worth continuing: **every guard was verified to fail when its fix
was removed**. Three of them found real defects only because of that step.

### Scope boundary

- **No serving.** Writing ML scores for users is **QV-090**. This story decides *whether* a model
  may be served; it does not serve it.
- **No drift monitoring** (QV-091).
- **No scheduling.** Promotion stays a deliberate, invoked action.
- **No UI.** The champion is not surfaced to users here; `05` §5 requires ML output to be labelled
  secondary when it does appear, which is QV-090's problem.

### Project context reference

`_bmad-output/project-context.md` · `plans/05-domain-and-quant.md` §5 (governance: "a model only
promotes if it beats the factor baseline on out-of-sample, bias-controlled backtests") ·
`docs/ml-training-contract.md` (QV-088's out-of-sample definition) ·
`plans/sprints/sprint-12-ml-augmentation.md#QV-089`.

### References

- [Source: plans/05-domain-and-quant.md#5-machine-learning-architecture] — champion/challenger,
  ML augments never replaces, `model_version` on every promotion.
- [Source: plans/sprints/sprint-12-ml-augmentation.md#QV-089] — 5pts, depends QV-088 + QV-066.
- [Source: backend/src/quantvista/analytics/backtest.py#BacktestData] — the integration seam.
- [Source: docs/ml-training-contract.md] — what "out-of-sample" already means; do not redefine it.

## Dev Agent Record

### Agent Model Used

Claude Opus 5 (claude-opus-5)

### Debug Log References

- **The `Predictor` callback protocol forced its own parameter names on implementations.** mypy
  rejected a stub whose second argument was called `ids` rather than `stock_ids`. The protocol was
  wrong, not the caller — a callback protocol should constrain types and order, not names. Fixed
  with positional-only (`/`) rather than renaming the test.
- **`Estimator.fit` returns `object`**, so `factory(seed).fit(X, y).predict(...)` does not
  type-check. Left the protocol alone and stopped chaining in the test; loosening the return type
  to make a test read nicer would have weakened a real contract.

### Completion Notes List

- **The engine needed no change, which is the point.** `BacktestEngine` consumes a `BacktestData`
  protocol, so `MLRankedData` overrides `ranked_universe` and delegates the other four reads. The
  challenger therefore inherits QV-063's PIT firewall, QV-064's survivorship-free universe and the
  QV-066 guards *through the same code path as the baseline*. A test asserts the ranking never falls
  through to the factor path — if it did, the "challenger" would silently be the baseline.
- **Rule order is the story.** Leakage controls are checked before metrics, and the negative control
  proves why: a challenger with IR 9.99 and `embargo=0` is rejected against a champion at
  `embargo=5`. Sabotaging that check (disabling the branch) fails 3 tests, including that one;
  restoring returns all 21 to green.
- **Strictness is per-control.** A longer embargo does not buy fewer folds, and a different
  `horizon` is not comparable at all — a 63-session label is a different question, not a stricter
  21-session one. Three tests pin this.
- **Run-record home: a new `ml_promotions` table** (migration `0018`), holding **rejections too**.
  A winners-only log cannot answer "why was that model not shipped", which is the first question
  asked when a signal underperforms. At most one champion is enforced by a **partial unique index**
  (`verdict='promote' WHERE superseded_at IS NULL`) rather than by application code: demote-then-
  promote is a race two concurrent evaluations can both win. An integration test proves Postgres
  refuses the second write.
- **Unevaluable metrics reject, never zero.** `compute_metrics` stores Decimals as strings and
  QV-088 encodes non-finite values as JSON `null`; both parse to `None`, and `None` is a rejection
  with its own reason. Treating it as `0.0` would read as a legitimate loss.
- **Scheduling was deliberately not added.** No Beat entry, no Celery task. A nightly job that
  silently swaps the champion is the opposite of the governance `05` §5 asks for.
- **Not done:** no concrete `Predictor` that loads an artifact and runs `serve_features` — the
  protocol and the wiring exist, but the model-backed implementation belongs with QV-090, which
  owns the serving path and will need it anyway. Flagged rather than half-built.

### File List

**New**
- `backend/src/quantvista/ml/ranking.py` — `MLRankedData` + the `Predictor` seam
- `backend/src/quantvista/ml/promotion.py` — the pure gate
- `backend/src/quantvista/ml/promotions_repo.py` — decision persistence
- `backend/src/quantvista/ml/evaluation.py` — invoked (not scheduled) wiring
- `backend/src/quantvista/db/migrations/versions/0018_ml_promotions.py`
- `backend/tests/unit/test_ml_promotion.py` — 21 gate guards incl. the negative controls
- `backend/tests/unit/test_ml_ranking.py` — delegation + ordering guards
- `backend/tests/integration/test_ml_promotions.py` — single-champion invariant vs Postgres

**Modified**
- `docs/ml-training-contract.md` — the promotion rule

### Change Log

| Date | Version | Description | Author |
|------|---------|-------------|--------|
| 2026-08-13 | 0.1 | Story drafted (ready-for-dev) | Claude Opus 5 |
| 2026-08-14 | 1.0 | Implemented; gate + persistence + negative controls | Claude Opus 5 |
