import json
import sys
import threading
from pathlib import Path

import pytest

from src.service import evidence_io


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_locked_checkpoint_retries_without_losing_new_payload(tmp_path, monkeypatch, caplog, winerror):
    target = tmp_path / "checkpoint.json"
    target.write_text('{"snapshot": "old"}', encoding="utf-8")
    replace = Path.replace
    calls = []

    def temporarily_locked(source, destination):
        calls.append(destination)
        if len(calls) == 1:
            error = PermissionError("Checkpoint is open.")
            error.winerror = winerror
            raise error
        return replace(source, destination)

    monkeypatch.setattr(Path, "replace", temporarily_locked)
    monkeypatch.setattr(evidence_io.time, "sleep", lambda _: None)
    evidence_io.write_json_atomic(target, {"snapshot": "new"})
    assert len(calls) == 2
    assert json.loads(target.read_text()) == {"snapshot": "new"}
    assert list(tmp_path.iterdir()) == [target]
    assert "temporarily locked" in caplog.text


@pytest.mark.parametrize("winerror,attempts", [(5, 8), (32, 8), (33, 8), (None, 1)])
def test_persistent_lock_fails_closed_and_retains_complete_evidence(
    tmp_path, monkeypatch, caplog, winerror, attempts,
):
    target = tmp_path / "checkpoint.json"
    old = '{"snapshot": "old"}'
    target.write_text(old, encoding="utf-8")
    calls = []

    def locked(source, destination):
        calls.append(destination)
        error = PermissionError("Cannot publish checkpoint.")
        error.winerror = winerror
        raise error

    monkeypatch.setattr(Path, "replace", locked)
    monkeypatch.setattr(evidence_io.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        evidence_io.write_json_atomic(target, {"snapshot": "new"})
    assert len(calls) == attempts
    assert target.read_text() == old
    pending = list(tmp_path.glob("*.pending.json"))
    if winerror is None:
        assert not pending
    else:
        assert len(pending) == 1
        assert json.loads(pending[0].read_text()) == {"snapshot": "new"}
        assert "published checkpoint is stale" in caplog.text


def test_invalid_serialization_does_not_replace_checkpoint_or_retain_partial_json(tmp_path):
    target = tmp_path / "checkpoint.json"
    target.write_text('{"snapshot": "old"}', encoding="utf-8")
    with pytest.raises(ValueError):
        evidence_io.write_json_atomic(target, {"snapshot": float("nan")})
    assert json.loads(target.read_text()) == {"snapshot": "old"}
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows open-file sharing semantics.")
def test_native_windows_reader_lock_recovers_after_reader_closes(tmp_path, monkeypatch):
    target = tmp_path / "checkpoint.json"
    evidence_io.write_json_atomic(target, {"snapshot": "old"})
    reader = target.open(encoding="utf-8")
    replace = Path.replace
    release = None

    def replace_with_native_lock(source, destination):
        nonlocal release
        try:
            return replace(source, destination)
        except PermissionError:
            if release is None:
                release = threading.Timer(0.05, reader.close)
                release.start()
            raise

    monkeypatch.setattr(Path, "replace", replace_with_native_lock)
    try:
        evidence_io.write_json_atomic(target, {"snapshot": "new"})
    finally:
        if release is not None:
            release.join()
        reader.close()
    assert release is not None
    assert json.loads(target.read_text()) == {"snapshot": "new"}
    assert list(tmp_path.iterdir()) == [target]
