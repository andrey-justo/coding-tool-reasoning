from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from src.evaluation.metrics.structural import canonical_hash
from src.models.swe_config import SweMcpConfig

_REPAIR_FIELDS = {
    "mode": "repair_mode",
    "concurrency": "repair_concurrency",
    "max_seconds": "repair_agent_max_seconds",
    "max_build_attempts": "max_build_repair_attempts",
}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inspect_archive(report_path: Path) -> dict[str, Any]:
    report = json.loads(report_path.read_bytes())
    settings = report["run_config"]
    repair = settings.get("auto_repair")
    gate = settings["metrics"].get("verification_gate")
    result: dict[str, Any] = {
        "report": str(report_path.resolve()),
        "report_sha256": _digest(report_path),
        "issue": report["issue"]["url"],
        "model": settings["llm"]["model"],
        "base_commit": report["subject"]["base_ref"],
        "recorded_repair": repair,
        "recorded_verification": gate,
        "recovered_repair_arguments": {},
        "workflow_timeout_seconds": None,
        "baseline_timeout_seconds": None,
        "runtime_identity": "unavailable",
        "blockers": [],
        "limitations": [
            "Current harness and provider behavior are not proven identical to the historical execution.",
            "Model seed/temperature are not controlled by the Copilot SDK.",
        ],
    }
    if isinstance(repair, dict) and repair.get("controller") == "llm":
        for field, argument in _REPAIR_FIELDS.items():
            if field in repair:
                result["recovered_repair_arguments"][argument] = repair[field]
            else:
                result["blockers"].append(f"Missing archived repair control: {field}.")
    elif repair:
        result["blockers"].append(
            "Archived repair strategy is not the current LLM controller; do not translate it implicitly."
        )
    else:
        result["blockers"].append("Archived repair controls are missing.")
    if not gate or not isinstance(gate.get("timeout_seconds"), int):
        result["blockers"].append(
            "Archived per-command verification timeout is missing."
        )

    experiment_path = report_path.parent / "experiment.yaml"
    summary_path = report_path.parent.parent / "summary.json"
    summary = json.loads(summary_path.read_bytes()) if summary_path.is_file() else {}
    matches = [
        row
        for row in summary.get("records", [])
        if row.get("task") == report_path.parent.name
    ]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous archived supervisor record: {report_path}")
    record = matches[0] if matches else {}
    controls = summary.get("controls", {})
    workflow_timeout = controls.get("inference_run_timeout_seconds")
    baseline_timeout = controls.get("baseline_process_timeout_seconds")
    for key, value in (
        ("workflow_timeout_seconds", workflow_timeout),
        ("baseline_timeout_seconds", baseline_timeout),
    ):
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            result[key] = value
    if summary_path.is_file():
        result["supervisor_summary"] = str(summary_path.resolve())
        result["supervisor_summary_sha256"] = _digest(summary_path)
    if result["workflow_timeout_seconds"] is None:
        result["blockers"].append(
            "Whole-workflow timeout is not recorded in the archived supervisor controls; elapsed duration is not a timeout setting."
        )
    if result["baseline_timeout_seconds"] is None:
        result["blockers"].append(
            "Baseline-process timeout is not recorded in the archived supervisor controls."
        )
    if (
        workflow_timeout
        and isinstance(repair, dict)
        and repair.get("max_seconds", 0) >= workflow_timeout
    ):
        result["blockers"].append(
            "Whole-workflow limit leaves no time outside the archived repair budget."
        )

    if not experiment_path.is_file():
        result["blockers"].append(
            "Archived invocation/runtime snapshot is missing; no current-runtime substitution."
        )
        return result
    if (
        record.get("configuration_sha256")
        and _digest(experiment_path) != record["configuration_sha256"]
    ):
        raise ValueError(f"Archived invocation bytes changed: {experiment_path}")
    args = yaml.safe_load(experiment_path.read_bytes())["args"]
    runtime_path = Path(args["swe_config"])
    result.update(
        invocation=str(experiment_path.resolve()),
        invocation_sha256=_digest(experiment_path),
        arguments=args,
        runtime=str(runtime_path.resolve()),
    )
    if not runtime_path.is_file():
        result["blockers"].append("Archived runtime file no longer exists.")
        return result
    if (
        record.get("runtime_sha256")
        and _digest(runtime_path) != record["runtime_sha256"]
    ):
        raise ValueError(f"Archived runtime bytes changed: {runtime_path}")
    runtime = SweMcpConfig.model_validate(yaml.safe_load(runtime_path.read_bytes()))
    current = runtime.model_dump(mode="json")
    expected = (settings.get("swe_runtime") or {}).get("sha256")
    result.update(
        runtime_sha256=_digest(runtime_path),
        recorded_runtime_canonical_sha256=expected,
        current_schema_runtime_canonical_sha256=canonical_hash(current),
    )
    if expected and canonical_hash(current) == expected:
        result["runtime_identity"] = "canonical_match"
    else:
        without_policy = deepcopy(current)
        without_policy["verification"].pop("build_recovery_policy", None)
        if expected and canonical_hash(without_policy) == expected:
            result["runtime_identity"] = "archived_schema_without_build_recovery_policy"
            result["blockers"].append(
                "Current schema introduces verification.build_recovery_policy; an explicit compatibility decision is required."
            )
        else:
            result["runtime_identity"] = "unverified"
            result["blockers"].append(
                "Runtime cannot reproduce the archived canonical fingerprint."
            )
    for argument, expected_value in result["recovered_repair_arguments"].items():
        observed = args.get(argument)
        observed = (
            getattr(runtime.execution, argument) if observed is None else observed
        )
        if observed != expected_value:
            result["blockers"].append(
                f"Archived runtime/invocation conflicts with report repair control: {argument}."
            )
    if isinstance(gate, dict) and args.get("verification_timeout_seconds") != gate.get(
        "timeout_seconds"
    ):
        result["blockers"].append(
            "Archived invocation conflicts with report verification timeout."
        )
    return result


