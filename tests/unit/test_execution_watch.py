import io
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.experiments import execution_watch as watch
from src.experiments.execution_progress import ProgressTask, estimate_execution_progress

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _snapshot(*, finished=False):
    tasks = [
        ProgressTask("blocked", "blocked", started_at=START, finished_at=START),
        ProgressTask(
            "active", "completed" if finished else "running",
            stage="verification", started_at=START,
            finished_at=START + timedelta(seconds=10) if finished else None,
        ),
    ]
    return {
        "status": "finished" if finished else "running",
        "progress": estimate_execution_progress(tasks, now=START + timedelta(seconds=10)),
        "records": [
            {
                "task": "blocked", "status": "blocked-preparation",
                "progress_status": "blocked", "stage": "preparation",
                "preparation_blocker": "MSMQ not available.",
            },
            {
                "task": "active", "status": "queued", "progress_status": "running",
                "stage": "verification", "model_verdict": "acceptable",
                "testability_gate": {"build_status": "pass", "test_status": "fail"},
            },
        ],
    }


def test_report_distinguishes_blockers_gates_and_judgement(tmp_path):
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(_snapshot()), encoding="utf-8")
    report = watch.render_watch_report(watch._load_snapshot(path), now=START + timedelta(seconds=110))
    assert "Assessed: 1/2 (50%)" in report
    assert "Workflows completed: 0; failed: 0; blocked: 1" in report
    assert "stale progress heartbeat" in report
    assert "Remaining estimate: unavailable (insufficient_completed_executions" in report
    assert "| active | verification | pass | fail | acceptable |" in report
    assert "MSMQ not available." in report
    assert "do not imply successful patches" in report


def test_watch_reports_on_interval_and_stops_after_final_report(tmp_path, monkeypatch):
    source = tmp_path / "summary.json"
    report_path = tmp_path / "reports" / "watch.md"
    clock = [0.0]
    sleeps = []

    def read(_):
        return _snapshot(finished=clock[0] >= 75)

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(watch, "_read_json", read)
    monkeypatch.setattr(watch.time, "sleep", sleep)
    output = io.StringIO()
    watch.watch_execution(source, interval_minutes=1, report_path=report_path, output=output)
    assert output.getvalue().count("# Execution watch report") == 3
    assert clock[0] == 120
    assert sleeps == [60, 60]
    assert "State: finished" in report_path.read_text(encoding="utf-8")
    assert "assessed +1, completed +1" in output.getvalue()


def test_once_accepts_progress_only_and_preserves_input(tmp_path):
    path = tmp_path / "progress.json"
    content = json.dumps(_snapshot()["progress"])
    path.write_text(content, encoding="utf-8")
    output = io.StringIO()
    watch.watch_execution(path, once=True, output=output)
    assert "Detailed task outcomes are not present" in output.getvalue()
    assert path.read_text(encoding="utf-8") == content


def test_snapshot_reader_closes_before_parsing(tmp_path, monkeypatch):
    path = tmp_path / "progress.json"
    path.write_text('{"generation": 1}', encoding="utf-8")
    replacement = tmp_path / "next.json"
    replacement.write_text('{"generation": 2}', encoding="utf-8")
    original = json.loads

    def replace_before_parsing(content):
        replacement.replace(path)
        return original(content)

    if watch.os.name != "nt":
        pytest.skip("Windows-specific snapshot handle lifetime")
    monkeypatch.setattr(watch.json, "loads", replace_before_parsing)
    assert watch._read_json(path) == {"generation": 1}
    monkeypatch.setattr(watch.json, "loads", original)
    assert json.loads(path.read_text(encoding="utf-8")) == {"generation": 2}


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf")])
def test_invalid_intervals_fail_before_reading_input(tmp_path, interval):
    with pytest.raises(ValueError, match="finite positive"):
        watch.watch_execution(tmp_path / "missing.json", interval_minutes=interval)


def test_cli_surfaces_missing_and_invalid_snapshots(tmp_path, capsys):
    path = tmp_path / "snapshot.json"
    assert watch.main(["--source", str(path), "--once"]) == 1
    path.write_text('{"progress": {}}', encoding="utf-8")
    assert watch.main(["--source", str(path), "--once"]) == 1
    assert capsys.readouterr().err.count("Execution watch failed:") == 2


def test_report_cannot_overwrite_input_and_counts_must_be_consistent(tmp_path):
    path = tmp_path / "snapshot.json"
    raw = _snapshot()
    raw["progress"]["processed_tasks"] = 2
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="separate .md"):
        watch.watch_execution(path, report_path=path, once=True)
    with pytest.raises(ValueError, match="inconsistent progress counts"):
        watch.watch_execution(path, once=True)
