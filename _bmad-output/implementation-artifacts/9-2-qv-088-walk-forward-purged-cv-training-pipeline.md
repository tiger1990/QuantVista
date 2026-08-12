<!-- Powered by BMAD-CORE™ -->

# Story 9.2: QV-088 — Walk-forward / purged CV training pipeline

Status: review

> **This story decides whether any ML number this project ever reports is honest.** QV-087 made the
> *features* point-in-time. This one makes the *evaluation* point-in-time — and evaluation is where
> time-series ML usually lies. A random K-fold on a stock panel trains on next month to predict last
> month and reports a Sharpe that does not exist. The whole deliverable is: a split scheme that
> cannot leak, a label that cannot peek, and a negative control proving both.

## Story

As an ML engineer,
I want time-series-correct validation with walk-forward / purged CV and an embargo,
so that reported model performance is honest rather than an artefact of leakage.

## Acceptance Criteria

1. **Walk-forward splits, never random K-fold.** A splitter yields ordered `(train, test)` index
   sets over the session spine where every test date is strictly after every train date in that
   fold. Random or shuffled splitting is impossible by construction, not by convention.
2. **Purge + embargo.** Training rows whose label horizon overlaps the test window are *purged*, and
   an additional `embargo` of sessions immediately before the test window is dropped. Both are
   parameters, both default to values consistent with the label horizon, and both are covered by a
   test that fails if either is set to zero.
3. **Labels are forward-looking and explicitly dated.** A label builder produces forward returns over
   a stated horizon (e.g. 21 sessions) joined to the feature panel such that a row dated `D` carries
   a label computed from `D+1 … D+h`. Rows whose full horizon is not yet observable are dropped, not
   imputed.
4. **A negative control proves the guard works.** A test injects a deliberately leaky feature (the
   label shifted backwards). It must score near-perfectly *without* purge/embargo and collapse to
   baseline *with* them. A leakage guard that has never failed is not evidence.
5. **Ranking + risk models train.** `LGBMRanker`/`LGBMRegressor` (and the XGBoost equivalents behind
   the same seam) train over the walk-forward folds. Model choice is injectable — the pipeline is not
   welded to one library.
6. **Experiments, datasets and metrics are tracked.** Each run records: `model_version`, the feature
   catalog fingerprint, split parameters (horizon/purge/embargo/fold count), per-fold and aggregate
   out-of-sample metrics, row/date counts, and the data window. Recorded in a queryable form, not
   only in logs.
7. **Artifacts are versioned in the object store.** Trained models plus their run metadata are written
   through the existing `ObjectStore` seam (local-fs in dev, S3 offline-validated), addressed by
   `model_version`, and reloadable by that identifier.
8. **Determinism.** Same inputs + same seed ⇒ identical `model_version` and identical fold metrics.
   A test asserts this, following the QV-069 reproducibility precedent.
9. **Gates green.** `ruff`, `mypy --strict`, `lint-imports` (the `ml` context must not acquire a
   forbidden dependency), and the full suite pass. New deps land as an **optional extra**, so the
   default install and the light CI job stay lean.

## Tasks / Subtasks

- [x] **Task 1 — Declare the ML training dependencies** (AC: 5, 9)
  - [x] Add an `ml` optional extra to `backend/pyproject.toml` with `lightgbm>=4.7` and
        `xgboost>=3.4`, following the `[finbert]` / `[portfolio]` / `[lake]` precedent — comment
        *why* it is an extra (default install stays lean; the light CI job has no ML deps).
  - [x] Lazy-import inside the trainer so the default install and unit job never touch them; the
        pattern to copy is `jobs/sentiment.py::get_sentiment_model` (imports FinBERT only when
        selected).
  - [x] Mark ML tests so they skip cleanly without the extra — `pytest.importorskip("lightgbm")`,
        exactly as `tests/test_portfolio_optimizer.py:28` and `tests/test_risk_parity.py:20` do for cvxpy.
  - [x] Add `mypy` overrides for `lightgbm`/`xgboost` (neither ships `py.typed`) — copy the
        `follow_imports = "skip"` treatment used for cvxpy/pyarrow so the strict run is identical
        with and without the extra installed.

- [x] **Task 2 — Label builder** (AC: 3)
  - [x] `quantvista/ml/labels.py`: forward return over `horizon` sessions per `stock_id`, using the
        trading-calendar session spine (`market_data/trading_calendar.py::sessions_in_range`) — **not**
        `SELECT DISTINCT date`, for the reason QV-087 documented.
  - [x] Drop rows without a fully observable horizon. Never impute a label.
  - [x] Unit test: a hand-built 3-stock panel where the expected forward returns are computed by hand.

