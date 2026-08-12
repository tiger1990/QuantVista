"""Walk-forward training over the PIT feature panel (QV-088).

Ties the three honest pieces together: features from `features.py` (trailing-only), labels from
`labels.py` (forward, explicitly dated), and folds from `splits.py` (ordered, purged, embargoed).
Its job is to run a model across those folds without quietly undoing any of their guarantees.

**The model is injected, not imported.** `ModelFactory` is a `Protocol`, so LightGBM, XGBoost and a
two-line deterministic stub are interchangeable. That is not abstraction for its own sake: it means
the leakage and determinism tests run with **no ML dependency at all**, so the guards that matter
most execute in the light CI job rather than only where the `[ml]` extra is installed.

**Metrics are cross-sectional, not pointwise.** The question this system asks is "which stocks rank
best today", so the headline metric is the **rank IC** — the Spearman correlation between predicted
and realised ranks *within each test date* — averaged across dates. A high R² pooled across dates
mostly measures the market's common movement and says nothing about stock selection.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol, runtime_checkable

import numpy as np
import polars as pl

from quantvista.ml.splits import Fold

#: Rows whose label is missing are unusable; features may legitimately be null (LightGBM and
#: XGBoost both handle NaN natively, and imputing would invent data — see `05` §5).
_LABEL_REQUIRED = True


@runtime_checkable
class Estimator(Protocol):
    """The minimal surface a model must expose. Satisfied by sklearn/LightGBM/XGBoost regressors."""

    def fit(self, X: np.ndarray, y: np.ndarray) -> object: ...

    def predict(self, X: np.ndarray) -> np.ndarray: ...


class ModelFactory(Protocol):
    """Builds a fresh, seeded estimator per fold.

    Per fold, not once: reusing a fitted estimator across folds would carry the last fold's state
    into the next one, which is a subtle form of look-ahead.
    """

    def __call__(self, seed: int) -> Estimator: ...

    @property
    def name(self) -> str: ...


@dataclass(frozen=True, slots=True)
class FoldMetrics:
    """Out-of-sample result for one fold."""

    index: int
    n_train_rows: int
    n_test_rows: int
    n_test_dates: int
    rank_ic_mean: float
    rank_ic_std: float
    hit_rate: float  # share of test dates with positive rank IC

    def as_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "n_train_rows": self.n_train_rows,
            "n_test_rows": self.n_test_rows,
            "n_test_dates": self.n_test_dates,
            "rank_ic_mean": self.rank_ic_mean,
            "rank_ic_std": self.rank_ic_std,
            "hit_rate": self.hit_rate,
        }


@dataclass(frozen=True, slots=True)
class TrainingRun:
    """Everything QV-089's promotion gate needs to judge a model, and nothing it has to infer."""

    model_version: str
    model_name: str
    seed: int
    label_column: str
    feature_names: tuple[str, ...]
    split_params: dict[str, int]
    data_window: tuple[date, date]
    folds: tuple[FoldMetrics, ...]
    metrics: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        return {
            "model_version": self.model_version,
            "model_name": self.model_name,
            "seed": self.seed,
            "label_column": self.label_column,
            "n_features": len(self.feature_names),
            "split_params": self.split_params,
            "data_window": [d.isoformat() for d in self.data_window],
            "folds": [f.as_dict() for f in self.folds],
            "metrics": self.metrics,
        }


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    """Spearman rank correlation. Returns NaN when either side has no variation to rank."""
    if a.size < 2:
        return float("nan")
    ar = np.argsort(np.argsort(a)).astype(float)
    br = np.argsort(np.argsort(b)).astype(float)
    if ar.std() == 0 or br.std() == 0:
        return float("nan")
    return float(np.corrcoef(ar, br)[0, 1])


def rank_ic_by_date(frame: pl.DataFrame, label: str) -> list[float]:
    """Per-date Spearman between ``prediction`` and ``label`` — the cross-sectional IC series.

    Dates with a single stock are skipped: a one-name cross-section has no ranking to be right or
    wrong about, and averaging in its NaN would silently shrink the sample.
    """
    ics: list[float] = []
    for (_d,), block in frame.group_by(["date"], maintain_order=True):
        if block.height < 2:
            continue
        ic = _spearman(block["prediction"].to_numpy(), block[label].to_numpy())
        if not np.isnan(ic):
            ics.append(ic)
    return ics


