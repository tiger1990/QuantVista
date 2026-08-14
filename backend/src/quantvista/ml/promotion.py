"""Champion/challenger promotion gate (QV-089).

`05` §5: "a model only promotes if it beats the factor baseline on out-of-sample, bias-controlled
backtests". This module is that rule, and nothing else — it is **pure**: two backtest metric sets,
two run records, a verdict. No database, no engine, no model. Every rule is therefore unit-testable
in isolation, which matters because the rules are the product here, not the plumbing.

**Order is load-bearing.** Leakage controls are checked *before* metrics, and that is not a style
preference: a challenger evaluated with ``embargo=0`` will usually beat a champion evaluated at
``embargo=5`` **precisely because it is leakier**. A gate that compares metrics first and controls
second would systematically reward the thing it exists to prevent. QV-088 made ``horizon`` and
``embargo`` queryable columns for exactly this check.

**The primary metric is the information ratio** vs the benchmark, from QV-068's metric suite. It
answers "is this better *risk-adjusted* than what we already have", which raw return does not — a
challenger can beat the baseline on return purely by taking more risk, and shipping that as an
improvement would be dishonest.

One edge worth knowing before trusting the number: ``backtest_metrics`` returns an IR of ``0.0``
(not NaN) when tracking error is zero, so "held the benchmark exactly" and "no skill" are the same
value. A beat-by-margin rule rejects both, which is the right outcome — but do not read ``0.0`` as
evidence of anything beyond "did not win".
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

#: Metric the gate decides on. Present in `analytics.backtest_metrics.compute_metrics` output.
PRIMARY_METRIC = "information_ratio"

#: A challenger must beat the baseline by more than this to promote. Non-zero on purpose: a
#: hair's-breadth win over a short window is noise, and ties must not promote (AC 4).
DEFAULT_MIN_MARGIN = 0.05


class Verdict:
    """Outcome labels. Strings rather than an enum so they land in JSONB unchanged."""

    PROMOTE = "promote"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class LeakageControls:
    """The evaluation strictness of a run, as recorded in ``ml_training_runs``."""

    horizon: int
    embargo: int
    n_folds: int

    def at_least_as_strict_as(self, other: LeakageControls) -> bool:
        """Strictness is per-control: a longer embargo does not excuse fewer folds.

        ``horizon`` is compared for *equality*, not ordering — a 63-session label is not a
        "stricter" version of a 21-session one, it is a different question, and comparing models
        that predict different things is meaningless.
        """
        return (
            self.horizon == other.horizon
            and self.embargo >= other.embargo
            and self.n_folds >= other.n_folds
        )


@dataclass(frozen=True, slots=True)
class PromotionDecision:
    """A verdict with its reasons — AC 3 requires a rejection to say why."""

    verdict: str
    reason: str
    metric: str
    challenger_value: float | None
    baseline_value: float | None
    margin_required: float

    @property
    def promoted(self) -> bool:
        return self.verdict == Verdict.PROMOTE

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "reason": self.reason,
            "metric": self.metric,
            "challenger_value": self.challenger_value,
            "baseline_value": self.baseline_value,
            "margin_required": self.margin_required,
        }


def _metric(metrics: dict[str, Any], key: str) -> float | None:
    """Read a metric as a float, or ``None`` when absent/unusable.

    ``compute_metrics`` stores Decimals as strings (`_s`), so values arrive as text; and QV-088
    encodes non-finite values as JSON ``null``. Both must become ``None`` rather than raising or
    silently becoming ``0.0`` — "could not evaluate" is not "scored zero".
    """
    raw = metrics.get(key)
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) or math.isinf(value) else value


def evaluate(
    *,
    challenger_metrics: dict[str, Any],
    baseline_metrics: dict[str, Any],
    challenger_controls: LeakageControls,
    champion_controls: LeakageControls | None = None,
    metric: str = PRIMARY_METRIC,
    min_margin: float = DEFAULT_MIN_MARGIN,
) -> PromotionDecision:
    """Decide whether a challenger may be promoted over the factor baseline.

    ``baseline_metrics`` is the **factor composite** run on the same spec — the bar `05` §5 sets.
    ``champion_controls`` is the incumbent ML model's evaluation strictness, or ``None`` when there
    is no champion yet (the first challenger still has to beat the factor baseline).

    Rules run in order and short-circuit:

    1. leakage controls at least as strict as the champion's;
    2. both metrics present and finite;
    3. challenger beats baseline by more than ``min_margin``.
    """
    challenger_value = _metric(challenger_metrics, metric)
    baseline_value = _metric(baseline_metrics, metric)

    def decide(verdict: str, reason: str) -> PromotionDecision:
        return PromotionDecision(
            verdict=verdict,
            reason=reason,
            metric=metric,
            challenger_value=challenger_value,
            baseline_value=baseline_value,
            margin_required=min_margin,
        )

    # 1. Controls FIRST — before any metric is looked at (see module docstring).
    if champion_controls is not None and not challenger_controls.at_least_as_strict_as(
        champion_controls
    ):
        return decide(
            Verdict.REJECT,
            "evaluated with weaker leakage controls than the champion "
            f"(challenger h={challenger_controls.horizon} e={challenger_controls.embargo} "
            f"f={challenger_controls.n_folds}; champion h={champion_controls.horizon} "
            f"e={champion_controls.embargo} f={champion_controls.n_folds})",
        )

    # 2. An unevaluable metric is a rejection, never a 0.0 that reads as a legitimate loss.
    if challenger_value is None:
        return decide(Verdict.REJECT, f"challenger has no usable {metric}")
    if baseline_value is None:
        return decide(Verdict.REJECT, f"baseline has no usable {metric} to compare against")

    # 3. Beat the baseline by the margin. `>` not `>=`: a tie does not promote.
    if challenger_value - baseline_value > min_margin:
        return decide(
            Verdict.PROMOTE,
            f"{metric} {challenger_value:.4f} beats baseline {baseline_value:.4f} "
            f"by more than {min_margin}",
        )
    return decide(
        Verdict.REJECT,
        f"{metric} {challenger_value:.4f} does not beat baseline {baseline_value:.4f} "
        f"by the required margin {min_margin}",
    )


__all__ = [
    "DEFAULT_MIN_MARGIN",
    "PRIMARY_METRIC",
    "LeakageControls",
    "PromotionDecision",
    "Verdict",
    "evaluate",
]
