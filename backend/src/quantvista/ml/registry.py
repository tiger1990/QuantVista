"""Model registry: artifacts in the object store, run records in Postgres (QV-088).

`05` §5 asks for "model artifacts in object store + registry pointer" and tracked experiments. The
split follows what each store is actually good at:

- **The artifact** (a fitted model, opaque bytes) goes to the object store through the existing
  QV-067 seam — local-fs in dev, S3/MinIO in cloud. It is addressed by ``model_version``, so an
  artifact can always be traced back to the exact experiment that produced it.
- **The run record** (metrics, split parameters, data window) goes to ``ml_training_runs``, because
  QV-089's promotion gate needs to *query* it — "does this challenger beat the champion, and was it
  evaluated with at least as strong an embargo?" is a SQL question, not a blob-store one.

``model_version`` is deterministic, so writes are upserts: re-running an identical experiment
refreshes its record instead of accumulating near-duplicate rows that a promotion query would then
have to disambiguate.
"""

from __future__ import annotations

import json
import math
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from quantvista.ml.training import TrainingRun

#: Artifact layout inside the object store, mirroring the lake's path-partitioned style.
_ARTIFACT_PREFIX = "ml/models"

_UPSERT_RUN_SQL = text(
    """
    INSERT INTO ml_training_runs (
        model_version, model_name, label_column, seed, n_features,
        data_start, data_end, n_folds, horizon, embargo,
        metrics, folds, artifact_uri
    )
    VALUES (
        :model_version, :model_name, :label_column, :seed, :n_features,
        :data_start, :data_end, :n_folds, :horizon, :embargo,
        CAST(:metrics AS jsonb), CAST(:folds AS jsonb), :artifact_uri
    )
    ON CONFLICT (model_version) DO UPDATE SET
        metrics      = EXCLUDED.metrics,
        folds        = EXCLUDED.folds,
        artifact_uri = COALESCE(EXCLUDED.artifact_uri, ml_training_runs.artifact_uri),
        created_at   = now()
    RETURNING id
    """
)

_RUN_BY_VERSION_SQL = text(
    """
    SELECT model_version, model_name, label_column, seed, n_features,
           data_start, data_end, n_folds, horizon, embargo,
           metrics, folds, artifact_uri, created_at
    FROM ml_training_runs
    WHERE model_version = :model_version
    """
)

_RECENT_RUNS_SQL = text(
    """
    SELECT model_version, model_name, metrics, horizon, embargo, created_at
    FROM ml_training_runs
    ORDER BY created_at DESC
    LIMIT :limit
    """
)


def _json_safe(value: Any) -> Any:
    """Replace non-finite floats with ``None`` before serialising.

    ``json.dumps`` happily emits bare ``NaN`` / ``Infinity``, which are not valid JSON and which
    PostgreSQL's ``jsonb`` rejects outright — so an otherwise good run fails at the last step. NaN
    is a real outcome here (``rank_icir`` is undefined with a single fold, or zero IC variance), so
    it must be *encoded*, not prevented: ``null`` says "not computable", which is the truth.
    """
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def artifact_path(store: Any, model_version: str) -> str:
    """Where ``model_version``'s artifact lives inside ``store``."""
    return f"{store.base}/{_ARTIFACT_PREFIX}/{model_version}/model.bin"


def save_artifact(store: Any, model_version: str, payload: bytes) -> str:
    """Write the fitted-model bytes and return the URI recorded on the run.

    Serialisation is the caller's choice (LightGBM and XGBoost both emit their own portable format,
    which is preferable to pickling an estimator whose class may move between releases).
    """
    path = artifact_path(store, model_version)
    parent = path.rsplit("/", 1)[0]
    store.fs.create_dir(parent, recursive=True)
    with store.fs.open_output_stream(path) as sink:
        sink.write(payload)
    return f"{store.scheme}{path}"


def load_artifact(store: Any, model_version: str) -> bytes:
    """Read back an artifact by ``model_version`` — the reload half of AC 7."""
    with store.fs.open_input_stream(artifact_path(store, model_version)) as src:
        return bytes(src.readall())


def record_run(session: Session, run: TrainingRun, *, artifact_uri: str | None = None) -> None:
    """Upsert ``run`` into ``ml_training_runs`` (global table, privileged session)."""
    session.execute(
        _UPSERT_RUN_SQL,
        {
            "model_version": run.model_version,
            "model_name": run.model_name,
            "label_column": run.label_column,
            "seed": run.seed,
            "n_features": len(run.feature_names),
            "data_start": run.data_window[0],
            "data_end": run.data_window[1],
            "n_folds": run.split_params.get("n_folds", 0),
            "horizon": run.split_params.get("horizon", 0),
            "embargo": run.split_params.get("embargo", 0),
            "metrics": json.dumps(_json_safe(run.metrics)),
            "folds": json.dumps(_json_safe([f.as_dict() for f in run.folds])),
            "artifact_uri": artifact_uri,
        },
    )


def run_by_version(session: Session, model_version: str) -> dict[str, Any] | None:
    row = session.execute(_RUN_BY_VERSION_SQL, {"model_version": model_version}).mappings().first()
    return dict(row) if row is not None else None


def recent_runs(session: Session, *, limit: int = 20) -> list[dict[str, Any]]:
    rows = session.execute(_RECENT_RUNS_SQL, {"limit": limit}).mappings().all()
    return [dict(r) for r in rows]


__all__ = [
    "artifact_path",
    "load_artifact",
    "record_run",
    "recent_runs",
    "run_by_version",
    "save_artifact",
]