def fingerprint(
    *,
    feature_names: Sequence[str],
    split_params: dict[str, int],
    model_name: str,
    seed: int,
    window: tuple[date, date],
    label: str,
) -> str:
    """Deterministic identity for a run — the ML sibling of the scoring `model_version`.

    Everything that changes the numbers is in here, so two runs sharing a version really are the
    same experiment. Sorted keys and an explicit separator keep it stable across dict orderings.
    """
    payload = json.dumps(
        {
            "features": sorted(feature_names),
            "split": {k: split_params[k] for k in sorted(split_params)},
            "model": model_name,
            "seed": seed,
            "window": [window[0].isoformat(), window[1].isoformat()],
            "label": label,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _matrix(frame: pl.DataFrame, feature_names: Sequence[str]) -> np.ndarray:
    return frame.select(feature_names).to_numpy().astype(float)


def train_walk_forward(
    features: pl.DataFrame,
    labels: pl.DataFrame,
    folds: Sequence[Fold],
    model_factory: ModelFactory,
    *,
    label: str,
    seed: int = 7,
    feature_names: Sequence[str] | None = None,
) -> tuple[TrainingRun, list[Estimator]]:
    """Fit ``model_factory`` across ``folds`` and report honest out-of-sample metrics.

    ``features`` and ``labels`` are joined on ``(stock_id, date)``. The join is INNER on purpose:
    a feature row with no observable label must not enter training with an invented target.

    Returns the run record and the per-fold fitted estimators (the caller persists whichever it
    wants; this function writes nothing).
    """
    if not folds:
        raise ValueError("no folds — refusing to report metrics for zero out-of-sample data")

    joined = features.join(labels, on=["stock_id", "date"], how="inner")
    if _LABEL_REQUIRED:
        joined = joined.drop_nulls(label)
    if joined.is_empty():
        raise ValueError(
            "no rows after joining features to labels — check the horizon against the data window"
        )

    names = tuple(
        feature_names
        if feature_names is not None
        else [c for c in features.columns if c not in ("stock_id", "date")]
    )
    if not names:
        raise ValueError("no feature columns")

    fold_metrics: list[FoldMetrics] = []
    models: list[Estimator] = []
    for fold in folds:
        train = joined.filter(pl.col("date").is_in(list(fold.train)))
        test = joined.filter(pl.col("date").is_in(list(fold.test)))
        if train.is_empty() or test.is_empty():
            continue

        model = model_factory(seed)
        model.fit(_matrix(train, names), train[label].to_numpy().astype(float))
        preds = np.asarray(model.predict(_matrix(test, names)), dtype=float)

        scored = test.select(["stock_id", "date", label]).with_columns(
            pl.Series("prediction", preds)
        )
        ics = rank_ic_by_date(scored, label)
        fold_metrics.append(
            FoldMetrics(
                index=fold.index,
                n_train_rows=train.height,
                n_test_rows=test.height,
                n_test_dates=scored["date"].n_unique(),
                rank_ic_mean=float(np.mean(ics)) if ics else float("nan"),
                rank_ic_std=float(np.std(ics)) if ics else float("nan"),
                hit_rate=float(np.mean([ic > 0 for ic in ics])) if ics else float("nan"),
            )
        )
        models.append(model)

    if not fold_metrics:
        raise ValueError("every fold was empty after the join — nothing was evaluated")

    split_params = {
        "n_folds": len(folds),
        "horizon": len(folds[0].purged),
        "embargo": len(folds[0].embargoed),
        "n_train_sessions_first_fold": len(folds[0].train),
    }
    window = (joined["date"].min(), joined["date"].max())
    ic_means = [f.rank_ic_mean for f in fold_metrics if not np.isnan(f.rank_ic_mean)]
    aggregate = {
        "rank_ic_mean": float(np.mean(ic_means)) if ic_means else float("nan"),
        # Information ratio of the IC series across folds: mean / std. The honest headline —
        # a good average IC with huge fold-to-fold variance is not a usable signal.
        "rank_icir": (
            float(np.mean(ic_means) / np.std(ic_means))
            if len(ic_means) > 1 and np.std(ic_means) > 0
            else float("nan")
        ),
        "hit_rate": float(np.mean([f.hit_rate for f in fold_metrics])),
    }

    run = TrainingRun(
        model_version=fingerprint(
            feature_names=names,
            split_params=split_params,
            model_name=model_factory.name,
            seed=seed,
            window=window,  # type: ignore[arg-type]
            label=label,
        ),
        model_name=model_factory.name,
        seed=seed,
        label_column=label,
        feature_names=names,
        split_params=split_params,
        data_window=window,  # type: ignore[arg-type]
        folds=tuple(fold_metrics),
        metrics=aggregate,
    )
    return run, models


__all__ = [
    "Estimator",
    "FoldMetrics",
    "ModelFactory",
    "TrainingRun",
    "fingerprint",
    "rank_ic_by_date",
    "train_walk_forward",
]