def _relocate(value: Any, replacements: list[tuple[str, str]]) -> Any:
    if isinstance(value, dict):
        return {key: _relocate(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_relocate(item, replacements) for item in value]
    if isinstance(value, str):
        for old, new in replacements:
            if value == old:
                return new
            for separator in ("\\", "/"):
                if value.startswith(old + separator):
                    return new + value[len(old) :]
    return value


def prepare_reconciliation(
    matrix_path: Path,
    output: Path,
    *,
    workspace: Path,
    model_config: Path,
) -> dict[str, Any]:
    if output.exists():
        raise FileExistsError(f"Use a new reconciliation output: {output}")
    if output.is_relative_to(workspace / "reports"):
        raise ValueError("Reconciliation output must not be inside historical reports.")
    matrix = json.loads(matrix_path.read_bytes())
    if not model_config.is_file():
        raise FileNotFoundError(model_config)
    records = []
    for slot, case in enumerate(matrix["cases"], 1):
        source = Path(case["report"])
        source = source if source.is_absolute() else workspace / source
        if _digest(source) != case["report_sha256"]:
            raise ValueError(f"Frozen report fingerprint mismatch: {source}")
        row = inspect_archive(source)
        row["slot"] = slot
        records.append(row)
    output.mkdir(parents=True)
    for row in records:
        if "arguments" in row and row.get("runtime_sha256"):
            directory = output / f"{row['slot']:02d}"
            directory.mkdir()
            old_args = row.pop("arguments")
            worktree = workspace / "out" / "wt" / output.name / f"{row['slot']:02d}"
            replacements = [
                (str(Path(row["report"]).parent), str(directory)),
                (str(Path(row["runtime"]).parent), str(directory)),
                (old_args["repo_path"], str(worktree)),
            ]
            raw_runtime = yaml.safe_load(Path(row["runtime"]).read_bytes())
            relocated_runtime = _relocate(raw_runtime, replacements)
            runtime_path = directory / "runtime.yaml"
            with runtime_path.open("x", encoding="utf-8") as stream:
                yaml.safe_dump(relocated_runtime, stream, sort_keys=False)
            arguments = _relocate(deepcopy(old_args), replacements)
            arguments.update(
                repo_path=str(worktree),
                swe_config=str(runtime_path),
                measurement_mode="capture",
                readability_model_config=str(model_config.resolve()),
                execution_id=f"{output.name}-{row['slot']:02d}",
            )
            for suffix in ("json", "md", "csv", "log"):
                arguments[f"out_{suffix}"] = str(directory / f"report.{suffix}")
            if arguments.get("metrics_llm_debug_dir"):
                arguments["metrics_llm_debug_dir"] = str(directory / "llm-debug")
            arguments.pop("clean_output", None)
            changes = {
                key: {"before": old_args.get(key), "after": arguments.get(key)}
                for key in old_args.keys() | arguments.keys()
                if old_args.get(key) != arguments.get(key)
            }
            invocation_path = directory / "experiment.yaml"
            with invocation_path.open("x", encoding="utf-8") as stream:
                yaml.safe_dump(
                    {"command": "issue-experiment", "args": arguments},
                    stream,
                    sort_keys=False,
                )
            row.update(
                candidate_invocation=str(invocation_path),
                candidate_invocation_sha256=_digest(invocation_path),
                candidate_runtime_sha256=_digest(runtime_path),
                argument_changes=changes,
                candidate_warning="Preparation only; blockers must be resolved and source/runtime identities rechecked before execution.",
            )
        row["status"] = "blocked" if row["blockers"] else "settings_reconciled"
    result = {
        "mode": "archived-settings-reconciliation-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "matrix": str(matrix_path),
        "matrix_sha256": _digest(matrix_path),
        "model_config": str(model_config),
        "model_config_sha256": _digest(model_config),
        "inference_launched": False,
        "counts": {
            "reports": len(records),
            "settings_reconciled": sum(
                row["status"] == "settings_reconciled" for row in records
            ),
            "blocked": sum(row["status"] == "blocked" for row in records),
            "runtime_identity": dict(
                Counter(row["runtime_identity"] for row in records)
            ),
        },
        "policy": [
            "Per-run archived values only; never use one successful run's controls for the rest of the corpus.",
            "No inferred replacement for missing runtime, obsolete repair controller or outer timeout.",
            "New configurations change only source capture, readability-model selection and isolated artifact/worktree paths.",
            "Runtime paths are relocated without forcing build-recovery or semantic-review policies.",
            "No subprocess, model call, network access or experiment execution is performed by this command.",
            "Reconciled settings do not prove historical code/templates/provider equivalence; do not label exact replication.",
        ],
        "records": records,
    }
    with (output / "reconciliation.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    with (output / "reconciliation.csv").open(
        "x", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "slot",
                "report",
                "model",
                "runtime_identity",
                "workflow_timeout_seconds",
                "baseline_timeout_seconds",
                "status",
                "blockers",
            ],
        )
        writer.writeheader()
        for row in records:
            writer.writerow(
                {
                    key: "; ".join(row["blockers"])
                    if key == "blockers"
                    else row.get(key)
                    for key in writer.fieldnames
                }
            )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile archived controls without inference or implicit default substitution."
    )
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--readability-model-config", type=Path, required=True)
    args = parser.parse_args(argv)
    result = prepare_reconciliation(
        args.matrix.resolve(),
        args.output.resolve(),
        workspace=args.workspace.resolve(),
        model_config=args.readability_model_config.resolve(),
    )
    print(json.dumps(result["counts"], indent=2))
    return 2 if result["counts"]["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