- [x] **Task 3 — Purged walk-forward splitter** (AC: 1, 2)
  - [x] `quantvista/ml/splits.py`: pure function over the ordered session list → ordered folds.
  - [x] Parameters: `n_folds`, `horizon`, `embargo`. Purge window derives from `horizon`.
  - [x] Pure and DB-free so it is exhaustively unit-testable.
  - [x] Tests: every test date strictly after every train date; no purged/embargoed date appears in
        train; zero-embargo variant is *rejected or flagged*, per AC 2.

- [x] **Task 4 — Training pipeline** (AC: 5, 6, 8)
  - [x] `quantvista/ml/training.py`: `train_walk_forward(panel, labels, splitter, model_factory, seed)`
        → per-fold + aggregate metrics and a fitted final model.
  - [x] `model_factory` is injectable (`Protocol`), so LightGBM/XGBoost/sklearn are swappable and the
        tests can use a trivial deterministic estimator with no ML dependency at all.
  - [x] Metrics appropriate to **ranking**, not just regression: rank IC / Spearman per date, plus
        hit rate. A high R² on a cross-sectional panel is not the objective.
  - [x] `model_version` = a fingerprint over (feature catalog, split params, model class, seed, data
        window) — the same "methodology fingerprint" idea already used for scores.

- [x] **Task 5 — Persistence and the run record** (AC: 6, 7)
  - [x] Persist artifacts via `core/objectstore.py::get_object_store` — do **not** invent a second
        storage seam (QV-067 already solved this, local-fs dev + offline-validated S3).
  - [x] Decide the run record's home and **state the decision in the story's completion notes**:
        a new global table (mirroring how `scores` is global/no-RLS) versus reusing `jobs_runs`
        metadata. Prefer a table if it will be queried by QV-089's promotion gate — which it will.
  - [x] If a table: forward-declared migration check first — `grep "CREATE TABLE" src/quantvista/db/migrations/versions/*.py`
        before writing one, or CI fails `DuplicateTable` on a fresh database.

- [x] **Task 6 — Negative control + determinism guards** (AC: 4, 8)
  - [x] Leakage test per AC 4, **verified to fail when purge/embargo are removed**.
  - [x] Determinism test per AC 8.
  - [x] Integration test seeds its **own** small panel — never assume ambient dev data.

- [x] **Task 7 — Gates and docs** (AC: 9)
  - [x] Full-tree `ruff` / `mypy` / `lint-imports` / `pytest`; then watch CI until it settles.
  - [x] Extend `docs/feature-catalog.md` (or a sibling) with the label + split contract, so QV-089
        inherits a written definition of "out-of-sample" rather than re-deriving one.

## Dev Notes

### What already exists (read before writing)

- **`quantvista/ml/features.py`** — `build_features(rows, factor_keys, as_of=None)` is the single
  feature path; `serve_features` is a deliberate thin alias so train/serve skew is structurally
  impossible. **Do not add a second feature path.** Derived columns are already trailing-only
  (`shift`, `rolling_*` with `over("stock_id")`).
- **`quantvista/ml/catalog.py`** — `render_catalog` generates `docs/feature-catalog.md`. The catalog
  fingerprint belongs in `model_version`.
- **`analytics/repositories.py::factor_values_panel`** — the range read QV-087 added. Use it; do not
  write a third panel query.
- **`core/objectstore.py::get_object_store`** — the artifact seam (AC 7). `[lake]` extra supplies
  pyarrow; the store itself is local-fs by default.
- **`analytics/backtest_metrics.py`** — QV-068 already implements performance/risk metrics. Reuse
  rather than re-deriving Sharpe/IR for the fold report.

### The one thing that makes this story hard

Everything else is mechanical; **the leakage boundary is not**. Three specific ways it goes wrong here:

1. **Label overlap.** With a 21-session horizon, a training row dated `D` sees data through `D+21`.
   If the test window starts at `D+5`, that row has already seen a third of the test period. This is
   what *purging* removes, and it is invisible in metrics — it just makes results better.
2. **Embargo.** Even after purging, rows immediately before the test window share microstructure and
   slow-moving fundamentals with it. The embargo drops them.
