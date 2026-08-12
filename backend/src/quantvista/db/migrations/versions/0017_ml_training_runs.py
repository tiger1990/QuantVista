"""0017 ml_training_runs: the ML experiment record (QV-088)

Every walk-forward training run is recorded here so QV-089's champion/challenger gate can compare
models on evidence rather than on whatever was last printed to a log. `05` §5 asks for tracked
"experiments + datasets + metrics"; this is that table.

GLOBAL / no RLS, like ``scores`` and ``jobs_runs``: a trained model is reference data shared by all
tenants, written only by background jobs, never by a user action (project-context rule #1).

``model_version`` is UNIQUE and deterministic — it is a fingerprint over the feature set, split
parameters, model and seed (``ml/training.py::fingerprint``). Two runs sharing a version really are
the same experiment, so re-running upserts rather than accumulating duplicates.

Split parameters are stored as their own column rather than only inside ``metrics``, because the
promotion gate must be able to reject a challenger that was evaluated with a smaller embargo —
that comparison has to be queryable, not buried in a JSON blob nobody indexes.

Revision ID: 0017
Revises: 0016
Create Date: 2026-08-11
"""

from __future__ import annotations

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE ml_training_runs (
            id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            model_version  text NOT NULL UNIQUE,     -- deterministic fingerprint (QV-088)
            model_name     text NOT NULL,            -- e.g. lightgbm:regressor
            label_column   text NOT NULL,            -- e.g. label_fwd_return_21
            seed           integer NOT NULL,
            n_features     integer NOT NULL,
            data_start     date NOT NULL,
            data_end       date NOT NULL,
            -- The leakage controls, queryable on purpose: the promotion gate must be able to
            -- reject a challenger evaluated with a weaker embargo than the champion.
            n_folds        integer NOT NULL,
            horizon        integer NOT NULL,
            embargo        integer NOT NULL,
            metrics        jsonb NOT NULL DEFAULT '{}'::jsonb,   -- aggregate: rank_ic, icir, hit
            folds          jsonb NOT NULL DEFAULT '[]'::jsonb,   -- per-fold detail
            artifact_uri   text,                                  -- object-store pointer (QV-067)
            created_at     timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX ix_ml_training_runs_created_at ON ml_training_runs (created_at DESC);
        CREATE INDEX ix_ml_training_runs_model_name ON ml_training_runs (model_name, created_at DESC);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ml_training_runs;")
