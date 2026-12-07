import hashlib
import json
from pathlib import Path

import pytest
import yaml

from src.evaluation.metrics.structural import canonical_hash
from src.experiments.reconcile_rerun import (
    inspect_archive,
    prepare_reconciliation,
)
from src.models.swe_config import SweMcpConfig


def archive(tmp_path: Path):
    directory = tmp_path / "historical" / "task"
    directory.mkdir(parents=True)
    runtime = SweMcpConfig()
    runtime.execution.repair_mode = "tree"
    runtime.execution.repair_concurrency = 3
    runtime.execution.repair_agent_max_seconds = 1800
    runtime.execution.max_build_repair_attempts = 25
    runtime.verification.build_recovery_policy = "disabled"
    runtime_path = directory / "runtime.yaml"
    runtime_path.write_text(
        yaml.safe_dump(runtime.model_dump(mode="json")), encoding="utf-8"
    )
    arguments = {
        "issue_url": "https://github.com/example/library/issues/1",
        "repo_path": str(tmp_path / "original-repo"),
        "base_ref": "a" * 40,
        "head_ref": "a" * 40,
        "swe_config": str(runtime_path),
        "model": "copilot-gpt-5.3-codex",
        "verification_timeout_seconds": 2400,
        "sampling_controls_unavailable": True,
        "skip_semantic_similarity": False,
        "candidate_files": "A.cs",
        "out_json": str(directory / "report.json"),
    }
    invocation = directory / "experiment.yaml"
    invocation.write_text(
        yaml.safe_dump({"command": "issue-experiment", "args": arguments}),
        encoding="utf-8",
    )
    report = {
        "issue": {"url": arguments["issue_url"]},
        "subject": {"base_ref": "a" * 40},
        "run_config": {
            "auto_repair": {
                "controller": "llm",
                "mode": "tree",
                "concurrency": 3,
                "max_seconds": 1800,
                "max_build_attempts": 25,
            },
            "swe_runtime": {"sha256": canonical_hash(runtime.model_dump(mode="json"))},
            "llm": {"model": arguments["model"]},
            "metrics": {
                "verification_gate": {"enabled": True, "timeout_seconds": 2400}
            },
        },
    }
    report_path = directory / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    summary = {
        "controls": {
            "inference_run_timeout_seconds": 7200,
            "baseline_process_timeout_seconds": 5000,
        },
        "records": [
            {
                "task": "task",
                "configuration_sha256": hashlib.sha256(
                    invocation.read_bytes()
                ).hexdigest(),
                "runtime_sha256": hashlib.sha256(runtime_path.read_bytes()).hexdigest(),
            }
        ],
    }
    (directory.parent / "summary.json").write_text(
        json.dumps(summary), encoding="utf-8"
    )
    return report_path, report


def test_preparation_preserves_archived_controls_and_never_uses_current_runtime(
    tmp_path,
):
    report_path, _ = archive(tmp_path)
    original = report_path.read_bytes()
    matrix = tmp_path / "matrix.json"
    matrix.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "report": str(report_path),
                        "report_sha256": hashlib.sha256(original).hexdigest(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    model_config = tmp_path / "model.json"
    model_config.write_text("{}", encoding="utf-8")
    output = tmp_path / "prepared"
    result = prepare_reconciliation(
        matrix, output, workspace=tmp_path, model_config=model_config
    )
    row = result["records"][0]
    assert result["inference_launched"] is False
    assert row["status"] == "settings_reconciled"
    assert row["workflow_timeout_seconds"] == 7200
    args = yaml.safe_load(Path(row["candidate_invocation"]).read_bytes())["args"]
    config = SweMcpConfig.load(args["repo_path"], config_path=args["swe_config"])
    assert config.execution.repair_agent_max_seconds == 1800
    assert config.execution.max_build_repair_attempts == 25
    assert config.execution.repair_concurrency == 3
    assert config.verification.build_recovery_policy == "disabled"
    assert args["verification_timeout_seconds"] == 2400
    assert args["skip_semantic_similarity"] is False
    assert args["measurement_mode"] == "capture"
    assert args["candidate_files"] == "A.cs"
    assert report_path.read_bytes() == original
    with pytest.raises(FileExistsError):
        prepare_reconciliation(
            matrix, output, workspace=tmp_path, model_config=model_config
        )


def test_new_schema_defaults_are_blocked_not_silently_substituted(tmp_path):
    path, report = archive(tmp_path)
    runtime = SweMcpConfig.load(
        str(tmp_path), config_path=str(path.parent / "runtime.yaml")
    )
    old_schema = runtime.model_dump(mode="json")
    old_schema["verification"].pop("build_recovery_policy")
    report["run_config"]["swe_runtime"]["sha256"] = canonical_hash(old_schema)
    path.write_text(json.dumps(report), encoding="utf-8")
    result = inspect_archive(path)
    assert result["runtime_identity"] == "archived_schema_without_build_recovery_policy"
    assert any("compatibility decision" in reason for reason in result["blockers"])


@pytest.mark.parametrize(
    "repair", [None, {"strategy": "multi_branch", "search_width": 5}]
)
def test_missing_or_obsolete_controls_never_become_current_defaults(tmp_path, repair):
    path, report = archive(tmp_path)
    report["run_config"]["auto_repair"] = repair
    path.write_text(json.dumps(report), encoding="utf-8")
    (path.parent / "experiment.yaml").unlink()
    (path.parent.parent / "summary.json").unlink()
    result = inspect_archive(path)
    assert result["recovered_repair_arguments"] == {}
    assert result["workflow_timeout_seconds"] is None
    assert result["runtime_identity"] == "unavailable"
    assert any("runtime snapshot is missing" in reason for reason in result["blockers"])
    assert any("repair" in reason for reason in result["blockers"])


def test_corrupt_archived_runtime_is_rejected(tmp_path):
    path, _ = archive(tmp_path)
    runtime = path.parent / "runtime.yaml"
    runtime.write_bytes(runtime.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="runtime bytes changed"):
        inspect_archive(path)


def test_current_and_reported_repair_settings_must_match(tmp_path):
    path, report = archive(tmp_path)
    report["run_config"]["auto_repair"]["max_seconds"] = 300
    path.write_text(json.dumps(report), encoding="utf-8")
    result = inspect_archive(path)
    assert any(
        "conflicts with report repair control" in reason
        for reason in result["blockers"]
    )


def test_unknown_outer_limit_is_not_inferred_from_elapsed_time(tmp_path):
    path, report = archive(tmp_path)
    report["run"] = {
        "started_at": "2026-10-28T00:00:00Z",
        "finished_at": "2026-10-28T00:58:00Z",
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    summary_path = path.parent.parent / "summary.json"
    summary = json.loads(summary_path.read_bytes())
    del summary["controls"]["inference_run_timeout_seconds"]
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    result = inspect_archive(path)
    assert result["workflow_timeout_seconds"] is None
    assert any(
        "elapsed duration is not a timeout setting" in reason
        for reason in result["blockers"]
    )
