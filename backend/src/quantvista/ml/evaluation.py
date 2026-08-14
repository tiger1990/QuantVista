"""Wiring for a champion/challenger evaluation (QV-089).

Composes the pieces the other modules keep deliberately apart: run the same `BacktestSpec` twice —
once through the factor baseline, once through `MLRankedData` — hand both metric sets to the pure
gate, and record the verdict.

**Invoked, never scheduled.** There is no Beat entry and no Celery task here on purpose. Promoting a
model is a decision with consequences for what users are shown (`05` §5 requires ML output to be
labelled and governed), and a nightly job that silently swaps the champion is the opposite of
governance. QV-090 owns serving cadence; this stays a deliberate act.

The engine is passed in rather than constructed, so this composes with the QV-067 Parquet price
source and with a test double, and so `analytics` is not imported for its side effects.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from quantvista.analytics.backtest import BacktestData, BacktestEngine
from quantvista.ml.promotion import (
    DEFAULT_MIN_MARGIN,
    PRIMARY_METRIC,
    LeakageControls,
    PromotionDecision,
    evaluate,
)
from quantvista.ml.promotions_repo import current_champion, record_decision
from quantvista.ml.ranking import MLRankedData, Predictor
from quantvista.ml.registry import run_by_version


def controls_of(run: dict[str, Any]) -> LeakageControls:
    """Read the evaluation strictness off an ``ml_training_runs`` row."""
    return LeakageControls(
        horizon=int(run["horizon"]), embargo=int(run["embargo"]), n_folds=int(run["n_folds"])
    )


def evaluate_challenger(
    session: Session,
    baseline_data: BacktestData,
    spec: Any,
    *,
    model_version: str,
    predictor: Predictor,
    min_margin: float = DEFAULT_MIN_MARGIN,
    metric: str = PRIMARY_METRIC,
    record: bool = True,
) -> PromotionDecision:
    """Run challenger and baseline on the SAME spec and decide.

    ``spec`` is a ``BacktestSpec``; both runs receive the identical object, which is the point —
    same universe, window, cadence, ``top_n`` and costs, so only the ranking differs (AC 1).

    Raises ``LookupError`` when ``model_version`` has no training run: a model that was never
    recorded cannot have its leakage controls checked, and a challenger whose strictness is unknown
    must not be promotable.
    """
    run = run_by_version(session, model_version)
    if run is None:
        raise LookupError(f"no training run recorded for model_version {model_version!r}")

    baseline_metrics = BacktestEngine(baseline_data).run(spec).metrics
    challenger_metrics = BacktestEngine(MLRankedData(baseline_data, predictor)).run(spec).metrics

    champion = current_champion(session)
    champion_controls = None
    if champion is not None:
        champion_run = run_by_version(session, str(champion["model_version"]))
        champion_controls = controls_of(champion_run) if champion_run else None

    decision = evaluate(
        challenger_metrics=challenger_metrics,
        baseline_metrics=baseline_metrics,
        challenger_controls=controls_of(run),
        champion_controls=champion_controls,
        metric=metric,
        min_margin=min_margin,
    )
    if record:
        record_decision(session, model_version, decision, backtest_spec=_spec_summary(spec))
    return decision


def _spec_summary(spec: Any) -> dict[str, Any]:
    """The spec fields that make a verdict interpretable later.

    Stored with the decision because "beat the baseline" is meaningless without knowing over which
    window and universe — and the spec may not be reproducible once the data vintage moves on.
    """
    rules = getattr(spec, "rules", None)
    return {
        "universe": getattr(spec, "universe", None),
        "start": str(getattr(spec, "start", "")),
        "end": str(getattr(spec, "end", "")),
        "costs_bps": getattr(spec, "costs_bps", None),
        "rebalance": getattr(rules, "rebalance", None),
        "top_n": getattr(rules, "top_n", None),
    }


__all__ = ["controls_of", "evaluate_challenger"]
