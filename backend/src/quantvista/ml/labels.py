"""Forward-return labels for the ML training panel (QV-088).

The label is the one column in this pipeline that is *supposed* to look forward: a row dated ``D``
carries the return realised over ``D+1 … D+h``. That makes it the most dangerous column in the
codebase — a forward-looking value sitting next to backward-looking features, one careless join
away from becoming a feature and producing a model that "predicts" the past.

Three rules keep it honest, and each is enforced by a test rather than by convention:

1. **The horizon is measured in trading SESSIONS, not rows and not calendar days.** Each stock is
   reindexed onto the canonical session spine first, so a halted or thinly-traded name cannot get a
   shorter horizon than its peers just because it has fewer bars.
2. **An unobservable label is dropped, never imputed.** A row whose ``D+h`` lies past the end of the
   data has no label and must leave the training set. Filling it (with zero, with the mean, with the
   last value) invents a target and the model happily learns it.
3. **The label is never returned inside the feature frame.** ``build_labels`` returns its own frame,
   joined by the caller at training time — so a feature-selection bug cannot silently pick it up.

The forward shift here is ``shift(-horizon)``. In `features.py` a negative shift would be a leak; in
this module it is the definition. Do not "fix" it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from uuid import UUID

import polars as pl

#: Default horizon, ~1 trading month — matches the LAG/ROLL windows the feature store already uses.
DEFAULT_HORIZON: int = 21

#: Name of the produced column. Prefixed so a stray `select("^label_.*$")` cannot match a feature.
LABEL_PREFIX = "label_fwd_return"


def label_column(horizon: int) -> str:
    """The label column name for ``horizon`` (e.g. ``label_fwd_return_21``)."""
    return f"{LABEL_PREFIX}_{horizon}"


def build_labels(
    price_panel: Mapping[UUID, Mapping[date, Decimal]],
    sessions: Sequence[date],
    *,
    horizon: int = DEFAULT_HORIZON,
) -> pl.DataFrame:
    """Forward return over ``horizon`` sessions, one row per ``(stock_id, date)``.

    ``price_panel`` is ``market_data.repositories.adjusted_close_panel`` output (adjusted close, so
    splits and dividends do not masquerade as returns). ``sessions`` is the canonical spine from
    ``market_data.trading_calendar.sessions_in_range`` — passed in rather than derived from the
    panel's own dates, because the dev feed returns bars on some exchange holidays and deriving the
    spine from the data is exactly what broke the QV-105 coverage metric.

    Returns columns ``stock_id``, ``date``, ``label_fwd_return_{horizon}``. Rows whose full horizon
    is not observable are absent.
    """
    if horizon < 1:
        raise ValueError(f"horizon must be >= 1 session, got {horizon}")
    if not price_panel or not sessions:
        return pl.DataFrame(
            schema={"stock_id": pl.String, "date": pl.Date, label_column(horizon): pl.Float64}
        )

    spine = sorted(sessions)
    # Reindex every stock onto the full spine so a missing bar becomes a null rather than silently
    # shortening that stock's horizon (rule 1). Prices are Decimal in the DB; float is right here --
    # these become a model target, not money.
    records: list[dict[str, object]] = [
        {
            "stock_id": str(stock_id),
            "date": session,
            "price": (None if (p := prices.get(session)) is None else float(p)),
        }
        for stock_id, prices in price_panel.items()
        for session in spine
    ]

    frame = pl.DataFrame(records).sort(["stock_id", "date"])
    future = pl.col("price").shift(-horizon).over("stock_id")  # deliberate: this is the label
    return (
        frame.with_columns((future / pl.col("price") - 1.0).alias(label_column(horizon)))
        .drop("price")
        .drop_nulls(label_column(horizon))  # rule 2: unobservable -> dropped, never imputed
        .select(["stock_id", "date", label_column(horizon)])
    )


__all__ = ["DEFAULT_HORIZON", "LABEL_PREFIX", "build_labels", "label_column"]
