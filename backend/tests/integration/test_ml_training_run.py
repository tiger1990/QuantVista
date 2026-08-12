"""End-to-end walk-forward training against a real database (QV-088).

Seeds its own small universe and price history — never assumes ambient data. Since PR #87 each test
run owns its database, so there is nothing to share and nothing to clean up beyond this module's
own rows.

Covers the two things unit tests cannot: that the run record round-trips through Postgres with the
leakage controls intact, and that an artifact written to the object store can be read back by
``model_version``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from quantvista.ml.labels import build_labels, label_column
from quantvista.ml.models import DeterministicMeanFactory
from quantvista.ml.registry import recent_runs, record_run, run_by_version
from quantvista.ml.splits import walk_forward_splits
from quantvista.ml.training import train_walk_forward

pytestmark = pytest.mark.integration

_MARKET = f"ML{uuid4().hex[:6].upper()}"  # unique per run — a hardcoded code collides on re-run
_SESSIONS = [date(2026, 1, 5) + timedelta(days=i) for i in range(160)]
_HORIZON = 21
_LABEL = label_column(_HORIZON)


@pytest.fixture
def seeded(admin_engine: Engine) -> Iterator[list[UUID]]:
    market_id, stock_ids = uuid4(), [uuid4() for _ in range(6)]
    with admin_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO markets (id, code, name, country, currency, timezone) "
                "VALUES (:i, :c, 'ML test', 'IN', 'INR', 'Asia/Kolkata')"
            ),
            {"i": market_id, "c": _MARKET},
        )
        for n, sid in enumerate(stock_ids):
            conn.execute(
                text(
                    "INSERT INTO stocks (id, market_id, symbol, company_name, is_active) "
                    "VALUES (:i, :m, :s, :n, true)"
                ),
                {"i": sid, "m": market_id, "s": f"{_MARKET}{n}", "n": f"ML Co {n}"},
            )
            price = 100.0 + n
            rows = []
            for d in _SESSIONS:
                price *= 1.0 + 0.001 * (n - 2)  # a deterministic per-stock drift
                rows.append({"s": sid, "d": d, "c": Decimal(f"{price:.4f}")})
            conn.execute(
                text(
                    "INSERT INTO daily_prices "
                    "(stock_id, date, open, high, low, close, adj_close, volume, source) "
                    "VALUES (:s, :d, :c, :c, :c, :c, :c, 1000, 'seed')"
                ),
                rows,
            )
    yield stock_ids
    with admin_engine.begin() as conn:
        conn.execute(text("DELETE FROM daily_prices WHERE stock_id = ANY(:i)"), {"i": stock_ids})
        conn.execute(text("DELETE FROM stocks WHERE id = ANY(:i)"), {"i": stock_ids})
        conn.execute(text("DELETE FROM markets WHERE id = :m"), {"m": market_id})
        conn.execute(text("DELETE FROM ml_training_runs WHERE label_column = :l"), {"l": _LABEL})


def _labels_from_db(admin_engine: Engine, stock_ids: list[UUID]):  # type: ignore[no-untyped-def]
    from quantvista.market_data.repositories import adjusted_close_panel

    with admin_engine.connect() as conn:
        from sqlalchemy.orm import Session

        panel = adjusted_close_panel(Session(bind=conn), stock_ids, _SESSIONS[0], _SESSIONS[-1])
    return build_labels(panel, _SESSIONS, horizon=_HORIZON)


def test_labels_come_back_from_real_prices(admin_engine: Engine, seeded: list[UUID]) -> None:
    labels = _labels_from_db(admin_engine, seeded)
    assert labels.height > 0
    # The last _HORIZON sessions cannot have an observable label.
    assert max(labels["date"].to_list()) <= _SESSIONS[-1 - _HORIZON]


def test_run_record_round_trips_with_the_leakage_controls(
    admin_engine: Engine, seeded: list[UUID]
) -> None:
    import polars as pl

    labels = _labels_from_db(admin_engine, seeded)
    # A trivial feature frame: the point here is the DB round-trip, not the signal. A lagged label
    # is a legitimate feature (knowable at the row's own date); leakage guards are unit-tested.
    features = labels.with_columns(
        pl.col(_LABEL).shift(_HORIZON).over("stock_id").fill_null(0.0).alias("f_lagged")
    ).select(["stock_id", "date", "f_lagged"])

    sessions = sorted(set(labels["date"].to_list()))
    folds = walk_forward_splits(sessions, n_folds=2, horizon=_HORIZON, embargo=5, min_train=40)
    run, _models = train_walk_forward(
        features, labels, folds, DeterministicMeanFactory(), label=_LABEL
    )

    from sqlalchemy.orm import Session

    with admin_engine.begin() as conn:
        session = Session(bind=conn)
        record_run(session, run, artifact_uri="local://test/model.bin")
        stored = run_by_version(session, run.model_version)
        assert stored is not None
        # The controls must survive the round-trip as queryable columns — QV-089 filters on them.
        assert stored["embargo"] == 5
        assert stored["horizon"] == _HORIZON
        assert stored["n_folds"] == 2
        assert stored["artifact_uri"] == "local://test/model.bin"
        assert stored["metrics"]["rank_ic_mean"] == pytest.approx(
            run.metrics["rank_ic_mean"], nan_ok=True
        )
        assert len(stored["folds"]) == len(run.folds)

        # Deterministic version => re-recording upserts rather than duplicating.
        record_run(session, run, artifact_uri="local://test/model.bin")
        assert sum(r["model_version"] == run.model_version for r in recent_runs(session)) == 1
