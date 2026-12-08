from __future__ import annotations

import argparse
import hashlib
import json
import logging
import subprocess
import tokenize
from pathlib import Path
from typing import Any

from src.evaluation.metrics.source_metrics import (
    BuseWeimerModel,
)
from src.evaluation.metrics.source_scopes import (
    load_scope_policy,
    measure_source_files,
    production_sources,
    scope_changes,
    scope_deltas,
)
from src.evaluation.structural_analysis import StructuralAnalysisConfig
from src.experiments.issue_mcp_experiment import _evaluate_structural_block, _run_git
from src.experiments.project_sources import read_project_sources
from src.models.structural_metrics import MeasurementSnapshot

logger = logging.getLogger(__name__)


def replay_measurements(
    report_path: Path,
    config_path: Path | None = None,
    *,
    repo_path: Path | None = None,
    snapshot_path: Path | None = None,
    readability_model_config: Path | None = None,
    source_scope_config: Path | None = None,
    whole_project: bool = False,
    after_commit: str | None = None,
) -> dict[str, Any]:
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    if config_path is None and readability_model_config is None and source_scope_config is None:
        raise ValueError(
            "Request a structural analysis, source-scope or readability model configuration."
        )
    if whole_project and source_scope_config is None:
        raise ValueError("Whole-project replay requires an explicit --source-scope-config.")
    if after_commit and not whole_project:
        raise ValueError("--after-commit requires --whole-project.")
    policy = load_scope_policy(source_scope_config)
    config = (
        StructuralAnalysisConfig.model_validate_json(config_path.read_bytes())
        if config_path
        else None
    )
    model = (
        BuseWeimerModel.from_config(readability_model_config)
        if readability_model_config
        else None
    )
    logs: list[str] = []
    result: dict[str, Any] = {
        "mode": "metrics-only-replay-v1",
        "input_report": str(report_path.resolve()),
        "input_report_sha256": hashlib.sha256(report_bytes).hexdigest(),
        "issue": report["issue"],
        "verification": report.get("testability_gate"),
        "model_verdict": report.get("mcp", {})
        .get("judgement", {})
        .get("overall_verdict"),
        "logs": logs,
        "measurement_extent": "whole_project" if whole_project else "selected_files",
    }
    if policy:
        result["source_scope_policy_sha256"] = policy.sha256
    try:
        if snapshot_path is not None:
            snapshot_bytes = snapshot_path.read_bytes()
            snapshot = MeasurementSnapshot.model_validate_json(snapshot_bytes)
            result["input_snapshot"] = str(snapshot_path.resolve())
            result["input_snapshot_sha256"] = hashlib.sha256(snapshot_bytes).hexdigest()
        else:
            if not report.get("measurement_snapshot"):
                raise ValueError(
                    "No final source snapshot in this legacy report. Supply --snapshot "
                    "with independently recovered before/final sources and their hashes; "
                    "initial apply output or a historical PR is not the final candidate."
                )
            snapshot = MeasurementSnapshot.model_validate(
                report["measurement_snapshot"]
            )
        subject = report["subject"]
        if subject["base_ref"] != snapshot.base_commit:
            raise ValueError(
                "Snapshot commit differs from the report's pinned baseline."
            )
        target_files = subject.get("target_files") or [subject.get("target_file")]
        if set(target_files) != set(snapshot.before):
            raise ValueError(
                "Snapshot paths differ from the original experiment scope."
            )
        repo = repo_path if repo_path is not None else Path(subject["repo_path"])
        before_tree, before_blobs = (
            read_project_sources(
                repo, snapshot.base_commit, {Path(path).suffix.lower() for path in snapshot.before}
            ) if whole_project else ({}, {})
        )
        for path, source in snapshot.before.items():
            if (
                (before_tree.get(path, "") if whole_project else
                 _run_git(repo, ["show", f"{snapshot.base_commit}:{path}"]))
                != source.source
            ):
                raise ValueError(
                    f"Before source differs from the pinned baseline: {path}"
                )
        result["measurement_snapshot"] = snapshot.model_dump(mode="json")
        before = {path: source.source for path, source in snapshot.before.items()}
        after = {path: source.source for path, source in snapshot.after.items()}
        if whole_project:
            if after_commit:
                pinned_after = _run_git(repo, ["rev-parse", "--verify", f"{after_commit}^{{commit}}"])
                after_tree, after_blobs = read_project_sources(
                    repo, pinned_after, {Path(path).suffix.lower() for path in snapshot.before}
                )
                if any(after_tree.get(path, "") != text for path, text in after.items()):
                    raise ValueError("After commit differs from the saved final source snapshot.")
                changed = {
                    path for path in before_blobs.keys() | after_blobs.keys()
                    if before_blobs.get(path) != after_blobs.get(path)
                }
                if changed - snapshot.after.keys():
                    raise ValueError("After commit contains source changes outside the captured final snapshot.")
                after = after_tree
                result["after_commit"] = pinned_after
            else:
                if any(not text for text in after.values()):
                    raise ValueError("Cannot infer deleted versus empty files; supply --after-commit.")
                after = {**before_tree, **after}
            before = before_tree
            result["project_inventory"] = {
                "base_commit": snapshot.base_commit,
                "baseline_git_blobs": before_blobs,
                "source_extensions": sorted({Path(path).suffix.lower() for path in snapshot.before}),
                "policy": "all tracked regular source files in the declared languages; includes tracked generated code",
                "after_reconstruction": "verified_git_commit" if after_commit else "baseline_plus_verified_final_overlay",
            }
        structural_before, structural_after = before, after
        scope_error = None
        if policy and config_path:
            try:
                structural_before = production_sources(before, policy)
                structural_after = production_sources(after, policy)
            except ValueError as error:
                scope_error = f"Production structural metrics unavailable: {error}"
                logger.error(scope_error)
                logs.append(scope_error)
        structural = (
            {"status": "unavailable", "reason": scope_error} if scope_error else
            _evaluate_structural_block(
                str(config_path.resolve()),
                repo,
                snapshot.base_commit,
                structural_before,
                structural_after,
                logs,
                registered_config=config,
                baseline_status={
                    path: snapshot.baseline_status.get(path, "git_source_string")
                    for path in structural_before
                },
            )
            if config_path
            else {"status": "not_requested"}
        )
        if model is not None or policy is not None:
            original = measure_source_files(before, model, policy)
            modified = measure_source_files(after, model, policy)
            if policy:
                for stage in (original, modified):
                    stage["source_scopes"]["measurement_extent"] = result["measurement_extent"]
            delta = {}
            for group, keys in (
                ("complexity", ("cyclomatic_complexity", "cognitive_complexity")),
                ("readability", ("buse_weimer", "without_comments_debug")),
            ):
                for key in keys:
                    a, b = original[group].get(key), modified[group].get(key)
                    delta[key] = None if a is None or b is None else b - a
            result["source_metrics"] = {
                "status": "ok" if all(
                    delta[key] is not None for key in (
                        ("cyclomatic_complexity", "cognitive_complexity", "buse_weimer")
                        if model else ("cyclomatic_complexity", "cognitive_complexity")
                    )
                ) else "partial",
                "protocol": "source-functions-v2",
                "original": original,
                "modified": modified,
                "delta": delta,
                "m1_component": False,
            }
            if policy:
                result["source_metrics"]["scope_deltas"] = scope_deltas(
                    original["source_scopes"], modified["source_scopes"]
                )
                result["source_metrics"]["scope_changes"] = scope_changes(
                    original["source_scopes"], modified["source_scopes"]
                )
                if not all(
                    stage["source_scopes"]["classification_complete"]
                    for stage in (original, modified)
                ):
                    result["source_metrics"]["status"] = "partial"
    except (
        OSError,
        ValueError,
        SyntaxError,
        tokenize.TokenError,
        subprocess.SubprocessError,
    ) as error:
        reason = f"Replay unavailable: {type(error).__name__}: {error}"
        logger.error(reason)
        logs.append(reason)
        structural = {"status": "unavailable", "reason": reason}
        if model is not None or policy is not None:
            result["source_metrics"] = {"status": "unavailable", "reason": reason}
    if policy:
        structural.update(
            source_role="production", measurement_extent=result["measurement_extent"],
            source_scope_policy_sha256=policy.sha256,
        )
    result["structural"] = structural
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Remeasure saved final sources without GitHub retrieval or LLM generation."
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--structural-analysis-config", type=Path)
    parser.add_argument("--source-scope-config", type=Path, help="Explicit production/test/auxiliary file and directory rules.")
    parser.add_argument("--whole-project", action="store_true", help="Replay all tracked source files in the snapshot's languages; requires a scope policy.")
    parser.add_argument("--after-commit", help="Optional saved final Git tree; required to disambiguate deletions/empty files.")
    parser.add_argument(
        "--readability-model-config",
        type=Path,
        help="Verified local Buse-Weimer scorer; also replays comment-free Lizard complexity.",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        help="Recovered MeasurementSnapshot JSON for a legacy report.",
    )
    parser.add_argument(
        "--repo-path",
        type=Path,
        help="Override the local repository location, not its commit.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New evidence JSON; existing files are never overwritten.",
    )
    args = parser.parse_args(argv)
    if not (args.structural_analysis_config or args.readability_model_config or args.source_scope_config):
        parser.error(
            "Request --structural-analysis-config, --source-scope-config and/or --readability-model-config."
        )
    if args.whole_project and not args.source_scope_config:
        parser.error("--whole-project requires --source-scope-config.")
    if args.after_commit and not args.whole_project:
        parser.error("--after-commit requires --whole-project.")
    if args.output.exists():
        parser.error(
            "--output must not already exist; historical evidence is immutable."
        )
    result = replay_measurements(
        args.report,
        args.structural_analysis_config,
        repo_path=args.repo_path,
        snapshot_path=args.snapshot,
        readability_model_config=args.readability_model_config,
        source_scope_config=args.source_scope_config,
        whole_project=args.whole_project,
        after_commit=args.after_commit,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    statuses = (
        [result["structural"]["status"]] if args.structural_analysis_config else []
    )
    if args.readability_model_config or args.source_scope_config:
        statuses.append(result["source_metrics"]["status"])
    print(f"Replay statuses: {', '.join(statuses)}; evidence: {args.output}")
    return 0 if all(status == "ok" for status in statuses) else 2


if __name__ == "__main__":
    raise SystemExit(main())
