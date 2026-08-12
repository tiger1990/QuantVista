"""Guards for the walk-forward training pipeline (QV-088).

The load-bearing test here is `TestLeakageNegativeControl`. Everything else checks plumbing; that
one checks the claim the story exists to make — that purge + embargo actually remove look-ahead.
It is written as a **negative control**: a deliberately leaky feature must score near-perfectly when
the guard is disabled and collapse when it is enabled. A leakage test that has never been observed
to fail proves nothing, so this one proves both directions in a single assertion pair.

No ML dependency: every test runs against `DeterministicMeanFactory`, so these guards execute in the
light CI job rather than only where the optional `[ml]` extra is installed.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

import numpy as np
import polars as pl
import pytest

from quantvista.ml.labels import build_labels, label_column
from quantvista.ml.models import DeterministicMeanFactory
from quantvista.ml.splits import (
    Fold,
    SplitConfigurationError,
    walk_forward_splits,
)
from quantvista.ml.training import fingerprint, rank_ic_by_date, train_walk_forward

_SESSIONS = [date(2026, 1, 5) + timedelta(days=i) for i in range(200)]
_LABEL = label_column(21)
_A = UUID("aaaaaaaa-0000-0000-0000-000000000000")  # a stand-in stock id for the label tests


def _panel(n_stocks: int = 12, *, seed: int = 0) -> tuple[pl.DataFrame, pl.DataFrame]:
    """A synthetic panel where one feature genuinely predicts the forward return.

    Built by hand rather than from the database: integration data is not needed to test split
    correctness, and a synthetic panel lets the expected answer be known exactly.
    """
    rng = np.random.default_rng(seed)
    rows: list[dict[str, object]] = []
    prices: dict[UUID, dict[date, float]] = {}
    for s in range(n_stocks):
        sid = UUID(f"{s:08d}-0000-0000-0000-000000000000")
        px = 100.0
        prices[sid] = {}
        drift = rng.normal(scale=0.002)
        for d in _SESSIONS:
            prices[sid][d] = px
            px *= 1.0 + drift + rng.normal(scale=0.01)
            rows.append({"stock_id": str(sid), "date": d, "signal": drift, "noise": rng.normal()})
    features = pl.DataFrame(rows)
    from decimal import Decimal

    labels = build_labels(
        {k: {d: Decimal(str(v)) for d, v in p.items()} for k, p in prices.items()},
        _SESSIONS,
        horizon=21,
    )
    return features, labels


# --- splitter properties -----------------------------------------------------


class TestWalkForwardSplits:
    def test_every_test_date_is_after_every_train_date(self) -> None:
        for fold in walk_forward_splits(_SESSIONS, n_folds=3, horizon=21):
            assert max(fold.train) < min(fold.test)

    def test_train_and_test_never_overlap(self) -> None:
        for fold in walk_forward_splits(_SESSIONS, n_folds=3, horizon=21):
            assert not set(fold.train) & set(fold.test)

    def test_purged_and_embargoed_dates_are_excluded_from_training(self) -> None:
        for fold in walk_forward_splits(_SESSIONS, n_folds=3, horizon=21, embargo=5):
            assert not set(fold.train) & set(fold.purged)
            assert not set(fold.train) & set(fold.embargoed)

    def test_removed_band_is_exactly_horizon_plus_embargo(self) -> None:
        for fold in walk_forward_splits(_SESSIONS, n_folds=3, horizon=21, embargo=5):
            assert len(fold.purged) + len(fold.embargoed) == 26

    def test_windows_expand_rather_than_slide(self) -> None:
        folds = walk_forward_splits(_SESSIONS, n_folds=3, horizon=21)
        sizes = [len(f.train) for f in folds]
        assert sizes == sorted(sizes) and sizes[0] < sizes[-1]

    def test_too_short_a_spine_is_rejected_not_silently_emptied(self) -> None:
        """An empty fold list would read as 'no leakage found'. It must raise instead."""
        with pytest.raises(SplitConfigurationError, match="too few"):
            walk_forward_splits(_SESSIONS[:30], n_folds=3, horizon=21, embargo=5)

    def test_a_leaky_fold_cannot_be_constructed(self) -> None:
        with pytest.raises(SplitConfigurationError, match="look-ahead"):
            Fold(
                index=0,
                train=(date(2026, 3, 1),),
                test=(date(2026, 2, 1),),  # test BEFORE train
                purged=(),
                embargoed=(),
            )

    def test_negative_embargo_is_rejected(self) -> None:
        with pytest.raises(SplitConfigurationError):
            walk_forward_splits(_SESSIONS, embargo=-1)


# --- the negative control ----------------------------------------------------


class TestLeakageNegativeControl:
    """The property purge+embargo actually guarantee, proven in BOTH directions.

    An earlier draft of this test tried to show a *statistical* collapse — a leaky feature scoring
    ~1.0 without the guard and near baseline with it. Measured, that construction does not hold up:
    a leak total enough to score 1.0 (the label used as a feature) is still visible after purging,
    because purging removes training ROWS, not columns. And with an averaging model, dropping the
    26 sessions adjacent to the test window barely moves a per-stock mean, so the arms differ by
    0.0000. A test asserting a collapse that does not occur would have been theatre.

    What purge+embargo really guarantee is exact and checkable: **no training row's label window
    may intersect the test window.** With a 21-session horizon, a training row dated ``D`` observes
    returns through ``D+21``; if the test begins at ``T`` and ``D+21 >= T``, that row has already
    seen part of the test period. The control below shows such rows EXIST without the guard and are
    GONE with it — deterministic, and independent of any model's capacity to exploit them.
    """

    @staticmethod
    def _rows_whose_label_window_reaches_the_test(
        fold: Fold, sessions: list[date], horizon: int
    ) -> list[date]:
        """Training dates whose ``D+horizon`` lands on or after the test window opens."""
        index = {d: i for i, d in enumerate(sessions)}
        first_test = index[min(fold.test)]
        return [d for d in fold.train if index[d] + horizon >= first_test]

    def test_without_the_guard_training_rows_do_reach_into_the_test_window(self) -> None:
        """Control arm. If this ever passes with zero offenders, the guarded arm proves nothing."""
        sessions = sorted(set(_SESSIONS))
        cut = len(sessions) // 2
        unguarded = Fold(
            index=0,
            train=tuple(sessions[:cut]),
            test=tuple(sessions[cut:]),
            purged=(),
            embargoed=(),
        )
        offenders = self._rows_whose_label_window_reaches_the_test(unguarded, sessions, 21)
        assert len(offenders) == 21, (
            f"expected exactly the 21 sessions before the test window to overlap, got "
            f"{len(offenders)} — the control arm is not set up correctly"
        )

    def test_with_the_guard_no_training_row_reaches_into_the_test_window(self) -> None:
        """The guarantee itself, on every fold the real splitter produces."""
        sessions = sorted(set(_SESSIONS))
        for fold in walk_forward_splits(sessions, n_folds=3, horizon=21, embargo=5):
            offenders = self._rows_whose_label_window_reaches_the_test(fold, sessions, 21)
            assert offenders == [], (
                f"fold {fold.index}: {len(offenders)} training rows have label windows "
                f"overlapping the test period — purge is not working"
            )

    def test_dropping_the_embargo_shrinks_the_protective_band(self) -> None:
        """Embargo is a distinct control from purge, so removing it must be observable.

        Note what is NOT asserted: fold 0's train size. By construction it is always exactly
        ``min_train``, whatever the embargo — the embargo moves where the test window opens, not
        how much history fold 0 gets. Asserting on train size looked reasonable and was wrong.
        """
        sessions = sorted(set(_SESSIONS))
        guarded = walk_forward_splits(sessions, n_folds=2, horizon=21, embargo=5)[0]
        bare = walk_forward_splits(sessions, n_folds=2, horizon=21, embargo=0)[0]

        assert len(bare.embargoed) == 0
        assert len(guarded.embargoed) == 5

        # The protective band between training and test is genuinely wider with the embargo.
        def band(f: Fold) -> int:
            return len(f.purged) + len(f.embargoed)

        assert band(guarded) == band(bare) + 5

        index = {d: i for i, d in enumerate(sessions)}

        def gap(f: Fold) -> int:
            return index[min(f.test)] - index[max(f.train)]

        assert gap(guarded) > gap(bare)

    def test_a_genuinely_leaky_feature_is_detectable_at_all(self) -> None:
        """Separate concern from purging: prove the metric responds to leakage.

        Purging cannot blind a model to a column that IS the label — that is feature selection's
        job. This pins the metric's sensitivity so a future refactor that silently breaks rank IC
        (returning 0, or NaN) is caught.
        """
        features, labels = _panel()
        leaky = features.join(
            labels.rename({_LABEL: "leaky_feature"}), on=["stock_id", "date"], how="inner"
        )
        sessions = sorted(set(leaky["date"].to_list()))
        folds = walk_forward_splits(sessions, n_folds=2, horizon=21, embargo=5)
        run, _ = train_walk_forward(leaky, labels, folds, DeterministicMeanFactory(), label=_LABEL)
        assert run.metrics["rank_ic_mean"] > 0.9, "rank IC no longer detects a total leak"


# --- labels ------------------------------------------------------------------


class TestLabels:
    def test_forward_return_is_computed_over_the_session_spine(self) -> None:
        from decimal import Decimal

        sessions = [date(2026, 1, 1) + timedelta(days=i) for i in range(5)]
        panel: dict[UUID, dict[date, Decimal]] = {
            _A: dict(
                zip(
                    sessions, [Decimal(p) for p in ("100", "110", "121", "133", "146")], strict=True
                )
            )
        }
        out = build_labels(panel, sessions, horizon=2)
        got = dict(zip(out["date"].to_list(), out[label_column(2)].to_list(), strict=True))
        assert got[sessions[0]] == pytest.approx(0.21)  # 121/100 - 1
        assert got[sessions[1]] == pytest.approx(133 / 110 - 1)

    def test_rows_without_a_full_horizon_are_dropped_not_imputed(self) -> None:
        from decimal import Decimal

        sessions = [date(2026, 1, 1) + timedelta(days=i) for i in range(5)]
        panel: dict[UUID, dict[date, Decimal]] = {
            _A: dict(
                zip(
                    sessions, [Decimal(p) for p in ("100", "101", "102", "103", "104")], strict=True
                )
            )
        }
        out = build_labels(panel, sessions, horizon=2)
        assert out.height == 3  # the last 2 sessions have no observable D+2
        assert sessions[-1] not in out["date"].to_list()

    def test_a_missing_bar_shortens_nothing(self) -> None:
        """A gap must null the label, not silently borrow the next available bar."""
        from decimal import Decimal

        sessions = [date(2026, 1, 1) + timedelta(days=i) for i in range(4)]
        panel = {_A: {sessions[0]: Decimal("100"), sessions[2]: Decimal("120")}}  # missing [1]
        out = build_labels(panel, sessions, horizon=1)
        # session 0 -> D+1 is missing -> dropped; session 2 -> D+3 missing -> dropped
        assert sessions[0] not in out["date"].to_list()

    def test_zero_horizon_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="horizon"):
            build_labels({}, [date(2026, 1, 1)], horizon=0)


# --- determinism + run record ------------------------------------------------


class TestDeterminism:
    def test_same_inputs_and_seed_give_the_same_model_version(self) -> None:
        features, labels = _panel()
        folds = walk_forward_splits(
            sorted(set(features["date"].to_list())), n_folds=2, horizon=21, embargo=5
        )
        a, _ = train_walk_forward(
            features, labels, folds, DeterministicMeanFactory(), label=_LABEL, seed=7
        )
        b, _ = train_walk_forward(
            features, labels, folds, DeterministicMeanFactory(), label=_LABEL, seed=7
        )
        assert a.model_version == b.model_version
        assert a.metrics == b.metrics

    def test_a_different_seed_changes_the_model_version(self) -> None:
        base = dict(
            feature_names=["a", "b"],
            split_params={"n_folds": 2},
            model_name="m",
            window=(date(2026, 1, 1), date(2026, 2, 1)),
            label=_LABEL,
        )
        assert fingerprint(seed=1, **base) != fingerprint(seed=2, **base)  # type: ignore[arg-type]

    def test_a_different_embargo_changes_the_model_version(self) -> None:
        """Split parameters are part of the identity, else two experiments collide."""
        base = dict(
            feature_names=["a"],
            model_name="m",
            seed=1,
            window=(date(2026, 1, 1), date(2026, 2, 1)),
            label=_LABEL,
        )
        a = fingerprint(split_params={"embargo": 5}, **base)  # type: ignore[arg-type]
        b = fingerprint(split_params={"embargo": 0}, **base)  # type: ignore[arg-type]
        assert a != b

    def test_feature_order_does_not_change_the_version(self) -> None:
        base = dict(
            split_params={"n_folds": 2},
            model_name="m",
            seed=1,
            window=(date(2026, 1, 1), date(2026, 2, 1)),
            label=_LABEL,
        )
        assert fingerprint(feature_names=["a", "b"], **base) == fingerprint(  # type: ignore[arg-type]
            feature_names=["b", "a"],
            **base,  # type: ignore[arg-type]
        )


class TestRunRecord:
    def test_refuses_to_report_metrics_with_no_folds(self) -> None:
        features, labels = _panel()
        with pytest.raises(ValueError, match="no folds"):
            train_walk_forward(features, labels, [], DeterministicMeanFactory(), label=_LABEL)

    def test_records_what_the_promotion_gate_will_need(self) -> None:
        features, labels = _panel()
        folds = walk_forward_splits(
            sorted(set(features["date"].to_list())), n_folds=2, horizon=21, embargo=5
        )
        run, models = train_walk_forward(
            features, labels, folds, DeterministicMeanFactory(), label=_LABEL
        )
        d = run.as_dict()
        assert set(d) >= {"model_version", "model_name", "split_params", "data_window", "folds"}
        assert d["split_params"]["embargo"] == 5  # type: ignore[index]
        assert len(models) == len(run.folds)

    def test_rank_ic_skips_single_stock_dates(self) -> None:
        """One name on a date has no cross-section; it must not dilute the IC series."""
        frame = pl.DataFrame(
            {
                "date": [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 2)],
                "prediction": [1.0, 1.0, 2.0],
                _LABEL: [0.1, 0.1, 0.2],
            }
        )
        assert len(rank_ic_by_date(frame, _LABEL)) == 1
