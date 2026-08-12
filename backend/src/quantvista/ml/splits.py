"""Purged walk-forward cross-validation over a session spine (QV-088).

`05` §5 requires "walk-forward / purged time-series CV (no random K-fold on time series), embargo
around rebalance to prevent leakage". This module is that requirement, expressed so that violating
it is impossible rather than merely discouraged: the splitter works on **dates**, and every fold it
emits satisfies ``max(train) < min(test)`` by construction. There is no shuffle parameter to get
wrong and no random state to forget.

Two subtractions matter, and neither is visible in a metric when it is missing — the model just
looks better:

**Purge.** A training row dated ``D`` carries a label realised over ``D+1 … D+h``. If the test
window begins before ``D+h``, that training row has already observed part of the test period. So
the ``horizon`` sessions immediately preceding the test window are removed from training. Without
this, a 21-session label and an adjacent test fold share three weeks of outcome.

**Embargo.** Even after purging, the sessions just before a test window share slow-moving state with
it — the same fundamentals, the same regime, overlapping rolling features. The embargo drops a
further band. It is a separate parameter because it answers a different question from the purge:
purge removes *mechanical* label overlap, embargo removes *statistical* proximity.

Purely functional and DB-free, so every property below is exhaustively unit-testable.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

#: Default embargo in sessions (~1 trading week). Deliberately non-zero: an embargo of 0 is the
#: common silent mistake, so the default must not be the mistake.
DEFAULT_EMBARGO: int = 5

#: Minimum training sessions before the first fold. Defaults to the longest feature window
#: (``features.ROLL_WINDOWS`` tops out at 63), because rows earlier than that have partially null
#: rolling columns — training fold 0 on them means fitting mostly-missing features and calling the
#: resulting metric out-of-sample performance.
DEFAULT_MIN_TRAIN: int = 63


class SplitConfigurationError(ValueError):
    """Raised when a split configuration would produce a leaky or empty scheme."""


@dataclass(frozen=True, slots=True)
class Fold:
    """One walk-forward fold: an ordered, disjoint (train, test) pair of session dates.

    ``purged`` and ``embargoed`` record what was removed, so a run record can prove the guard was
    actually applied rather than merely configured.
    """

    index: int
    train: tuple[date, ...]
    test: tuple[date, ...]
    purged: tuple[date, ...]
    embargoed: tuple[date, ...]

    def __post_init__(self) -> None:
        # The invariant the whole module exists to guarantee. Cheap, and it turns any future
        # refactor that breaks ordering into an immediate failure rather than an inflated Sharpe.
        if self.train and self.test and max(self.train) >= min(self.test):
            raise SplitConfigurationError(
                f"fold {self.index}: train ends {max(self.train)} which is not before "
                f"test start {min(self.test)} — this is look-ahead"
            )


def walk_forward_splits(
    sessions: Sequence[date],
    *,
    n_folds: int = 3,
    horizon: int = 21,
    embargo: int = DEFAULT_EMBARGO,
    min_train: int = DEFAULT_MIN_TRAIN,
) -> list[Fold]:
    """Expanding-window walk-forward folds with purge + embargo.

    The spine is divided into ``n_folds`` contiguous test blocks over its tail. For each block,
    training is everything strictly before it, minus the ``horizon + embargo`` sessions immediately
    preceding it (purge, then embargo).

    Expanding rather than sliding: each fold trains on all available history, which is what a
    production retrain would do. A sliding window would additionally discard old regimes.

    Raises ``SplitConfigurationError`` rather than returning something subtly wrong when the
    configuration cannot produce honest folds — a silently empty fold list reads as "no leakage".
    """
    if n_folds < 1:
        raise SplitConfigurationError(f"n_folds must be >= 1, got {n_folds}")
    if horizon < 1:
        raise SplitConfigurationError(f"horizon must be >= 1, got {horizon}")
    if embargo < 0:
        raise SplitConfigurationError(f"embargo must be >= 0, got {embargo}")

    spine = sorted(set(sessions))
    gap = horizon + embargo
    # Every fold needs: min_train sessions + the removed band + at least one test session.
    required = min_train + gap + n_folds
    if len(spine) < required:
        raise SplitConfigurationError(
            f"{len(spine)} sessions is too few for n_folds={n_folds}, horizon={horizon}, "
            f"embargo={embargo} (need >= {required}). Widen the window or reduce the folds — "
            f"do not reduce the embargo to make this fit."
        )

    # Test blocks tile the tail; the head is reserved so fold 0 has training data.
    head = len(spine) - (len(spine) - min_train - gap)
    test_pool = spine[head:]
    block = len(test_pool) // n_folds
    if block < 1:
        raise SplitConfigurationError(
            f"n_folds={n_folds} leaves no test sessions per fold over {len(test_pool)} available"
        )

    folds: list[Fold] = []
    for i in range(n_folds):
        lo = i * block
        hi = len(test_pool) if i == n_folds - 1 else (i + 1) * block  # last fold absorbs remainder
        test = test_pool[lo:hi]
        test_start = test[0]

        before = [d for d in spine if d < test_start]
        keep = before[: max(0, len(before) - gap)]
        removed = before[len(keep) :]
        # `removed` is ordered oldest->newest: the purge band abuts the test window, the embargo
        # sits between purge and the kept training data.
        embargoed = tuple(removed[:embargo]) if embargo else ()
        purged = tuple(removed[embargo:])

        if not keep:
            raise SplitConfigurationError(
                f"fold {i}: no training sessions remain after removing {len(removed)} "
                f"(purge {horizon} + embargo {embargo}) before {test_start}"
            )
        folds.append(
            Fold(
                index=i,
                train=tuple(keep),
                test=tuple(test),
                purged=purged,
                embargoed=embargoed,
            )
        )
    return folds


__all__ = [
    "DEFAULT_EMBARGO",
    "DEFAULT_MIN_TRAIN",
    "Fold",
    "SplitConfigurationError",
    "walk_forward_splits",
]
