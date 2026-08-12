"""Model factories for the training pipeline (QV-088).

The composition root for ML estimators, mirroring `jobs/sentiment.py::get_sentiment_model`: the
heavy library is imported **only when that model is actually selected**, so the default install and
the light CI unit job never load LightGBM or XGBoost. They live in the optional ``[ml]`` extra.

`05` §5 names both libraries for cross-sectional ranking and LightGBM for risk estimation, so
neither is hardcoded — the pipeline takes a `ModelFactory` and this module supplies the concrete
ones. `DeterministicMeanFactory` is the third implementation on purpose: it lets the leakage and
determinism guards run with **no ML dependency at all**, which is where those guards belong.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from quantvista.ml.training import Estimator

#: Conservative defaults. Deliberately small: on ~250 sessions of dev data (see the QV-088 story)
#: a large model memorises the panel, and the resulting metric says nothing.
_LGBM_DEFAULTS: dict[str, Any] = {
    "n_estimators": 200,
    "num_leaves": 15,
    "learning_rate": 0.05,
    "min_child_samples": 20,
    "verbose": -1,
}
_XGB_DEFAULTS: dict[str, Any] = {
    "n_estimators": 200,
    "max_depth": 4,
    "learning_rate": 0.05,
    "tree_method": "hist",
    "verbosity": 0,
}


@dataclass(frozen=True, slots=True)
class LightGBMFactory:
    """LightGBM regressor over cross-sectional forward returns.

    Regression rather than `LGBMRanker` by default: ranker objectives need query/group structure per
    date, and the metric this pipeline reports (per-date rank IC) already evaluates ranking quality
    from continuous predictions. `LGBMRanker` remains available for QV-089 to compare against —
    the seam takes any estimator.
    """

    params: dict[str, Any] = field(default_factory=lambda: dict(_LGBM_DEFAULTS))

    @property
    def name(self) -> str:
        return "lightgbm:regressor"

    def __call__(self, seed: int) -> Estimator:
        from lightgbm import LGBMRegressor  # noqa: PLC0415 -- optional [ml] extra, lazy on purpose

        return LGBMRegressor(random_state=seed, n_jobs=1, **self.params)  # type: ignore[no-any-return]


@dataclass(frozen=True, slots=True)
class XGBoostFactory:
    """XGBoost regressor — the alternative ranking model `05` §5 names alongside LightGBM."""

    params: dict[str, Any] = field(default_factory=lambda: dict(_XGB_DEFAULTS))

    @property
    def name(self) -> str:
        return "xgboost:regressor"

    def __call__(self, seed: int) -> Estimator:
        from xgboost import XGBRegressor  # noqa: PLC0415 -- optional [ml] extra, lazy on purpose

        return XGBRegressor(random_state=seed, n_jobs=1, **self.params)  # type: ignore[no-any-return]


class _DeterministicMean:
    """Predicts a fixed linear combination of the finite features. No learning, no randomness."""

    def __init__(self) -> None:
        self._weights: np.ndarray | None = None

    def fit(self, X: np.ndarray, y: np.ndarray) -> _DeterministicMean:
        # Least squares on the mean-imputed matrix: enough structure to detect leakage (a leaky
        # column dominates the fit), while staying exactly reproducible.
        filled = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)
        self._weights, *_ = np.linalg.lstsq(filled, y, rcond=None)
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        if self._weights is None:
            raise RuntimeError("predict() before fit()")
        filled = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)
        return np.asarray(filled @ self._weights, dtype=float)


@dataclass(frozen=True, slots=True)
class DeterministicMeanFactory:
    """Dependency-free estimator so the leakage/determinism guards run everywhere, including CI."""

    @property
    def name(self) -> str:
        return "deterministic:lstsq"

    def __call__(self, seed: int) -> Estimator:
        return _DeterministicMean()


def get_model_factory(name: str) -> Any:
    """Resolve a factory by name — the string that ends up in ``model_version``."""
    match name.strip().casefold():
        case "lightgbm":
            return LightGBMFactory()
        case "xgboost":
            return XGBoostFactory()
        case "deterministic":
            return DeterministicMeanFactory()
        case _:
            raise ValueError(f"unknown model {name!r} (want lightgbm|xgboost|deterministic)")


__all__ = [
    "DeterministicMeanFactory",
    "LightGBMFactory",
    "XGBoostFactory",
    "get_model_factory",
]
