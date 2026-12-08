from datetime import datetime, timedelta, timezone

import pytest

from src.experiments.execution_progress import ProgressTask, estimate_execution_progress

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _at(seconds):
    return START + timedelta(seconds=seconds)


def test_blocked_tasks_are_processed_but_not_completed_or_timing_samples():
    progress = estimate_execution_progress(
        [
            ProgressTask("blocked", "blocked", started_at=START, finished_at=_at(1)),
            ProgressTask("pending", "pending"),
        ],
        now=_at(10),
    )
    assert progress["processed_tasks"] == progress["blocked_tasks"] == 1
    assert progress["completed_tasks"] == progress["timing_samples"] == 0
    assert progress["progress_percent"] == 50
    assert progress["remaining_tasks"] == 1
    assert progress["eta_seconds"] is None
    assert progress["eta_basis"] == "insufficient_completed_executions"


@pytest.mark.parametrize("parallelism,expected_eta", [(1, 280), (2, 180)])
def test_eta_accounts_for_running_elapsed_time_and_parallel_slots(parallelism, expected_eta):
    progress = estimate_execution_progress(
        [
            ProgressTask("done", "completed", started_at=START, finished_at=_at(100)),
            ProgressTask("active", "running", stage="verification", started_at=_at(100)),
            ProgressTask("pending1", "pending"),
            ProgressTask("pending2", "pending"),
        ],
        now=_at(120),
        parallelism=parallelism,
    )
    assert progress["eta_seconds"] == expected_eta
    assert progress["estimated_completion_at"] == _at(120 + expected_eta).isoformat()
    assert progress["current_tasks"] == [
        {"task_id": "active", "stage": "verification", "elapsed_seconds": 20}
    ]
    assert progress["elapsed_seconds"] == 120


def test_overrunning_execution_does_not_report_zero_remaining_time():
    progress = estimate_execution_progress(
        [
            ProgressTask("done", "completed", started_at=START, finished_at=_at(100)),
            ProgressTask("active", "running", started_at=_at(100)),
        ],
        now=_at(201),
    )
    assert progress["remaining_tasks"] == 1
    assert progress["eta_seconds"] is None
    assert progress["estimated_completion_at"] is None
    assert progress["eta_basis"] == "running_execution_exceeded_observed_mean"


def test_finished_progress_stops_elapsed_clock_and_keeps_failures_distinct():
    progress = estimate_execution_progress(
        [
            ProgressTask("done", "completed", started_at=START, finished_at=_at(100)),
            ProgressTask("failed", "failed", started_at=_at(100), finished_at=_at(110)),
        ],
        now=_at(10000),
    )
    assert progress["elapsed_seconds"] == 110
    assert progress["completed_tasks"] == progress["failed_tasks"] == 1
    assert progress["timing_samples"] == 1
    assert progress["progress_percent"] == 100
    assert progress["eta_seconds"] == 0


def test_historical_samples_are_labelled_and_paused_queue_has_no_finish_timestamp():
    progress = estimate_execution_progress(
        [ProgressTask("one", "pending"), ProgressTask("two", "pending")],
        historical_durations=[90, 110],
        now=START,
    )
    assert progress["eta_seconds"] == 200
    assert progress["eta_basis"] == "historical_executions"
    assert progress["estimated_completion_at"] is None


def test_invalid_timing_does_not_generate_a_success_shaped_estimate():
    with pytest.raises(ValueError, match="valid start time"):
        estimate_execution_progress(
            [ProgressTask("bad", "completed", started_at=_at(10), finished_at=START)],
            now=_at(20),
        )
