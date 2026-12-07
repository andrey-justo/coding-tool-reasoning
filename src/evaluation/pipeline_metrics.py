"""Descriptive file-lifecycle measurements; not independent correctness labels."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from src.models.issue_planning import ImplementationStep
from src.models.localizer.models import LocalizerResult
from src.service.source_identity import source_hash


def trace_path(value: str) -> str:
    path = PurePosixPath(value.replace("\\", "/"))
    if (
        not path.parts
        or path.is_absolute()
        or PureWindowsPath(value).drive
        or ".." in path.parts
    ):
        raise ValueError(f"File trace requires a repository-relative path: {value}")
    return str(path)


def _sources(values: dict[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for path, source in values.items():
        canonical = trace_path(path)
        if canonical in result:
            raise ValueError(f"Duplicate canonical source in file trace: {canonical}")
        if not isinstance(source, str):
            raise ValueError(f"File trace source must be text: {canonical}")
        result[canonical] = source
    return result


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _text_bytes(value: Any) -> int | None:
    return len(value.encode("utf-8")) if isinstance(value, str) else None


def build_pipeline_metrics(
    *,
    localization: LocalizerResult,
    localized_files: list[str],
    baseline: dict[str, str],
    initial: dict[str, str] | None,
    final: dict[str, str],
    baseline_status: dict[str, str],
    plan: dict[str, Any],
    apply_results: dict[str, dict[str, Any]],
    repair_rounds: list[dict[str, Any]],
    verification: dict[str, Any],
    historical_files: list[str] | None,
    historical_status: str,
    stage_seconds: dict[str, float | None],
    planning_input_files: list[str],
    planning_input_bytes: int,
    issue_prompt: str,
    context_payload_bytes: int | None,
    apply_seconds: dict[str, float] | None = None,
) -> dict[str, Any]:
    baseline = _sources(baseline)
    initial = _sources(initial) if initial is not None else None
    final = _sources(final)
    localized = {trace_path(path) for path in localized_files}
    status = {trace_path(path): value for path, value in baseline_status.items()}
    raw_steps = plan.get("implementation_plan")
    if raw_steps is not None and not isinstance(raw_steps, list):
        raise ValueError("Implementation plan must be a list for file tracing.")
    steps = [ImplementationStep.model_validate(step) for step in raw_steps or []]
    planned: dict[str, list[ImplementationStep]] = {}
    for step in steps:
        planned.setdefault(trace_path(step.target_file), []).append(step)
    planning_available = bool(steps)
    applies = {trace_path(path): value for path, value in apply_results.items()}
    generation_seconds = {
        trace_path(path): value for path, value in (apply_seconds or {}).items()
    }
    historical = (
        {trace_path(path) for path in historical_files}
        if historical_files is not None
        else None
    )
    ranking = {
        trace_path(str(detail["path"])): (rank, detail)
        for rank, detail in enumerate(localization.details, start=1)
    }
    repairs: dict[str, list[dict[str, Any]]] = {}
    for round_payload in repair_rounds:
        for path in round_payload.get("repaired_files") or []:
            repairs.setdefault(trace_path(path), []).append(
                {
                    "attempt": round_payload.get("attempt"),
                    "action": (round_payload.get("agent_action") or {}).get("action"),
                    "candidate_accepted": round_payload.get("candidate_accepted"),
                    "snapshot_id": round_payload.get("snapshot_id"),
                }
            )
    universe = localized | set(planned) | set(applies) | set(final) | set(repairs)
    if initial is not None:
        universe |= set(initial)
    if historical is not None:
        universe |= historical
    files: list[dict[str, Any]] = []
    for path in sorted(universe):
        known_baseline = path in baseline and status.get(path) not in {
            "git_read_failed",
            "not_available",
        }
        initial_available = initial is not None and path in initial
        final_available = path in final
        rank, detail = ranking.get(path, (None, {}))
        before = baseline[path] if known_baseline else None
        generated = initial[path] if initial_available else None
        after = final[path] if final_available else None
        apply = applies.get(path, {})
        file_steps = planned.get(path, [])
        files.append(
            {
                "path": path,
                "localized": path in localized,
                "localizer_rank": rank,
                "localizer_score": detail.get("score"),
                "localizer_reasons": detail.get("reasons", []),
                "planned": path in planned if planning_available else None,
                "plan_step_ids": [step.step_id for step in file_steps],
                "requirement_ids": sorted(
                    {item for step in file_steps for item in step.requirement_ids}
                ),
                "plan_actions": sorted({step.action for step in file_steps}),
                "generation_attempted": path in applies,
                "generation_elapsed_seconds": generation_seconds.get(path),
                "generation_error": apply.get("error"),
                "apply_outcome": apply.get("apply_outcome"),
                "reported_generation_prompt_bytes": _text_bytes(apply.get("prompt")),
                "baseline_status": status.get(
                    path, "runner_input" if known_baseline else "not_available"
                ),
                "baseline_sha256": source_hash(before) if before is not None else None,
                "initial_sha256": source_hash(generated)
                if generated is not None
                else None,
                "final_sha256": source_hash(after) if after is not None else None,
                "initial_changed": status.get(path) == "absent_at_base"
                or generated != before
                if generated is not None and before is not None
                else None,
                "repair_events": repairs.get(path, []),
                "repair_changed": (
                    after != generated
                    if generated is not None and after is not None
                    else status.get(path) == "absent_at_base" or after != before
                    if path in repairs and after is not None and before is not None
                    else None
                ),
                "final_source_available": final_available,
                "final_changed": status.get(path) == "absent_at_base" or after != before
                if after is not None and before is not None
                else None,
                "historical_changed": path in historical
                if historical is not None
                else None,
                "correctness_status": "not_independently_assessed",
            }
        )
    changed = {file["path"] for file in files if file["final_changed"] is True}
    changed_unknown = sum(
        file["final_source_available"] and file["final_changed"] is None
        for file in files
    )
    summary = {
        "localized_files": len(localized),
        "planned_files": len(planned) if planning_available else None,
        "generation_attempted_files": len(applies),
        "final_changed_files": len(changed),
        "final_change_unknown_files": changed_unknown,
        "changed_outside_localizer": len(changed - localized),
        "changed_outside_plan": len(changed - set(planned))
        if planning_available
        else None,
        "changed_file_localizer_capture": _ratio(len(changed & localized), len(changed))
        if not changed_unknown
        else None,
        "changed_file_planner_capture": _ratio(
            len(changed & set(planned)), len(changed)
        )
        if planning_available and not changed_unknown
        else None,
        "historical_changed_files": len(historical) if historical is not None else None,
        "historical_file_localizer_overlap": _ratio(
            len(historical & localized), len(historical)
        )
        if historical is not None
        else None,
        "historical_file_planner_overlap": _ratio(
            len(historical & set(planned)), len(historical)
        )
        if historical is not None and planning_available
        else None,
    }
    return {
        "metric_version": "pipeline-file-trace-v1",
        "correctness_status": "not_independently_assessed",
        "historical_reference_status": historical_status,
        "historical_reference_note": "Historical modifications are not a complete relevant-file oracle.",
        "source_comparison_scope": "Runner source strings and known base absence, not byte-exact Git blobs.",
        "stage_seconds": stage_seconds,
        "localization": {
            "candidate_count": localization.candidate_count,
            "scoring_seconds": localization.elapsed_seconds,
            "scope_status": localization.scope_status,
            "scope_base_ref": localization.scope_base_ref,
            "strategies": [asdict(item) for item in localization.strategy_measurements],
        },
        "planning": {
            "structured_file_plan_available": planning_available,
            "step_count": len(steps) if planning_available else None,
            "input_files": list(planning_input_files),
            "baseline_source_text_bytes": planning_input_bytes,
            "issue_text_bytes": len(issue_prompt.encode("utf-8")),
            "reported_plan_prompt_bytes": _text_bytes(plan.get("llm_prompt")),
            "canonical_context_payload_bytes": context_payload_bytes,
            "model_token_usage": None,
            "token_usage_status": "not_exposed_by_current_mcp_contract",
        },
        "verification": {
            "scope": verification.get("verification_scope", "full")
            if verification.get("enabled", True)
            else "not_run",
            "build_status": (verification.get("testability_gate") or {}).get(
                "build_status"
            ),
            "test_status": (verification.get("testability_gate") or {}).get(
                "test_status"
            ),
            "attribution": "block_level_not_per_file_correctness",
        },
        "summary": summary,
        "files": files,
    }
