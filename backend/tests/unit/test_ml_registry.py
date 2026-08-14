"""Artifact round-trip guards for the model registry (QV-088 AC 7).

These were missing when QV-088 merged. The completion notes claimed AC 7 ("artifacts versioned in
the object store, reloadable by ``model_version``") on the strength of a one-off check run by hand,
which is not a guard — nothing stopped the next change from breaking the path silently.

Uses a temporary-directory ``ObjectStore`` rather than ``get_object_store``, so the test never
writes into the developer's real lake root.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pyarrow", reason="artifact I/O needs the optional [lake] extra")

from pyarrow.fs import LocalFileSystem  # noqa: E402

from quantvista.core.objectstore import ObjectStore  # noqa: E402
from quantvista.ml.registry import artifact_path, load_artifact, save_artifact  # noqa: E402


@pytest.fixture
def store(tmp_path: Path) -> ObjectStore:
    return ObjectStore(fs=LocalFileSystem(), base=str(tmp_path), scheme="")


class TestArtifactRoundTrip:
    def test_saved_bytes_come_back_identical(self, store: ObjectStore) -> None:
        payload = b"\x00\x01binary-model-bytes\xff"
        save_artifact(store, "abc123", payload)
        assert load_artifact(store, "abc123") == payload

    def test_returned_uri_points_at_the_written_file(self, store: ObjectStore) -> None:
        uri = save_artifact(store, "abc123", b"x")
        assert uri.endswith("/ml/models/abc123/model.bin")
        assert Path(artifact_path(store, "abc123")).exists()

    def test_artifacts_are_addressed_by_model_version(self, store: ObjectStore) -> None:
        """Two versions must not collide — the registry's whole traceability claim rests on this."""
        save_artifact(store, "version_a", b"AAA")
        save_artifact(store, "version_b", b"BBB")
        assert load_artifact(store, "version_a") == b"AAA"
        assert load_artifact(store, "version_b") == b"BBB"

    def test_rewriting_a_version_replaces_it(self, store: ObjectStore) -> None:
        """model_version is deterministic, so a re-run rewrites rather than appends."""
        save_artifact(store, "abc123", b"first")
        save_artifact(store, "abc123", b"second")
        assert load_artifact(store, "abc123") == b"second"

    def test_creates_the_directory_tree_on_first_write(self, tmp_path: Path) -> None:
        """A fresh store has no ml/models/ path; save must not require it to pre-exist."""
        fresh = ObjectStore(fs=LocalFileSystem(), base=str(tmp_path / "never-created"), scheme="")
        save_artifact(fresh, "v1", b"payload")
        assert load_artifact(fresh, "v1") == b"payload"

    def test_loading_an_unknown_version_raises(self, store: ObjectStore) -> None:
        """Must fail loudly — a silent empty artifact would be served as a working model."""
        with pytest.raises(Exception):  # noqa: B017 -- pyarrow raises FileNotFoundError/OSError
            load_artifact(store, "no-such-version")