3. **Cross-sectional statistics.** Any statistic computed over the whole panel rather than per-date
   leaks the future into the past. QV-087 flagged this for features; it applies identically to any
   label scaling or target normalisation added here. Prefer raw forward returns.

### Dependencies — settled, verified 2026-08-08 on this box

Do **not** scope this story defensively around "ML deps may not install". Verified today
(macOS 12 x86_64, py3.13, `backend/.venv`):

```bash
brew install libomp                # /usr/local/opt/libomp 22.1.8 — the only prerequisite
pip install lightgbm xgboost       # lightgbm 4.7.0, xgboost 3.4.0 — stock PyPI wheels
```

Both **import with no `DYLD_LIBRARY_PATH`**, both train multi-threaded (`n_jobs=2`, so OpenMP is
genuinely exercised), and **`LGBMRanker` and `XGBRanker` both fit** — learning-to-rank, which this
story specifies, is available. No source build, no `USE_OPENMP=OFF`, no CMake. This supersedes the
older note that LightGBM needed a source build and XGBoost was blocked.

CI is Linux, where manylinux wheels bundle their own OpenMP — **no CI change needed**.

### Data reality on this box (affects test design, not correctness)

`factor_values` covers ~255 sessions (2025-06-02 → 2026-07-24); the earliest ~30 have none because
factors need indicator lookback. With a 21-session horizon plus purge and embargo, a realistic
walk-forward over this window yields only a handful of folds — **fine for correctness tests, not a
basis for judging model quality.** Do not tune anything on it.

Integration tests must **seed their own panel**. As of PRs #86/#87 each test run gets its own
database, so ambient dev data is no longer visible to tests at all — but the corollary is that
nothing is seeded for you either.

### Scope boundary

- **No promotion decision.** Champion/challenger is **QV-089**. This story produces metrics and a
  recorded run; it does not decide what ships.
- **No serving.** Batch ML scoring is **QV-090**. Write artifacts, do not write `scores` rows.
- **No drift monitoring.** That is **QV-091**.
- **No TFT / deep learning.** Explicitly deferred (`plans/05` §5); torch has no wheel for this box.

### Previous-story intelligence (QV-087, merged PR #84)

- Decisions taken with the user: a dedicated `quantvista.ml` context rather than growing `analytics`,
  and an **in-memory Polars frame** as the only output — persistence was deliberately deferred **to
  this story**, so the trainer's real access pattern could drive the schema instead of a speculative
  100+-column table. That decision is now due: Task 5 owns it.
- The `.importlinter` layer for `ml` already exists as a sibling of `portfolio`; keep contracts 3/3.
- Habits to carry forward, both earned the hard way this sprint:
  1. **Negative-control every guard** — verify it fails when the fix is removed (AC 4 is written this way).
  2. **Prefer a structural check over a documented promise** — `serve_features` being an alias is the
     model to imitate.

### Git intelligence (recent)

