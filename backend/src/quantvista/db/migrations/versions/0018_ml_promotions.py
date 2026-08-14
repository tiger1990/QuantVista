"""0018 ml_promotions: champion/challenger decision log (QV-089)

Every promotion *decision* is recorded, not just the winners. `05` §5 requires promotion to be
governed and traceable; a table holding only current champions answers "who is champion" but not
"what did we reject, and why" — and the rejections are the more interesting half when a model is
later questioned.

GLOBAL / no RLS, like ``ml_training_runs`` and ``scores``: a promotion is reference data written by
an operator-invoked job, never by a user action.

**At most one champion, enforced by the schema.** ``ix_ml_promotions_single_champion`` is a partial
unique index over ``(verdict='promote') WHERE superseded_at IS NULL``. Application-level "demote the
old one, promote the new one" is a race: two concurrent evaluations can both read "no champion" and
both write one. A partial unique index makes the second write fail instead.

Retains the compared metrics rather than only the verdict, so a decision can be re-examined without
re-running the backtest — which would need the exact data vintage and may no longer be reproducible.

Revision ID: 0018
Revises: 0017
Create Date: 2026-08-14
"""

from __future__ import annotations

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ml_promotions (
            id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            model_version      text NOT NULL REFERENCES ml_training_runs (model_version),
            verdict            text NOT NULL CHECK (verdict IN ('promote','reject')),
            reason             text NOT NULL,
            metric             text NOT NULL,
            challenger_value   double precision,   -- NULL = could not evaluate (not zero)
            baseline_value     double precision,
            margin_required    double precision NOT NULL,
            -- The spec the comparison ran on. Without it a verdict is not interpretable later:
            -- "beat the baseline" means nothing unless you know over which window and universe.
            backtest_spec      jsonb NOT NULL DEFAULT '{}'::jsonb,
            decided_at         timestamptz NOT NULL DEFAULT now(),
            -- Set when a later model takes over. Only a promoted, un-superseded row is champion.
            superseded_at      timestamptz
        );

        -- At most one live champion, enforced by Postgres rather than by application logic.
        CREATE UNIQUE INDEX ix_ml_promotions_single_champion
            ON ml_promotions ((verdict))
            WHERE verdict = 'promote' AND superseded_at IS NULL;

        CREATE INDEX ix_ml_promotions_model_version ON ml_promotions (model_version, decided_at DESC);
        CREATE INDEX ix_ml_promotions_decided_at ON ml_promotions (decided_at DESC);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ml_promotions;")
