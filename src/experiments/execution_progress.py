from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import mean
from typing import Any, Sequence


@dataclass(frozen=True)
class ProgressTask:
    task_id: str
    status: str
    stage: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


def estimate_execution_progress(
    tasks: Sequence[ProgressTask],
    *,
    parallelism: int = 1,
    now: datetime | None = None,
    historical_durations: Sequence[float] = (),
) -> dict[str, Any]:
    """Estimate remaining work from completed executions, not blocked tasks."""
    now = now or datetime.now(timezone.utc)
    if parallelism < 1:
        raise ValueError("Progress parallelism must be positive.")
    if now.utcoffset() is None:
        raise ValueError("Progress timestamps must include a timezone.")
    if len({task.task_id for task in tasks}) != len(tasks):
        raise ValueError("Progress tasks must have unique IDs.")
    statuses = {"pending", "running", "completed", "failed", "blocked", "interrupted"}
    durations = []
    for task in tasks:
        if task.status not in statuses:
            raise ValueError(f"Unknown progress status: {task.status}")
        for timestamp in (task.started_at, task.finished_at):
            if timestamp is not None and (
                timestamp.utcoffset() is None or timestamp > now
            ):
                raise ValueError("Progress timestamps must be timezone-aware and not in the future.")
        if task.finished_at is not None:
            if task.started_at is None or task.finished_at < task.started_at:
                raise ValueError("Progress finish time requires a valid start time.")
            if task.status == "completed":
                duration = (task.finished_at - task.started_at).total_seconds()
                if duration > 0:
                    durations.append(duration)
    if any(not math.isfinite(value) or value <= 0 for value in historical_durations):
        raise ValueError("Historical progress durations must be finite and positive.")
    sample_source = "completed_executions"
    if not durations and historical_durations:
        durations = list(historical_durations)
        sample_source = "historical_executions"
    counts = Counter(task.status for task in tasks)
    running = [task for task in tasks if task.status == "running"]
    if len(running) > parallelism:
        raise ValueError("Running tasks exceed progress parallelism.")
    remaining = counts["pending"] + counts["running"]
    processed = len(tasks) - remaining
    starts = [task.started_at for task in tasks if task.started_at is not None]
    finishes = [task.finished_at for task in tasks if task.finished_at is not None]
    end = now if remaining else max(finishes, default=min(starts, default=now))
    elapsed = (end - min(starts, default=end)).total_seconds()
    average = mean(durations) if durations else None
    eta = None
    reason = "insufficient_completed_executions"
    if not remaining:
        eta = 0.0
        reason = "no_remaining_tasks"
    elif average is not None:
        if any(task.started_at is None for task in running):
            reason = "running_start_unavailable"
        elif any(
            (now - task.started_at).total_seconds() >= average
            for task in running if task.started_at is not None
        ):
            reason = "running_execution_exceeded_observed_mean"
        else:
            loads = [
                average - (now - task.started_at).total_seconds()
                for task in running if task.started_at is not None
            ] + [0.0] * (parallelism - len(running))
            for _ in range(counts["pending"]):
                slot = min(range(len(loads)), key=loads.__getitem__)
                loads[slot] += average
            eta = max(loads)
            reason = sample_source
    return {
        "updated_at": now.isoformat(),
        "total_tasks": len(tasks),
        "processed_tasks": processed,
        "completed_tasks": counts["completed"],
        "failed_tasks": counts["failed"],
        "blocked_tasks": counts["blocked"],
        "interrupted_tasks": counts["interrupted"],
        "running_tasks": counts["running"],
        "pending_tasks": counts["pending"],
        "remaining_tasks": remaining,
        "progress_percent": round(100 * processed / len(tasks), 1) if tasks else 100.0,
        "elapsed_seconds": round(elapsed, 1),
        "eta_seconds": round(eta, 1) if eta is not None else None,
        "estimated_completion_at": (now + timedelta(seconds=eta)).isoformat()
        if eta is not None and running else None,
        "eta_basis": reason,
        "timing_samples": len(durations),
        "mean_execution_seconds": round(average, 1) if average is not None else None,
        "eta_assumptions": "Comparable execution durations and available parallel slots; future retries and repository contention are excluded.",
        "current_tasks": [
            {
                "task_id": task.task_id,
                "stage": task.stage or "execution",
                "elapsed_seconds": round((now - task.started_at).total_seconds(), 1)
                if task.started_at is not None else None,
            }
            for task in running
        ],
    }