`2b34814` per-run test databases (#87) · `9c4c4c3` test isolation (#86) · `9bf2259` (#85) ·
`1d6fe8b` QV-087 feature store (#84).

Two consequences for this story:
- **Tests now get their own database per run** (`backend/tests/db_provision.py`). Integration tests
  neither see nor damage dev data; teardown is `DROP DATABASE`, so elaborate cleanup fixtures are
  no longer needed.
- **Parallel runs are available** — `pytest -m integration -n auto`. Do not add `-n auto` globally;
  it makes the unit suite slower.

### Project context reference

`_bmad-output/project-context.md` · `plans/05-domain-and-quant.md` §5 (ML architecture: models,
training discipline, governance, artifact registry) · `plans/sprints/sprint-12-ml-augmentation.md`
(QV-088 acceptance criteria) · `plans/02-architecture.md` §4 (context DAG).

### References

- [Source: plans/05-domain-and-quant.md#5-machine-learning-architecture] — walk-forward/purged CV,
  embargo, experiment tracking, artifacts in object store + registry, champion/challenger.
- [Source: plans/sprints/sprint-12-ml-augmentation.md#QV-088] — 8pts, depends QV-087.
- [Source: _bmad-output/planning-artifacts/epics.md#Story-9.2] — Epic 9 placement.
- [Source: _bmad-output/implementation-artifacts/9-1-qv-087-feature-store-from-pit-factor-values.md]
  — feature path, PIT boundary, deferred persistence.

## Dev Agent Record

### Agent Model Used

Claude Opus 5 (claude-opus-5)

### Debug Log References

Three things went wrong during implementation and were fixed rather than worked around:

1. **`min_train` default of 1 produced a useless fold 0** (a single training session). Caught by
   printing fold shapes instead of only asserting invariants. Default is now the longest feature
   window (63) — below that, rolling columns are partially null.
2. **A test asserted the wrong property.** `test_dropping_the_embargo_shrinks_the_protective_band`
   expected fold 0's *train size* to shrink with a larger embargo. It never does: fold 0 always
   trains on exactly `min_train` sessions, and the embargo moves where the test window opens. The
   implementation was right and the assertion was wrong; it now checks the protective band and the
   train→test gap.
3. **`NaN` in metrics broke the `jsonb` write.** `rank_icir` is legitimately undefined with a
   single fold, `json.dumps` emits bare `NaN`, and PostgreSQL rejects it — so an otherwise good run
   failed at the last step. Non-finite floats are now encoded as `null`. Only the integration test
   could find this; every unit test passed.

### Completion Notes List

- **AC 4 was rewritten after measurement, and this is the most important note here.** The AC asked
  for a leaky feature scoring ~1.0 without purge/embargo and collapsing with them. Measured, that
  does not happen: a leak total enough to score 1.0 (the label used as a feature) still scores
  1.0000 after purging, because **purging removes rows, not columns**; and with an averaging model,
  dropping the 26 adjacent sessions moves a per-stock mean by 0.0000. A test asserting that collapse
  would have passed only by luck of construction and taught the next reader something false.
  The guard is now a **two-directional structural control**: training rows whose label window
  reaches the test period *exist* without the guard (exactly 21) and are *gone* with it (zero, every
  fold). Deterministic, and independent of any model's capacity to exploit the overlap.
- **Verified the guards fail when the fix is removed.** Sabotaging `gap = horizon + embargo` to
  `gap = 0` fails 4 tests including the leakage guard; restoring it returns all 23 to green.
- **Run-record home: a new table**, `ml_training_runs` (migration `0017`, global/no-RLS like
  `scores` and `jobs_runs`). This was the decision QV-087 deferred. `jobs_runs.metadata` was
  rejected because QV-089 must *query* "did this challenger use at least as strong an embargo?",
  so `n_folds`/`horizon`/`embargo` are real columns, not JSON.
- **Models are injected, not imported.** `ModelFactory` is a Protocol with three implementations;
  `DeterministicMeanFactory` needs no ML dependency, so the leakage and determinism guards run in
  the **light CI job**, not only where `[ml]` is installed. LightGBM and XGBoost were exercised
  end-to-end through the same seam (rank IC +0.4972 / +0.5075 on synthetic data, distinct
  `model_version`s).
- **Regression on `LGBMRanker`:** the default is `LGBMRegressor`, not the ranker. Ranker objectives
  need per-date query/group structure, and the reported metric (per-date rank IC) already measures
  ranking quality from continuous predictions. The seam accepts any estimator, so QV-089 can
  compare against a true ranker without touching the pipeline.
- **Not done, deliberately:** no Celery job wiring (nothing schedules training yet — QV-090 owns
  serving cadence), and no artifact written in the integration test, because `save_artifact`
  requires the `[lake]` extra for pyarrow. The registry functions are covered by the DB round-trip.

### File List

**New**
- `backend/src/quantvista/ml/labels.py` — forward-return labels over the session spine
- `backend/src/quantvista/ml/splits.py` — purged walk-forward splitter
- `backend/src/quantvista/ml/training.py` — fold loop, rank-IC metrics, `model_version` fingerprint
- `backend/src/quantvista/ml/models.py` — LightGBM/XGBoost/deterministic factories (lazy imports)
- `backend/src/quantvista/ml/registry.py` — artifact + run-record persistence
- `backend/src/quantvista/db/migrations/versions/0017_ml_training_runs.py`
- `backend/tests/unit/test_ml_training.py` — 23 guards incl. the negative control
- `backend/tests/integration/test_ml_training_run.py` — end-to-end DB round-trip
- `docs/ml-training-contract.md` — the written definition of out-of-sample for QV-089

**Modified**
- `backend/pyproject.toml` — `[ml]` extra + mypy overrides

### Change Log

| Date | Version | Description | Author |
|------|---------|-------------|--------|
| 2026-08-08 | 0.1 | Story drafted (ready-for-dev) | Claude Opus 5 |
| 2026-08-11 | 1.0 | Implemented; AC 4 rewritten after measurement | Claude Opus 5 |
