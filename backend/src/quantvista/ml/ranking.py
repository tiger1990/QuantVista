"""ML-ranked view of the backtest data seam (QV-089).

The champion/challenger comparison must run on the **same engine** as the factor baseline, or it is
not a comparison. The engine already asks its data seam one question per rebalance date — "what are
the top ``top_n`` names as of this date?" — so an ML challenger only has to answer that question
differently. Everything else (PIT price panel, survivorship-free universe, forced exits) delegates
untouched.

That is the whole design, and it is deliberate: a second, ML-specific backtest path would be a
second place for look-ahead to hide, and the QV-066 counterfactual guards only protect the path they
run through.

``Predictor`` is injected rather than constructed here, so the decorator is testable with a two-line
stub and the gate's behaviour can be verified with no model, no artifact and no database.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from quantvista.analytics.backtest import BacktestData


class Predictor(Protocol):
    """Scores a set of stocks as of a date. Higher is better, ties broken by the caller.

    A stock the model cannot score must be **absent** from the result, not scored 0.0 — the factor
    baseline excludes unscored names rather than imputing them
    (``backtest_data.ranked_universe``), and a challenger that silently treats "no data" as
    "average" would be compared against a baseline that does not.
    """

    # Positional-only (`/`): a callback protocol must not dictate the parameter NAMES its
    # implementations use, only their types and order.
    def __call__(self, as_of: date, stock_ids: Sequence[UUID], /) -> dict[UUID, float]: ...


class MLRankedData:
    """A ``BacktestData`` whose ranking comes from a model; every other read delegates.

    Structurally satisfies the ``BacktestData`` protocol, so ``BacktestEngine`` accepts it with no
    change and inherits QV-063's PIT firewall and QV-064's survivorship-free universe through the
    wrapped instance.
    """

    def __init__(self, inner: BacktestData, predictor: Predictor) -> None:
        self._inner = inner
        self._predictor = predictor

    # --- the one method that differs -----------------------------------------

    def ranked_universe(
        self,
        as_of: date,
        universe: Sequence[UUID],
        *,
        rank_by: str = "composite",
        top_n: int,
    ) -> list[UUID]:
        """Top ``top_n`` by model score at ``as_of``.

        ``rank_by`` is accepted and ignored: the engine passes the spec's factor field, which has no
        meaning for a model. It stays in the signature because the protocol defines it — silently
        ignoring it is correct here, and asserting on it would break the shared ``BacktestSpec``.

        Ordering matches the factor path exactly (`backtest_data.ranked_universe`): score
        descending, then ``stock_id`` ascending. Determinism is not cosmetic — a comparison whose
        holdings depend on dict ordering cannot be reproduced or defended.
        """
        scores = self._predictor(as_of, universe)
        ranked = sorted(
            ((value, stock_id) for stock_id, value in scores.items() if value is not None),
            key=lambda t: (-t[0], str(t[1])),
        )
        return [stock_id for _, stock_id in ranked[:top_n]]

    # --- everything else delegates -------------------------------------------

    def universe_as_of(
        self, as_of: date, *, index_code: str = "NIFTY200", market: str = "NSE"
    ) -> list[UUID]:
        return self._inner.universe_as_of(as_of, index_code=index_code, market=market)

    def basket_ids(self, symbols: Sequence[str], *, market: str = "NSE") -> list[UUID]:
        return self._inner.basket_ids(symbols, market=market)

    def price_panel(
        self, start: date, end: date, stock_ids: Sequence[UUID]
    ) -> dict[UUID, dict[date, Decimal]]:
        return self._inner.price_panel(start, end, stock_ids)

    def last_price_as_of(
        self, as_of: date, stock_ids: Sequence[UUID]
    ) -> dict[UUID, tuple[date, Decimal]]:
        return self._inner.last_price_as_of(as_of, stock_ids)


__all__ = ["MLRankedData", "Predictor"]
