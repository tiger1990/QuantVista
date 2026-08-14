"""Model-factory guards (QV-088 AC 5).

Also missing when QV-088 merged: "ranking + risk models train" was verified by running an ad-hoc
script in a terminal, which proves nothing about the next commit. These tests pin the seam.

Split deliberately by dependency:

* the **contract** tests run everywhere — resolution by name, rejection of unknown names, and the
  fact that a factory returns a *fresh* estimator per call (reusing one across folds would carry
  the previous fold's state forward, a quiet form of look-ahead);
* the **real-library** tests skip without the optional ``[ml]`` extra, so CI's light job stays lean
  while a developer with the extra still gets them.
"""

from __future__ import annotations

import numpy as np
import pytest

from quantvista.ml.models import (
    DeterministicMeanFactory,
    LightGBMFactory,
    XGBoostFactory,
    get_model_factory,
)
from quantvista.ml.training import Estimator


def _xy(n: int = 200, k: int = 6, *, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    X = rng.normal(size=(n, k))
    y = X[:, 0] * 2.0 + X[:, 1] - rng.normal(scale=0.1, size=n)
    return X, y


class TestFactoryContract:
    """Runs without any ML dependency."""

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("lightgbm", "lightgbm:regressor"),
            ("xgboost", "xgboost:regressor"),
            ("deterministic", "deterministic:lstsq"),
            ("  LightGBM  ", "lightgbm:regressor"),  # resolution is case/space tolerant
        ],
    )
    def test_resolves_by_name(self, name: str, expected: str) -> None:
        assert get_model_factory(name).name == expected

    def test_unknown_name_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown model"):
            get_model_factory("randomforest")

    def test_the_name_is_stable_because_model_version_depends_on_it(self) -> None:
        """``fingerprint`` hashes ``model_name``; changing it silently re-identifies every run."""
        assert LightGBMFactory().name == "lightgbm:regressor"
        assert XGBoostFactory().name == "xgboost:regressor"
        assert DeterministicMeanFactory().name == "deterministic:lstsq"

    def test_each_call_returns_a_fresh_estimator(self) -> None:
        """Per fold, not once — a reused fitted estimator leaks the previous fold's state."""
        factory = DeterministicMeanFactory()
        a, b = factory(seed=1), factory(seed=1)
        assert a is not b

    def test_deterministic_estimator_satisfies_the_protocol(self) -> None:
        assert isinstance(DeterministicMeanFactory()(seed=1), Estimator)

    def test_predict_before_fit_raises(self) -> None:
        with pytest.raises(RuntimeError, match="before fit"):
            DeterministicMeanFactory()(seed=1).predict(np.zeros((2, 3)))

    def test_nulls_do_not_propagate_into_predictions(self) -> None:
        """Feature nulls are legitimate (a stock with no sentiment coverage); NaN output is not."""
        X, y = _xy()
        model = DeterministicMeanFactory()(seed=1)
        model.fit(X, y)  # not chained: Estimator.fit returns `object` by protocol
        holey = X.copy()
        holey[0, 0] = np.nan
        assert np.isfinite(model.predict(holey)).all()


class TestRealLibraries:
    """Skipped without the optional ``[ml]`` extra."""

    def test_lightgbm_trains_and_predicts(self) -> None:
        pytest.importorskip("lightgbm", reason="needs the optional [ml] extra")
        X, y = _xy()
        model = LightGBMFactory()(seed=7)
        model.fit(X, y)
        preds = np.asarray(model.predict(X), dtype=float)
        assert preds.shape == (len(y),)
        assert np.isfinite(preds).all()
        # It must actually learn the dominant feature, not emit a constant.
        assert np.corrcoef(preds, y)[0, 1] > 0.5

    def test_xgboost_trains_and_predicts(self) -> None:
        pytest.importorskip("xgboost", reason="needs the optional [ml] extra")
        X, y = _xy()
        model = XGBoostFactory()(seed=7)
        model.fit(X, y)
        preds = np.asarray(model.predict(X), dtype=float)
        assert preds.shape == (len(y),)
        assert np.corrcoef(preds, y)[0, 1] > 0.5

    def test_lightgbm_is_seed_deterministic(self) -> None:
        """model_version promises reproducibility; a nondeterministic fit would break that."""
        pytest.importorskip("lightgbm", reason="needs the optional [ml] extra")
        X, y = _xy()
        first = LightGBMFactory()(seed=7)
        first.fit(X, y)
        second = LightGBMFactory()(seed=7)
        second.fit(X, y)
        np.testing.assert_allclose(
            np.asarray(first.predict(X), dtype=float),
            np.asarray(second.predict(X), dtype=float),
        )
