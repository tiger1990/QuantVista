"""Promotion persistence + the single-champion invariant (QV-089).

The invariant worth a database test is that **at most one champion is live**. It is enforced by a
partial unique index rather than by application code, because "demote the old, promote the new" is
a race: two concurrent evaluations can both read "no champion" and both write one. This test proves
Postgres refuses the second write, not merely that the happy path works.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from quantvista.ml.promotion import LeakageControls, Verdict, evaluate
from quantvista.ml.promotions_repo import current_champion, promotion_history, record_decision

pytestmark = pytest.mark.integration

_LABEL = "label_fwd_return_21"
_STRICT = LeakageControls(horizon=21, embargo=5, n_folds=3)


def _seed_run(conn: object, version: str) -> None:
    """ml_promotions.model_version FKs to ml_training_runs, so a run must exist first."""
    conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO ml_training_runs (model_version, model_name, label_column, seed, "
            "n_features, data_start, data_end, n_folds, horizon, embargo) "
            "VALUES (:v, 'test:model', :l, 7, 5, :s, :e, 3, 21, 5)"
        ),
        {"v": version, "l": _LABEL, "s": date(2026, 1, 1), "e": date(2026, 6, 1)},
    )


@pytest.fixture
def versions(admin_engine: Engine) -> Iterator[list[str]]:
    made = [f"tv{uuid4().hex[:10]}" for _ in range(3)]
    with admin_engine.begin() as conn:
        for v in made:
            _seed_run(conn, v)
    yield made
    with admin_engine.begin() as conn:
        conn.execute(text("DELETE FROM ml_promotions WHERE model_version = ANY(:v)"), {"v": made})
        conn.execute(
            text("DELETE FROM ml_training_runs WHERE model_version = ANY(:v)"), {"v": made}
        )


def _promote(challenger: float = 0.90, baseline: float = 0.30):  # type: ignore[no-untyped-def]
    return evaluate(
        challenger_metrics={"information_ratio": challenger},
        baseline_metrics={"information_ratio": baseline},
        challenger_controls=_STRICT,
    )


def test_a_promotion_becomes_the_champion(admin_engine: Engine, versions: list[str]) -> None:
    with admin_engine.begin() as conn:
        session = Session(bind=conn)
        record_decision(session, versions[0], _promote(), backtest_spec={"universe": "NIFTY200"})
        champ = current_champion(session)
        assert champ is not None
        assert champ["model_version"] == versions[0]


def test_a_rejection_is_recorded_but_does_not_become_champion(
    admin_engine: Engine, versions: list[str]
) -> None:
    """A log of winners alone cannot answer 'why was that model not shipped'."""
    with admin_engine.begin() as conn:
        session = Session(bind=conn)
        decision = _promote(challenger=0.10, baseline=0.80)
        assert decision.verdict == Verdict.REJECT
        record_decision(session, versions[0], decision)
        assert current_champion(session) is None
        history = promotion_history(session)
        assert any(h["model_version"] == versions[0] for h in history)
        assert history[0]["reason"]


def test_promoting_a_second_model_supersedes_the_first(
    admin_engine: Engine, versions: list[str]
) -> None:
    with admin_engine.begin() as conn:
        session = Session(bind=conn)
        record_decision(session, versions[0], _promote())
        record_decision(session, versions[1], _promote())
        champ = current_champion(session)
        assert champ is not None
        assert champ["model_version"] == versions[1]
        # The old decision survives as history rather than being overwritten.
        assert len([h for h in promotion_history(session) if h["verdict"] == "promote"]) == 2


def test_two_live_champions_are_refused_by_the_database(
    admin_engine: Engine, versions: list[str]
) -> None:
    """The invariant, proven against Postgres rather than trusted to application ordering."""
    with admin_engine.begin() as conn:
        session = Session(bind=conn)
        record_decision(session, versions[0], _promote())

    # Bypass record_decision's supersede step on purpose: this asserts the DATABASE refuses it.
    with admin_engine.begin() as conn, pytest.raises(IntegrityError):
        conn.execute(
            text(
                "INSERT INTO ml_promotions (model_version, verdict, reason, metric, "
                "margin_required) VALUES (:v, 'promote', 'forced', 'information_ratio', 0.05)"
            ),
            {"v": versions[1]},
        )


def test_a_promotion_for_an_unknown_model_version_is_refused(admin_engine: Engine) -> None:
    """The FK keeps the decision log honest: no promoting a model that was never trained."""
    with admin_engine.begin() as conn, pytest.raises(IntegrityError):
        conn.execute(
            text(
                "INSERT INTO ml_promotions (model_version, verdict, reason, metric, "
                "margin_required) VALUES ('never-trained', 'reject', 'x', "
                "'information_ratio', 0.05)"
            )
        )
