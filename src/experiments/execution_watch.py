from __future__ import annotations

import argparse
import ctypes
import importlib
import json
import math
import os
import sys
import time
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from src.experiments.campaign_runner import _atomic_write


class _CurrentTask(BaseModel):
    task_id: str
    stage: str
    elapsed_seconds: float | None = Field(default=None, ge=0)


class _Progress(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    updated_at: AwareDatetime
    total_tasks: int = Field(ge=0)
    processed_tasks: int = Field(ge=0)
    completed_tasks: int = Field(ge=0)
    failed_tasks: int = Field(ge=0)
    blocked_tasks: int = Field(ge=0)
    interrupted_tasks: int = Field(ge=0)
    running_tasks: int = Field(ge=0)
    pending_tasks: int = Field(ge=0)
    remaining_tasks: int = Field(ge=0)
    progress_percent: float = Field(ge=0, le=100)
    elapsed_seconds: float = Field(ge=0)
    eta_seconds: float | None = Field(ge=0)
    estimated_completion_at: AwareDatetime | None
    eta_basis: str
    timing_samples: int = Field(ge=0)
    eta_assumptions: str
    current_tasks: list[_CurrentTask]


class _Gate(BaseModel):
    build_status: str | None = None
    test_status: str | None = None


class _TaskRecord(BaseModel):
    task: str
    status: str
    stage: str
    progress_status: str
    model_verdict: str | None = None
    copilot_calls_completed: int | None = Field(default=None, ge=0)
    testability_gate: _Gate | None = None
    error: str | None = None
    preparation_blocker: str | None = None


class _Snapshot(BaseModel):
    progress: _Progress
    status: str | None = None
    scope: str | None = None
    records: list[_TaskRecord] = Field(default_factory=list)


def _read_json(path: Path) -> object:
    if os.name != "nt":
        with path.open(encoding="utf-8-sig") as stream:
            return json.load(stream)

    msvcrt = importlib.import_module("msvcrt")

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    # Request delete sharing and close the snapshot before parsing it.
    handle = create_file(str(path.resolve()), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(descriptor, encoding="utf-8-sig") as stream:
        content = stream.read()
    return json.loads(content)


def _load_snapshot(path: Path) -> _Snapshot:
    raw = _read_json(path)
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a JSON object")
    if "progress" not in raw:
        raw = {"progress": raw, "scope": raw.get("scope")}
    snapshot = _Snapshot.model_validate(raw)
    progress = snapshot.progress
    if (
        progress.total_tasks != progress.processed_tasks + progress.remaining_tasks
        or progress.remaining_tasks != progress.pending_tasks + progress.running_tasks
        or progress.processed_tasks != sum((
            progress.completed_tasks, progress.failed_tasks,
            progress.blocked_tasks, progress.interrupted_tasks,
        ))
    ):
        raise ValueError(f"{path}: inconsistent progress counts")
    return snapshot


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02}m {seconds:02}s"


def _cell(value: str | int | None) -> str:
    return str(value if value is not None else "-").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def render_watch_report(
    snapshot: _Snapshot,
    *,
    previous: _Snapshot | None = None,
    now: datetime | None = None,
) -> str:
    now = now or datetime.now(timezone.utc)
    p = snapshot.progress
    age = (now - p.updated_at).total_seconds()
    state = snapshot.status or (
        "finished" if not p.remaining_tasks else "active" if p.running_tasks else "idle"
    )
    lines = [
        "# Execution watch report", "",
        f"Reported: {now.isoformat()}",
        f"State: {state}",
        f"Snapshot: {p.updated_at.isoformat()} (age {max(0, round(age))}s)",
    ]
    if snapshot.scope:
        lines.append(f"Scope: {snapshot.scope}")
    if age < -5:
        lines.append("WARNING: snapshot timestamp is in the future; check clock alignment.")
    if age > 90 and (p.running_tasks or snapshot.status == "running"):
        lines.append("WARNING: stale progress heartbeat; execution health needs checking.")
    lines.extend([
        "", "## Progress", "",
        f"- Assessed: {p.processed_tasks}/{p.total_tasks} ({p.progress_percent:g}%).",
        f"- Workflows completed: {p.completed_tasks}; failed: {p.failed_tasks}; "
        f"blocked: {p.blocked_tasks}; interrupted: {p.interrupted_tasks}.",
        f"- Running: {p.running_tasks}; pending: {p.pending_tasks}.",
        f"- Elapsed: {_duration(p.elapsed_seconds)}.",
        f"- Remaining estimate: {_duration(p.eta_seconds) if p.eta_seconds is not None else 'unavailable'} "
        f"({p.eta_basis}; {p.timing_samples} timing samples).",
        f"- Estimated finish: {p.estimated_completion_at.isoformat() if p.estimated_completion_at else 'unavailable'}.",
    ])
    if previous:
        before = previous.progress
        deltas = (
            p.processed_tasks - before.processed_tasks,
            p.completed_tasks - before.completed_tasks,
            p.failed_tasks - before.failed_tasks,
            p.blocked_tasks - before.blocked_tasks,
        )
        lines.append(
            "- Since previous report: assessed {:+d}, completed {:+d}, "
            "failed {:+d}, blocked {:+d}.".format(*deltas)
        )
        if any(value < 0 for value in deltas):
            lines.append("WARNING: counts decreased; the execution may have restarted.")
    lines.extend(["", "## Current tasks", ""])
    lines.extend(
        f"- {_cell(task.task_id)}: {_cell(task.stage)} "
        f"(task elapsed {_duration(task.elapsed_seconds) if task.elapsed_seconds is not None else 'unavailable'})."
        for task in p.current_tasks
    )
    if not p.current_tasks:
        lines.append("- None.")
    if snapshot.records:
        lines.extend([
            "", "## Task outcomes", "",
            "| Task | Execution / stage | Generated build | Generated tests | Model judgement | Recorded SDK calls |",
            "|---|---|---|---|---|---|",
        ])
        for record in snapshot.records:
            gate = record.testability_gate or _Gate()
            status = record.stage if record.progress_status == "running" else record.status
            calls = (
                "incomplete"
                if record.status == "orchestration-failed" or record.progress_status == "running"
                else record.copilot_calls_completed
            )
            lines.append("| " + " | ".join(_cell(value) for value in (
                record.task, status, gate.build_status, gate.test_status,
                record.model_verdict, calls,
            )) + " |")
        issues = [
            f"- {_cell(record.task)}: {_cell(record.error or record.preparation_blocker)}"
            for record in snapshot.records if record.error or record.preparation_blocker
        ]
        if issues:
            lines.extend(["", "## Blockers and errors", "", *issues])
    else:
        lines.extend(["", "Detailed task outcomes are not present in this snapshot."])
    lines.extend([
        "", "## Interpretation", "",
        "Completed workflows and 100% assessed do not imply successful patches. "
        "Build/test gates describe the configured verification scope; model judgement "
        "is not independent correctness evidence. SDK counts can be incomplete after "
        "an orchestration failure.",
        f"ETA assumptions: {p.eta_assumptions}", "",
    ])
    return "\n".join(lines)


def watch_execution(
    source: Path,
    *,
    interval_minutes: float = 5,
    report_path: Path | None = None,
    once: bool = False,
    output: TextIO | None = None,
) -> None:
    if not math.isfinite(interval_minutes) or interval_minutes <= 0:
        raise ValueError("Watch interval must be a finite positive number of minutes.")
    if report_path:
        if report_path.resolve() == source.resolve() or report_path.suffix.lower() != ".md":
            raise ValueError("Report must be a separate .md file, not the execution snapshot.")
        report_path.parent.mkdir(parents=True, exist_ok=True)
    output = output or sys.stdout
    previous = None
    while True:
        snapshot = _load_snapshot(source)
        terminal = (
            snapshot.status in {"finished", "interrupted", "invalidated-source-changed"}
            or (not snapshot.progress.remaining_tasks and snapshot.status != "running")
        )
        report = render_watch_report(snapshot, previous=previous)
        print(report, file=output, flush=True)
        if report_path:
            _atomic_write(report_path, report)
        previous = snapshot
        if once or terminal:
            return
        time.sleep(interval_minutes * 60)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only execution progress watch.")
    parser.add_argument("--source", required=True, type=Path, help="Progress JSON or aggregate summary JSON.")
    parser.add_argument("--interval-minutes", type=float, default=5, help="Report every X minutes (default: 5).")
    parser.add_argument("--report", type=Path, help="Atomically refresh this Markdown report.")
    parser.add_argument("--once", action="store_true", help="Report once and exit.")
    args = parser.parse_args(argv)
    try:
        watch_execution(
            args.source, interval_minutes=args.interval_minutes,
            report_path=args.report, once=args.once,
        )
    except KeyboardInterrupt:
        print("Watch stopped; execution was left running.", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(f"Execution watch failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
