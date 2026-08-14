"""Guards for the ML-ranked backtest data seam (QV-089).

Two properties matter, and both are about *comparability* rather than correctness of any model:

1. **Only the ranking differs.** Every other read must delegate, so the challenger and the factor
   baseline see identical prices, universe and forced-exit behaviour. If `price_panel` were
   reimplemented here, a difference in the data — not the model — could decide the comparison.
2. **The ordering matches the factor path exactly**, including the tie-break. A comparison whose
   holdings depend on dict iteration order cannot be reproduced or defended.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from uuid import UUID

from quantvista.ml.ranking import MLRankedData

_AS_OF = date(2026, 6, 1)


def _uid(n: int) -> UUID:
    return UUID(f"{n:08d}-0000-0000-0000-000000000000")


class _RecordingInner:
    """A stand-in ``BacktestData`` that records what was delegated to it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def universe_as_of(
        self, as_of: date, *, index_code: str = "NIFTY200", market: str = "NSE"
    ) -> list[UUID]:
        self.calls.append("universe_as_of")
        return [_uid(1), _uid(2)]

    def ranked_universe(
        self, as_of: date, universe: Sequence[UUID], *, rank_by: str = "composite", top_n: int
    ) -> list[UUID]:
        self.calls.append("ranked_universe")  # must never be reached through the decorator
        return []

    def basket_ids(self, symbols: Sequence[str], *, market: str = "NSE") -> list[UUID]:
        self.calls.append("basket_ids")
        return [_uid(9)]

    def price_panel(
        self, start: date, end: date, stock_ids: Sequence[UUID]
    ) -> dict[UUID, dict[date, Decimal]]:
        self.calls.append("price_panel")
        return {_uid(1): {start: Decimal("100")}}

    def last_price_as_of(
        self, as_of: date, stock_ids: Sequence[UUID]
    ) -> dict[UUID, tuple[date, Decimal]]:
        self.calls.append("last_price_as_of")
        return {_uid(1): (as_of, Decimal("100"))}


class TestDelegation:
    def test_every_read_other_than_ranking_delegates(self) -> None:
        inner = _RecordingInner()
        data = MLRankedData(inner, lambda as_of, ids: {})
        data.universe_as_of(_AS_OF)
        data.basket_ids(["RELIANCE"])
        data.price_panel(_AS_OF, _AS_OF, [_uid(1)])
        data.last_price_as_of(_AS_OF, [_uid(1)])
        assert inner.calls == ["universe_as_of", "basket_ids", "price_panel", "last_price_as_of"]

    def test_ranking_does_not_fall_through_to_the_factor_path(self) -> None:
        """If it did, the 'challenger' would silently be the baseline."""
        inner = _RecordingInner()
        data = MLRankedData(inner, lambda as_of, ids: {_uid(1): 1.0})
        data.ranked_universe(_AS_OF, [_uid(1)], top_n=1)
        assert "ranked_universe" not in inner.calls

    def test_delegated_arguments_are_passed_through(self) -> None:
        seen: dict[str, object] = {}

        class _Capture(_RecordingInner):
            def universe_as_of(
                self, as_of: date, *, index_code: str = "NIFTY200", market: str = "NSE"
            ) -> list[UUID]:
                seen.update(as_of=as_of, index_code=index_code, market=market)
                return []

        MLRankedData(_Capture(), lambda a, i: {}).universe_as_of(
            _AS_OF, index_code="NIFTY50", market="BSE"
        )
        assert seen == {"as_of": _AS_OF, "index_code": "NIFTY50", "market": "BSE"}


class TestRanking:
    def test_orders_by_score_descending(self) -> None:
        scores = {_uid(1): 0.1, _uid(2): 0.9, _uid(3): 0.5}
        data = MLRankedData(_RecordingInner(), lambda a, i: scores)
        assert data.ranked_universe(_AS_OF, list(scores), top_n=3) == [_uid(2), _uid(3), _uid(1)]

    def test_respects_top_n(self) -> None:
        scores = {_uid(i): float(i) for i in range(1, 6)}
        data = MLRankedData(_RecordingInner(), lambda a, i: scores)
        assert data.ranked_universe(_AS_OF, list(scores), top_n=2) == [_uid(5), _uid(4)]

    def test_ties_break_by_stock_id_like_the_factor_path(self) -> None:
        """Matches `backtest_data.ranked_universe`: score desc, then stock_id asc."""
        scores = {_uid(3): 0.5, _uid(1): 0.5, _uid(2): 0.5}
        data = MLRankedData(_RecordingInner(), lambda a, i: scores)
        assert data.ranked_universe(_AS_OF, list(scores), top_n=3) == [_uid(1), _uid(2), _uid(3)]

    def test_unscored_names_are_excluded_not_imputed(self) -> None:
        """The baseline excludes unscored names; a challenger must not treat them as average."""
        data = MLRankedData(_RecordingInner(), lambda a, i: {_uid(2): 0.3})
        assert data.ranked_universe(_AS_OF, [_uid(1), _uid(2), _uid(3)], top_n=5) == [_uid(2)]

    def test_an_empty_prediction_set_holds_nothing(self) -> None:
        """Better to hold nothing than to fall back to an unrelated ranking."""
        data = MLRankedData(_RecordingInner(), lambda a, i: {})
        assert data.ranked_universe(_AS_OF, [_uid(1), _uid(2)], top_n=5) == []

    def test_rank_by_is_ignored_rather_than_rejected(self) -> None:
        """The engine passes the spec's factor field; it is meaningless here but must not error."""
        data = MLRankedData(_RecordingInner(), lambda a, i: {_uid(1): 1.0})
        assert data.ranked_universe(_AS_OF, [_uid(1)], rank_by="momentum", top_n=1) == [_uid(1)]

    def test_the_predictor_receives_the_full_universe(self) -> None:
        seen: list[Sequence[UUID]] = []

        def predictor(as_of: date, ids: Sequence[UUID]) -> dict[UUID, float]:
            seen.append(list(ids))
            return {}

        universe = [_uid(1), _uid(2), _uid(3)]
        MLRankedData(_RecordingInner(), predictor).ranked_universe(_AS_OF, universe, top_n=2)
        assert seen == [universe]
