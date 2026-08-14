"""Persistence for promotion decisions (QV-089).

Separate from `registry.py` because it answers a different question: `ml_training_runs` records what
was *trained*, `ml_promotions` records what was *decided*. Keeping them apart means the promotion
gate can be re-run and re-recorded without touching the training history it judges.

Rejections are stored alongside promotions. A log of winners alone cannot answer "why was that model
not shipped", which is the first question asked when a signal underperforms.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from quantvista.ml.promotion import PromotionDecision, Verdict

_SUPERSEDE_SQL = text(
    """
    UPDATE ml_promotions
       SET superseded_at = now()
     WHERE verdict = 'promote' AND superseded_at IS NULL
    """
)

_INSERT_SQL = text(
    """
    INSERT INTO ml_promotions (
        model_version, verdict, reason, metric,
        challenger_value, baseline_value, margin_required, backtest_spec
    )
    VALUES (
        :model_version, :verdict, :reason, :metric,
        :challenger_value, :baseline_value, :margin_required, CAST(:backtest_spec AS jsonb)
    )
    RETURNING id
    """
)

_CHAMPION_SQL = text(
    """
    SELECT model_version, reason, metric, challenger_value, baseline_value, decided_at
    FROM ml_promotions
    WHERE verdict = 'promote' AND superseded_at IS NULL
    """
)

_HISTORY_SQL = text(
    """
    SELECT model_version, verdict, reason, metric, challenger_value, baseline_value,
           decided_at, superseded_at
    FROM ml_promotions
    ORDER BY decided_at DESC
    LIMIT :limit
    """
)


def record_decision(
    session: Session,
    model_version: str,
    decision: PromotionDecision,
    *,
    backtest_spec: dict[str, Any] | None = None,
) -> None:
    """Persist ``decision``. A promotion supersedes the incumbent champion first.

    The supersede and the insert share one transaction, so there is never a moment with two live
    champions or none. The partial unique index is the backstop if that is ever violated.
    """
    if decision.promoted:
        session.execute(_SUPERSEDE_SQL)
    session.execute(
        _INSERT_SQL,
        {
            "model_version": model_version,
            "verdict": decision.verdict,
            "reason": decision.reason,
            "metric": decision.metric,
            "challenger_value": decision.challenger_value,
            "baseline_value": decision.baseline_value,
            "margin_required": decision.margin_required,
            "backtest_spec": json.dumps(backtest_spec or {}),
        },
    )


def current_champion(session: Session) -> dict[str, Any] | None:
    """The live champion, or ``None`` when nothing has been promoted yet."""
    row = session.execute(_CHAMPION_SQL).mappings().first()
    return dict(row) if row is not None else None


def promotion_history(session: Session, *, limit: int = 50) -> list[dict[str, Any]]:
    """Every decision, newest first — rejections included."""
    return [dict(r) for r in session.execute(_HISTORY_SQL, {"limit": limit}).mappings().all()]


__all__ = ["Verdict", "current_champion", "promotion_history", "record_decision"]
