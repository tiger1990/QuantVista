"""Promotion-gate guards (QV-089).

The gate is pure, so these need no database, no engine and no model — every rule is exercised
directly. The three that matter are in `TestNegativeControls`, and one of them is the reason the
rule ordering exists: a challenger with **better metrics but weaker leakage controls must lose**.
Get that backwards and the gate systematically promotes the leakiest model available.
"""

from __future__ import annotations

import pytest

from quantvista.ml.promotion import (
    DEFAULT_MIN_MARGIN,
    PRIMARY_METRIC,
    LeakageControls,
    Verdict,
    evaluate,
)

_STRICT = LeakageControls(horizon=21, embargo=5, n_folds=3)


def _metrics(ir: float | str | None) -> dict[str, object]:
    """A metrics dict shaped like `compute_metrics` output (Decimals arrive as strings)."""
    return {PRIMARY_METRIC: ir, "total_return": "0.1"}


class TestNegativeControls:
    def test_a_worse_challenger_is_rejected(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.20),
            baseline_metrics=_metrics(0.80),
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.REJECT
        assert "does not beat baseline" in d.reason

    def test_a_better_challenger_is_promoted(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.90),
            baseline_metrics=_metrics(0.40),
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.PROMOTE
        assert d.promoted

    def test_weaker_controls_lose_even_with_better_metrics(self) -> None:
        """The control this gate exists for.

        A challenger evaluated at embargo=0 will usually beat one at embargo=5 *because* it is
        leakier. If this ever promotes, the gate rewards leakage.
        """
        leaky = LeakageControls(horizon=21, embargo=0, n_folds=3)
        d = evaluate(
            challenger_metrics=_metrics(9.99),  # spectacular, and not to be trusted
            baseline_metrics=_metrics(0.10),
            challenger_controls=leaky,
            champion_controls=_STRICT,
        )
        assert d.verdict == Verdict.REJECT
        assert "weaker leakage controls" in d.reason

    def test_controls_are_checked_before_metrics(self) -> None:
        """Order matters: the reason must name the controls, not the metric comparison."""
        d = evaluate(
            challenger_metrics=_metrics(None),  # also unevaluable
            baseline_metrics=_metrics(0.10),
            challenger_controls=LeakageControls(horizon=21, embargo=0, n_folds=3),
            champion_controls=_STRICT,
        )
        assert "weaker leakage controls" in d.reason


class TestTheBar:
    def test_a_tie_does_not_promote(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.50),
            baseline_metrics=_metrics(0.50),
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.REJECT

    def test_a_win_smaller_than_the_margin_does_not_promote(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.50 + DEFAULT_MIN_MARGIN / 2),
            baseline_metrics=_metrics(0.50),
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.REJECT

    def test_the_margin_is_a_parameter_not_a_constant(self) -> None:
        args = dict(
            challenger_metrics=_metrics(0.55),
            baseline_metrics=_metrics(0.50),
            challenger_controls=_STRICT,
        )
        assert evaluate(**args, min_margin=0.01).verdict == Verdict.PROMOTE  # type: ignore[arg-type]
        assert evaluate(**args, min_margin=0.50).verdict == Verdict.REJECT  # type: ignore[arg-type]

    def test_string_metrics_are_parsed(self) -> None:
        """compute_metrics stores Decimals as strings; the gate must not compare text."""
        d = evaluate(
            challenger_metrics=_metrics("0.90"),
            baseline_metrics=_metrics("0.40"),
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.PROMOTE


class TestUnevaluableMetrics:
    @pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "not-a-number"])
    def test_an_unusable_challenger_metric_is_rejected_not_zeroed(self, bad: object) -> None:
        """ "Could not evaluate" must not read as "scored zero and lost" — the reason differs."""
        d = evaluate(
            challenger_metrics=_metrics(bad),  # type: ignore[arg-type]
            baseline_metrics=_metrics(0.10),
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.REJECT
        assert "no usable" in d.reason
        assert d.challenger_value is None

    def test_a_missing_baseline_is_rejected(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.90),
            baseline_metrics={},
            challenger_controls=_STRICT,
        )
        assert d.verdict == Verdict.REJECT
        assert "baseline has no usable" in d.reason


class TestLeakageControls:
    def test_a_longer_embargo_is_stricter(self) -> None:
        assert LeakageControls(21, 10, 3).at_least_as_strict_as(_STRICT)

    def test_fewer_folds_is_not_stricter_even_with_a_longer_embargo(self) -> None:
        """Strictness is per-control; one axis must not buy another."""
        assert not LeakageControls(21, 50, 1).at_least_as_strict_as(_STRICT)

    def test_a_different_horizon_is_not_comparable(self) -> None:
        """A 63-session label is a different question, not a stricter 21-session one."""
        assert not LeakageControls(63, 5, 3).at_least_as_strict_as(_STRICT)
        assert not LeakageControls(5, 5, 3).at_least_as_strict_as(_STRICT)

    def test_identical_controls_are_acceptable(self) -> None:
        assert _STRICT.at_least_as_strict_as(_STRICT)


class TestFirstChallenger:
    def test_with_no_champion_the_factor_baseline_is_still_the_bar(self) -> None:
        """No champion does not mean no gate — `05` §5 sets the factor composite as the floor."""
        d = evaluate(
            challenger_metrics=_metrics(0.10),
            baseline_metrics=_metrics(0.80),
            challenger_controls=LeakageControls(21, 0, 1),  # weak, but nothing to compare against
            champion_controls=None,
        )
        assert d.verdict == Verdict.REJECT
        assert "does not beat baseline" in d.reason

    def test_a_good_first_challenger_promotes(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.90),
            baseline_metrics=_metrics(0.30),
            challenger_controls=_STRICT,
            champion_controls=None,
        )
        assert d.verdict == Verdict.PROMOTE


class TestDecisionRecord:
    def test_carries_both_values_and_the_margin(self) -> None:
        d = evaluate(
            challenger_metrics=_metrics(0.90),
            baseline_metrics=_metrics(0.40),
            challenger_controls=_STRICT,
        )
        record = d.as_dict()
        assert record["challenger_value"] == pytest.approx(0.90)
        assert record["baseline_value"] == pytest.approx(0.40)
        assert record["margin_required"] == DEFAULT_MIN_MARGIN
        assert record["metric"] == PRIMARY_METRIC

    def test_a_rejection_always_states_why(self) -> None:
        for challenger, baseline, controls, champion in [
            (0.1, 0.9, _STRICT, None),
            (9.9, 0.1, LeakageControls(21, 0, 3), _STRICT),
            (None, 0.1, _STRICT, None),
        ]:
            d = evaluate(
                challenger_metrics=_metrics(challenger),
                baseline_metrics=_metrics(baseline),
                challenger_controls=controls,
                champion_controls=champion,
            )
            assert d.verdict == Verdict.REJECT
            assert d.reason.strip()
