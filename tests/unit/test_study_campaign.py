from __future__ import annotations

import csv
import json
import sqlite3
import subprocess
import threading
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from pydantic import ValidationError

from src import main as main_cli
from src.evaluation.metrics.structural import (
    canonical_hash,
    compare_structural_metrics,
    source_hash,
)
from src.experiments import campaign_runner
from src.experiments.campaign_plan import (
    WORKSPACE,
    build_campaign_plan,
    file_hash,
    verify_plan_inputs,
)
from src.experiments.campaign_runner import (
    TrialResult,
    WorkerCleanupError,
    WorkerResult,
    _frozen_bytes,
    _validate_report,
    campaign_status,
    export_campaign,
    initialize_ledger,
    ledger_lock,
    load_plan,
    prepare_campaign_repositories,
    recover_campaign,
    run_campaign,
)
from src.experiments.repository_prepare import PreparedRepository, prepare_repository
from src.models.study_campaign import (
    RepositoryPreparationConfig,
    StudyCampaign,
    SubjectBinding,
)
from src.models.swe_config import SweMcpConfig
from tests.unit.test_structural_metrics import synthetic_input


def test_atomic_write_retries_windows_sharing_failure(tmp_path, monkeypatch, caplog):
    target = tmp_path / "progress.json"
    target.write_text("original", encoding="utf-8")
    replace = Path.replace
    calls = []

    def temporarily_locked(path, destination):
        calls.append(destination)
        if len(calls) == 1:
            error = PermissionError("snapshot in use")
            error.winerror = 5
            raise error
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", temporarily_locked)
    monkeypatch.setattr(campaign_runner.time, "sleep", Mock())
    campaign_runner._atomic_write(target, "updated")
    assert len(calls) == 2
    assert target.read_text(encoding="utf-8") == "updated"
    assert "temporarily locked" in caplog.text
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("winerror,attempts", [(5, 8), (32, 8), (None, 1)])
def test_atomic_write_surfaces_persistent_or_unrelated_permission_errors(
    tmp_path,
    monkeypatch,
    winerror,
    attempts,
):
    target = tmp_path / "progress.json"
    target.write_text("original", encoding="utf-8")
    error = PermissionError("cannot replace snapshot")
    error.winerror = winerror
    replace = Mock(side_effect=error)
    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(campaign_runner.time, "sleep", Mock())
    with pytest.raises(PermissionError, match="cannot replace snapshot"):
        campaign_runner._atomic_write(target, "updated")
    assert replace.call_count == attempts
    assert target.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.iterdir()) == [target]


@pytest.fixture(scope="module")
def configured_plan():
    return build_campaign_plan(WORKSPACE / "experiments" / "campaign.yaml")


@pytest.fixture(scope="module")
def multi_condition_plan(configured_plan, tmp_path_factory):
    def change(data):
        data["execution"]["conditions"] = [
            {"id": level, "worker": "mcp_supervised", "strictness": value}
            for level, value in [("low", 0.2), ("medium", 0.5), ("high", 0.8)]
        ]

    return build_campaign_plan(
        temporary_manifest(
            configured_plan,
            tmp_path_factory.mktemp("multi-condition"),
            change,
        )
    )


def freeze(plan):
    plan.plan_sha256 = canonical_hash(
        plan.model_dump(mode="json", exclude={"plan_sha256"})
    )
    return plan


@pytest.fixture
def ready_plan(multi_condition_plan, tmp_path):
    plan = multi_condition_plan.model_copy(deep=True)
    plan.jobs = plan.jobs[:6]
    for index, job in enumerate(plan.jobs):
        job.blockers = []
        job.repo_path = str(tmp_path / f"repository-{index // 3}")
        job.repository_key = job.repo_path
    plan.artifact_root = str(tmp_path / "artifacts")
    plan.ledger_path = str(tmp_path / "ledger.sqlite")
    plan.campaign.execution.max_parallel_trials = 2
    source = tmp_path / "frozen-input.txt"
    source.write_text("test-only frozen input", encoding="utf-8")
    plan.inputs = {str(source): file_hash(source)}
    plan.input_trees = {}
    return freeze(plan)


def successful_result(*, gate=True, measured=True, identity="b" * 64):
    return WorkerResult(
        return_code=0,
        result=TrialResult(
            gate_passed=gate,
            m1_available=measured,
            delta_struct=0.5 if measured else None,
            protocol_sha256="a" * 64 if measured else None,
            measurement_identity=identity if measured else None,
            issue_context_sha256="c" * 64,
            verdict="acceptable",
            sampling_control_status="unsupported",
        ),
    )


def successful_worker(job, plan, directory, execution_id, stop):
    directory.mkdir(parents=True, exist_ok=False)
    return successful_result()


def ledger_rows(ledger, table):
    with sqlite3.connect(ledger) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]


def temporary_manifest(plan, tmp_path, change):
    data = plan.campaign.model_dump(mode="json")
    data["config_root"] = str(WORKSPACE)
    change(data)
    execution = tmp_path / "execution.yaml"
    execution.write_text(yaml.safe_dump(data.pop("execution")), encoding="utf-8")
    data["execution_config"] = str(execution)
    data["model"].pop("provider", None)
    path = tmp_path / "campaign.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_campaign_collects_only_selected_tasks_without_research_groups(configured_plan):
    assert len(configured_plan.jobs) == 40
    assert len({job.id for job in configured_plan.jobs}) == 40
    assert len({job.task_config for job in configured_plan.jobs}) == 20
    assert Counter(job.condition for job in configured_plan.jobs) == {
        "baseline": 20,
        "supervised": 20,
    }
    assert all(job.blockers for job in configured_plan.jobs)
    assert not any(
        "data/subjects" in path.replace("\\", "/") for path in configured_plan.inputs
    )
    assert "studies" not in configured_plan.campaign.model_dump()
    assert "pairs" not in configured_plan.model_dump()
    verify_plan_inputs(configured_plan)


def test_real_csv_references_shared_issue_configs():
    with (WORKSPACE / "data" / "subjects" / "experiment_runs.csv").open(
        newline="", encoding="utf-8-sig"
    ) as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 40
    references = Counter(row["experiment_config"] for row in rows)
    assert len(references) == 20
    assert set(references.values()) == {2}
    for row in rows:
        path = WORKSPACE / row["experiment_config"].replace("\\", "/")
        binding = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert binding["subject_id"] == row["subject_id"]
        assert (
            binding["issue_url"]
            == f"https://github.com/{row['repo_owner']}/{row['repo_name']}/issues/{row['issue_id']}"
        )
        assert binding["base_commit"] is None


def test_plan_expansion_is_deterministic(configured_plan):
    repeated = build_campaign_plan(Path(configured_plan.manifest_path))
    assert repeated.model_dump() == configured_plan.model_dump()


@pytest.mark.parametrize(
    "field,value",
    [
        ("studies", []),
        ("cohorts", {}),
        ("planned_runs_registry", "old-runs.csv"),
        ("available_models", "unused.yaml"),
        ("runtime_profile", "unused.yaml"),
        ("execution", {}),
    ],
)
def test_removed_manifest_fields_are_rejected(configured_plan, tmp_path, field, value):
    path = temporary_manifest(configured_plan, tmp_path, lambda data: None)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data[field] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        build_campaign_plan(path)


def test_confirmatory_requires_sampling_controls(configured_plan):
    data = configured_plan.campaign.model_dump(mode="json")
    data.update(mode="confirmatory")
    data["model"] = {"alias": "test", "provider": "LocalAI"}
    with pytest.raises(ValidationError, match="explicitly registered"):
        StudyCampaign.model_validate(data)


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda data: data["model"].update(seed=1), "CopilotSDK"),
        (lambda data: data.update(mode="confirmatory"), "confirmatory"),
    ],
)
def test_inferred_provider_validates_sampling_controls(
    configured_plan, tmp_path, change, message
):
    path = temporary_manifest(configured_plan, tmp_path, change)
    with pytest.raises(ValidationError, match=message):
        build_campaign_plan(path)


def test_duplicate_tasks_require_repetitions(configured_plan, tmp_path):
    path = temporary_manifest(
        configured_plan,
        tmp_path,
        lambda data: data["subjects_registry"].append(data["subjects_registry"][0]),
    )
    with pytest.raises(ValueError, match="Duplicate tasks"):
        build_campaign_plan(path)


def test_ledger_override_is_frozen_and_reusable(ready_plan, tmp_path):
    override = tmp_path / "alternate.sqlite"
    assert initialize_ledger(ready_plan, override) == override
    assert initialize_ledger(ready_plan, override) == override
    assert not Path(ready_plan.ledger_path).exists()
    with sqlite3.connect(override) as connection:
        connection.row_factory = sqlite3.Row
        frozen = load_plan(connection)
    assert frozen.ledger_path == str(override)
    verify_plan_inputs(frozen)
    run_campaign(override, max_trials=1, worker=successful_worker)
    assert campaign_status(override)["execution_statuses"]["completed"] == 1


def test_ledger_rejects_changed_plan(ready_plan):
    ledger = initialize_ledger(ready_plan)
    ready_plan.jobs[0].runtime.judging.strictness = 0.42
    freeze(ready_plan)
    with pytest.raises(ValueError, match="different frozen plan"):
        initialize_ledger(ready_plan)
    assert len(ledger_rows(ledger, "jobs")) == 6


def test_input_and_plan_drift_are_rejected(ready_plan):
    source = Path(next(iter(ready_plan.inputs)))
    assert _frozen_bytes(ready_plan, source) == source.read_bytes()
    source.write_text("drift", encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen campaign input"):
        verify_plan_inputs(ready_plan)
    with pytest.raises(ValueError, match="Frozen input changed"):
        _frozen_bytes(ready_plan, source)
    ready_plan.jobs[0].condition = "tampered"
    with pytest.raises(ValueError, match="SHA-256"):
        verify_plan_inputs(ready_plan)


def test_tree_additions_invalidate_plan(ready_plan, tmp_path):
    directory = tmp_path / "runtime"
    directory.mkdir()
    ready_plan.input_trees[str(directory)] = []
    freeze(ready_plan)
    verify_plan_inputs(ready_plan)
    (directory / "new.py").write_text("new runtime source", encoding="utf-8")
    with pytest.raises(ValueError, match="membership changed"):
        verify_plan_inputs(ready_plan)


def test_exclusive_ledger_lock(tmp_path):
    ledger = tmp_path / "ledger.sqlite"
    with ledger_lock(ledger):
        with pytest.raises(RuntimeError, match="already owned"):
            with ledger_lock(ledger):
                pytest.fail("A second writer acquired the ledger.")


def test_status_does_not_create_nonexistent_ledger(tmp_path):
    ledger = tmp_path / "missing.sqlite"
    with pytest.raises(FileNotFoundError):
        campaign_status(ledger)
    assert not ledger.exists()


def test_resume_preserves_completed_attempts_and_pairs(ready_plan):
    ledger = initialize_ledger(ready_plan)
    first = run_campaign(ledger, max_trials=6, worker=successful_worker)
    assert first["execution_statuses"] == {"completed": 6}
    progress_path = Path(first["progress_path"])
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    assert progress["completed_tasks"] == progress["processed_tasks"] == 6
    assert progress["running_tasks"] == progress["remaining_tasks"] == 0
    assert progress["eta_seconds"] == 0
    assert progress["timing_samples"] == 6
    before = ledger_rows(ledger, "attempts")
    worker = Mock(side_effect=AssertionError("Completed trials must not run again."))
    run_campaign(ledger, max_trials=6, retry_failed=True, worker=worker)
    worker.assert_not_called()
    assert ledger_rows(ledger, "attempts") == before
    assert all(Path(row["artifact_dir"]).is_dir() for row in before)


def test_failure_requires_explicit_retry_and_respects_attempt_limit(ready_plan):
    ledger = initialize_ledger(ready_plan)
    failure = Mock(
        return_value=WorkerResult(return_code=7, error="intentional test failure")
    )
    run_campaign(ledger, max_trials=6, worker=failure)
    assert failure.call_count == 6
    run_campaign(ledger, max_trials=6, worker=failure)
    assert failure.call_count == 6
    run_campaign(ledger, max_trials=6, retry_failed=True, worker=failure)
    assert failure.call_count == 12
    result = run_campaign(ledger, max_trials=6, retry_failed=True, worker=failure)
    assert failure.call_count == 12
    assert result["exhausted_trials"] == 6
    assert len(ledger_rows(ledger, "attempts")) == 12


@pytest.mark.parametrize("gate, measured", [(False, True), (True, False)])
def test_failed_scientific_gate_is_not_execution_failure_or_auto_retry(
    ready_plan, gate, measured
):
    ledger = initialize_ledger(ready_plan)
    worker = Mock(return_value=successful_result(gate=gate, measured=measured))
    summary = run_campaign(ledger, max_trials=6, worker=worker)
    assert summary["execution_statuses"] == {"completed": 6}
    run_campaign(ledger, max_trials=6, retry_failed=True, worker=worker)
    assert worker.call_count == 6


def test_different_measurement_scopes_remain_in_collected_results(ready_plan):
    ledger = initialize_ledger(ready_plan)

    def worker(job, plan, directory, execution_id, stop):
        return successful_result(identity=canonical_hash(job.condition))

    summary = run_campaign(ledger, max_trials=6, worker=worker)
    assert summary["execution_statuses"] == {"completed": 6}
    results = [json.loads(row["result"]) for row in ledger_rows(ledger, "jobs")]
    assert len({result["measurement_identity"] for result in results}) == 3
    assert "studies" not in summary


def test_repository_serialization_and_parallelism(ready_plan):
    ledger = initialize_ledger(ready_plan)
    lock = threading.Lock()
    barrier = threading.Barrier(2)
    active = Counter()
    overlaps = []

    def worker(job, plan, directory, execution_id, stop):
        with lock:
            active[job.repository_key] += 1
            overlaps.append((active[job.repository_key], sum(active.values())))
        barrier.wait(timeout=5)
        time.sleep(0.01)
        with lock:
            active[job.repository_key] -= 1
        return successful_result()

    summary = run_campaign(ledger, max_trials=6, worker=worker)
    assert summary["execution_statuses"] == {"completed": 6}
    assert max(count for count, _ in overlaps) == 1
    assert max(total for _, total in overlaps) == 2


def test_worker_exception_is_recorded_as_failure(ready_plan):
    ledger = initialize_ledger(ready_plan)
    worker = Mock(side_effect=ValueError("Invalid worker report."))
    run_campaign(ledger, max_trials=1, worker=worker)
    attempt = ledger_rows(ledger, "attempts")[0]
    assert attempt["status"] == "failed"
    assert attempt["error"] == "ValueError: Invalid worker report."


def test_uncertain_cleanup_stops_scheduler_until_operator_recovery(ready_plan):
    ready_plan.campaign.execution.max_parallel_trials = 1
    ledger = initialize_ledger(freeze(ready_plan))
    worker = Mock(
        side_effect=WorkerCleanupError("Owned child cleanup could not be confirmed.")
    )
    with pytest.raises(WorkerCleanupError):
        run_campaign(ledger, max_trials=6, worker=worker)
    assert worker.call_count == 1
    assert ledger_rows(ledger, "attempts")[0]["status"] == "running"
    with pytest.raises(RuntimeError, match="explicitly recover"):
        run_campaign(ledger, worker=worker)
    with pytest.raises(ValueError, match="explicit acknowledgement"):
        recover_campaign(ledger, acknowledge_workers_stopped=False)
    recover_campaign(ledger, acknowledge_workers_stopped=True)
    assert ledger_rows(ledger, "attempts")[0]["status"] == "interrupted"


def test_success_without_result_is_not_completed(ready_plan):
    ledger = initialize_ledger(ready_plan)
    summary = run_campaign(
        ledger, max_trials=1, worker=Mock(return_value=WorkerResult(return_code=0))
    )
    assert summary["execution_statuses"]["failed"] == 1
    with pytest.raises(ValidationError, match="comparison provenance"):
        successful_result().result.model_validate(
            {
                "gate_passed": True,
                "m1_available": True,
                "verdict": "acceptable",
                "sampling_control_status": "unsupported",
                "issue_context_sha256": "c" * 64,
            }
        )


def test_exports_include_blocked_incomplete_and_all_attempts(ready_plan, tmp_path):
    ready_plan.jobs[0].blockers = ["Test-only blocker."]
    ledger = initialize_ledger(freeze(ready_plan))
    run_campaign(ledger, max_trials=1, worker=successful_worker)
    output = tmp_path / "export"
    export_campaign(ledger, output)
    summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    current = campaign_status(ledger)
    assert {key: value for key, value in summary.items() if key != "progress"} == {
        key: value for key, value in current.items() if key != "progress"
    }
    assert current["progress"]["completed_tasks"] == 1
    assert current["progress"]["blocked_tasks"] == 1
    assert current["progress"]["pending_tasks"] == 4
    with (output / "executions.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 6
    assert rows[0]["status"] == "blocked"
    assert json.loads(rows[0]["blockers"]) == ["Test-only blocker."]
    assert len(json.loads((output / "attempts.json").read_text(encoding="utf-8"))) == 1
    assert not (output / "pairs.csv").exists()
    assert all(row["task_config"] for row in rows)


def report_for(job, plan, execution_id="test-execution"):
    comparison = compare_structural_metrics(synthetic_input()).model_dump(mode="json")
    return {
        "run": {"execution_id": execution_id},
        "issue": {
            "url": job.issue_url,
            "discussion": {"evidence": ["Test-only frozen issue context."]},
        },
        "subject": {"base_ref": job.base_commit, "repo_path": job.repo_path},
        "run_config": {
            "llm": {"model": plan.campaign.model.alias},
            "swe_runtime": {
                "sha256": canonical_hash(job.runtime.model_dump(mode="json")),
                "task_prompt_sha256": source_hash(job.prompt)
                if job.prompt is not None
                else None,
            },
        },
        "metrics": {
            "design_quality": {"structural": {"status": "ok", "comparison": comparison}}
        },
        "testability_gate": {"build_status": "pass", "test_status": "pass"},
        "mcp": {"judgement": {"overall_verdict": "acceptable"}},
    }


def test_report_validates_identity_runtime_and_measurement_provenance(ready_plan):
    job = ready_plan.jobs[0]
    report = report_for(job, ready_plan)
    result = _validate_report(report, job, ready_plan, "test-execution")
    assert result["delta_struct"] == pytest.approx(1 / 3)
    assert result["sampling_control_status"] == "unsupported"
    changed = deepcopy(report)
    changed["metrics"]["design_quality"]["structural"]["comparison"]["evidence"][
        "before"
    ][0]["timestamp"] = "2026-02-01T00:00:00Z"
    assert (
        _validate_report(changed, job, ready_plan, "test-execution")[
            "measurement_identity"
        ]
        == result["measurement_identity"]
    )
    changed["metrics"]["design_quality"]["structural"]["comparison"]["evidence"][
        "before"
    ][0]["instrument_version"] = "2"
    assert (
        _validate_report(changed, job, ready_plan, "test-execution")[
            "measurement_identity"
        ]
        != result["measurement_identity"]
    )
    report["run_config"]["swe_runtime"]["sha256"] = "invalid"
    with pytest.raises(ValueError, match="runtime"):
        _validate_report(report, job, ready_plan, "test-execution")


@pytest.mark.parametrize(
    "section, field, value",
    [
        ("run", "execution_id", "wrong"),
        ("issue", "url", "https://github.com/wrong/repo/issues/1"),
        ("subject", "base_ref", "wrong"),
        ("subject", "repo_path", "wrong"),
    ],
)
def test_report_rejects_wrong_trial(ready_plan, section, field, value):
    job = ready_plan.jobs[0]
    report = report_for(job, ready_plan)
    report[section][field] = value
    with pytest.raises(ValueError):
        _validate_report(report, job, ready_plan, "test-execution")


def test_explicit_runtime_loader_missing_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("SWE_MCP_CONFIG_PATH", str(tmp_path / "missing.yaml"))
    with pytest.raises(FileNotFoundError):
        SweMcpConfig.load(str(tmp_path))


def test_plan_status_and_export_cli_do_not_invoke_workers(
    ready_plan, tmp_path, monkeypatch, capsys
):
    ledger = initialize_ledger(ready_plan)
    worker = Mock(
        side_effect=AssertionError("Inspection must never execute experiments.")
    )
    monkeypatch.setattr(campaign_runner, "execute_trial", worker)
    monkeypatch.setattr(campaign_runner, "run_campaign", worker)
    assert campaign_runner.main(["status", "--ledger", str(ledger)]) == 0
    assert (
        campaign_runner.main(
            ["export", "--ledger", str(ledger), "--output", str(tmp_path / "export")]
        )
        == 0
    )
    monkeypatch.setattr(
        campaign_runner, "build_campaign_plan", Mock(return_value=ready_plan)
    )
    assert campaign_runner.main(["plan", "--config", "unused.yaml"]) == 0
    worker.assert_not_called()
    assert '"planned_executions": 6' in capsys.readouterr().out


@pytest.fixture
def worker_plan(ready_plan, tmp_path):
    evidence = synthetic_input()
    for stage in ("before", "after"):
        path = tmp_path / f"{stage}.json"
        path.write_text(getattr(evidence, stage)[0].model_dump_json(), encoding="utf-8")
        ready_plan.inputs[str(path)] = file_hash(path)
    configuration = tmp_path / "structural.json"
    configuration.write_text(
        json.dumps(
            {
                "protocol": evidence.protocol.model_dump(mode="json"),
                "analyzers": [
                    {
                        "instrument": "fixture",
                        "kind": "report",
                        "expected_version": "1",
                        "ruleset_id": "synthetic",
                        "ruleset_version": "1",
                        "before_report": "before.json",
                        "after_report": "after.json",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ready_plan.inputs[str(configuration)] = file_hash(configuration)
    for job in ready_plan.jobs:
        job.structural_config = str(configuration)
        job.prompt = "Human-authored test wording.\r\nKeep the same issue evidence."
    return freeze(ready_plan)


def test_worker_command_and_frozen_runtime_without_launching_process(
    worker_plan, monkeypatch
):
    ledger = initialize_ledger(worker_plan)
    captured = []

    def fake_process(command, **options):
        captured.append((command, options))
        execution_id = command[command.index("--execution-id") + 1]
        report_path = Path(command[command.index("--out-json") + 1])
        report_path.write_text(
            json.dumps(report_for(worker_plan.jobs[0], worker_plan, execution_id)),
            encoding="utf-8",
        )
        return Mock(pid=123456, poll=Mock(return_value=0), returncode=0)

    monkeypatch.setattr(campaign_runner.subprocess, "Popen", fake_process)
    monkeypatch.setenv("SWE_MCP_CONFIG_PATH", "must-not-inherit.yaml")
    monkeypatch.setenv("DEFAULT_MODEL_ENDPOINT", "must-not-inherit")
    summary = run_campaign(ledger, max_trials=1, worker=campaign_runner.execute_trial)
    assert summary["execution_statuses"]["completed"] == 1
    command, options = captured[0]
    assert command[command.index("--measurement-mode") + 1] == "required"
    assert "--sampling-controls-unavailable" in command
    assert "--temperature" not in command
    assert "--seed" not in command
    assert command[command.index("--head-ref") + 1] == worker_plan.jobs[0].base_commit
    assert "SWE_MCP_CONFIG_PATH" not in options["env"]
    assert "DEFAULT_MODEL_ENDPOINT" not in options["env"]
    runtime = Path(command[command.index("--swe-config") + 1])
    assert yaml.safe_load(runtime.read_text(encoding="utf-8")) == worker_plan.jobs[
        0
    ].runtime.model_dump(mode="json")
    prompt = Path(command[command.index("--task-prompt-file") + 1])
    assert prompt.read_bytes().decode("utf-8") == worker_plan.jobs[0].prompt
    structural = json.loads(
        Path(command[command.index("--structural-analysis-config") + 1]).read_text(
            encoding="utf-8"
        )
    )
    assert Path(structural["analyzers"][0]["before_report"]).parent == runtime.parent
    assert ledger_rows(ledger, "attempts")[0]["pid"] == 123456
    assert json.loads(ledger_rows(ledger, "attempts")[0]["result"])["report_path"]


def test_malformed_worker_report_is_auditable_failure(worker_plan, monkeypatch):
    ledger = initialize_ledger(worker_plan)

    def fake_process(command, **options):
        Path(command[command.index("--out-json") + 1]).write_text(
            "{}", encoding="utf-8"
        )
        return Mock(pid=123456, poll=Mock(return_value=0), returncode=0)

    monkeypatch.setattr(campaign_runner.subprocess, "Popen", fake_process)
    summary = run_campaign(ledger, max_trials=1, worker=campaign_runner.execute_trial)
    assert summary["execution_statuses"]["failed"] == 1
    assert (
        "missing required study provenance"
        in ledger_rows(ledger, "attempts")[0]["error"]
    )


def test_worker_timeout_records_failure_and_cleans_only_owned_process(
    worker_plan, monkeypatch
):
    ledger = initialize_ledger(worker_plan)
    process = Mock(pid=123456, poll=Mock(return_value=None), returncode=None)

    def stop_owned(owned):
        assert owned is process
        process.returncode = -9
        process.poll.return_value = -9

    cleanup = Mock(side_effect=stop_owned)
    monkeypatch.setattr(campaign_runner.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(campaign_runner, "_kill_owned_tree", cleanup)
    monkeypatch.setattr(
        campaign_runner.time, "monotonic", Mock(side_effect=[0, 100000])
    )
    summary = run_campaign(ledger, max_trials=1, worker=campaign_runner.execute_trial)
    assert summary["execution_statuses"]["failed"] == 1
    assert (
        ledger_rows(ledger, "attempts")[0]["error"] == "Worker exceeded trial timeout."
    )
    cleanup.assert_called_once_with(process)


def test_different_issue_contexts_are_retained_for_human_evaluation(ready_plan):
    ledger = initialize_ledger(ready_plan)

    def worker(job, plan, directory, execution_id, stop):
        result = successful_result()
        result.result.issue_context_sha256 = canonical_hash(job.condition)
        return result

    summary = run_campaign(ledger, max_trials=6, worker=worker)
    assert summary["execution_statuses"] == {"completed": 6}
    results = [json.loads(row["result"]) for row in ledger_rows(ledger, "jobs")]
    assert len({result["issue_context_sha256"] for result in results}) == 3


def test_explicit_runtime_is_shared_across_subject_roots(
    ready_plan, tmp_path, monkeypatch
):
    runtime = tmp_path / "runtime.yaml"
    runtime.write_text(
        yaml.safe_dump(ready_plan.jobs[0].runtime.model_dump(mode="json")),
        encoding="utf-8",
    )
    monkeypatch.setenv("SWE_MCP_CONFIG_PATH", str(runtime))
    assert SweMcpConfig.load("different-subject-root") == ready_plan.jobs[0].runtime


def test_main_study_cli_forwards_action_and_flags(monkeypatch):
    dispatch = Mock(return_value=0)
    monkeypatch.setattr(main_cli, "run_study_campaign", dispatch)
    monkeypatch.setattr(
        campaign_runner.sys,
        "argv",
        [
            "src.main",
            "study",
            "plan",
            "--config",
            "experiments\\campaign.yaml",
        ],
    )
    main_cli._dispatch()
    dispatch.assert_called_once_with(["plan", "--config", "experiments\\campaign.yaml"])


def test_shared_complete_block_policy_controls_dispatch_eligibility(
    configured_plan,
    worker_plan,
    tmp_path,
):
    repo = tmp_path / "subject"
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Campaign test",
            "-c",
            "user.email=campaign-test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-m",
            "Fixture",
        ],
        check=True,
        capture_output=True,
    )
    revision = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    task = yaml.safe_load(
        Path(configured_plan.jobs[0].task_config).read_text(encoding="utf-8")
    )
    task.update(
        repo_path=str(repo),
        base_commit=revision,
        structural_config=worker_plan.jobs[0].structural_config,
    )
    task_path = tmp_path / "task.yaml"
    task_path.write_text(yaml.safe_dump(task), encoding="utf-8")
    path = temporary_manifest(
        configured_plan,
        tmp_path,
        lambda data: data.update(subjects_registry=[str(task_path)]),
    )
    blocked = build_campaign_plan(path)
    supervised = next(job for job in blocked.jobs if job.worker == "mcp_supervised")
    assert supervised.blockers == ["A matched condition in this block is blocked."]
    execution_path = tmp_path / "execution.yaml"
    execution = yaml.safe_load(execution_path.read_text(encoding="utf-8"))
    execution["require_complete_blocks"] = False
    execution_path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    independent = build_campaign_plan(path)
    supervised = next(job for job in independent.jobs if job.worker == "mcp_supervised")
    assert not supervised.blockers
    assert supervised.repository_key == str((repo / ".git").resolve())
    assert supervised.runtime.verification.language_overrides == {}
    assert next(
        job for job in independent.jobs if job.worker == "baseline_prompt_only"
    ).blockers
    verify_plan_inputs(independent)


def test_non_original_variants_cannot_silently_repeat_the_original_prompt(
    configured_plan,
    tmp_path,
):
    path = temporary_manifest(
        configured_plan,
        tmp_path,
        lambda data: data["execution"].update(variants=["original", "p01"]),
    )
    plan = build_campaign_plan(path)
    variants = [job for job in plan.jobs if job.variant == "p01"]
    assert variants
    assert all(
        "Non-original prompt variants are not supported by this campaign planner."
        in job.blockers
        and job.prompt is None
        for job in variants
    )
    assert all(
        "Non-original prompt variants are not supported by this campaign planner."
        not in job.blockers
        for job in plan.jobs
        if job.variant == "original"
    )


def test_task_repository_must_match_issue(configured_plan, tmp_path):
    task = yaml.safe_load(
        Path(configured_plan.jobs[0].task_config).read_text(encoding="utf-8")
    )
    task["repository_url"] = "https://github.com/wrong/repo"
    target = tmp_path / "task.yaml"
    target.write_text(yaml.safe_dump(task), encoding="utf-8")
    path = temporary_manifest(
        configured_plan,
        tmp_path,
        lambda data: data.update(subjects_registry=[str(target)]),
    )
    with pytest.raises(ValueError, match="conflicts with the configured repository"):
        build_campaign_plan(path)


def test_frozen_bytes_support_bom_without_rereading(ready_plan):
    source = Path(next(iter(ready_plan.inputs)))
    content = b"\xef\xbb\xbfregistered input"
    source.write_bytes(content)
    ready_plan.inputs[str(source)] = file_hash(source)
    assert _frozen_bytes(freeze(ready_plan), source) == content


@pytest.mark.parametrize(
    "arguments",
    [
        ["materialize", "--config", "unused.yaml"],
        ["run", "--ledger", "unused.sqlite", "--execution-config", "unused.yaml"],
    ],
)
def test_removed_execution_file_cli_is_rejected_before_planning_or_dispatch(
    arguments, monkeypatch
):
    build = Mock(side_effect=AssertionError("Removed CLI must not plan trials."))
    run = Mock(side_effect=AssertionError("Removed CLI must not execute trials."))
    monkeypatch.setattr(campaign_runner, "build_campaign_plan", build)
    monkeypatch.setattr(campaign_runner, "run_campaign", run)
    with pytest.raises(SystemExit) as error:
        campaign_runner.main(arguments)
    assert error.value.code == 2
    build.assert_not_called()
    run.assert_not_called()


def test_active_conditions_are_frozen_directly_in_ledger(configured_plan, tmp_path):
    ledger = initialize_ledger(configured_plan, tmp_path / "campaign.sqlite")
    with sqlite3.connect(ledger) as connection:
        connection.row_factory = sqlite3.Row
        frozen = load_plan(connection)
    assert len(frozen.jobs) == 40
    blocks = {}
    for job in frozen.jobs:
        blocks.setdefault(job.block_key, set()).add(job.condition)
    assert len(blocks) == 20
    assert all(
        conditions == {"baseline", "supervised"} for conditions in blocks.values()
    )
    assert not list(tmp_path.rglob("*.yaml"))


@pytest.fixture(scope="module")
def ablation_plan():
    return build_campaign_plan(
        WORKSPACE / "experiments" / "planning-ablation-pilot" / "campaign.yaml"
    )


def _preparation_git(repo, *args):
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Campaign test",
            "-c",
            "user.email=campaign-test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        text=True,
        stderr=subprocess.STDOUT,
        timeout=30,
    ).strip()


@pytest.fixture
def preparation_remote(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    _preparation_git(seed, "init", "--initial-branch=main")
    (seed / "code.txt").write_text("pinned baseline", encoding="utf-8")
    _preparation_git(seed, "add", ".")
    _preparation_git(seed, "commit", "-m", "Pinned baseline")
    base = _preparation_git(seed, "rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    _preparation_git(tmp_path, "clone", "--bare", str(seed), str(remote))
    return seed, remote.as_uri(), base


@pytest.mark.parametrize("default_branch", ["main", "master"])
def test_repository_preparation_clones_and_is_idempotent_at_pinned_commit(
    preparation_remote, tmp_path, default_branch
):
    seed, url, base = preparation_remote
    if default_branch != "main":
        _preparation_git(seed, "branch", "-m", default_branch)
        _preparation_git(seed, "push", url, default_branch)
        _preparation_git(
            tmp_path,
            "--git-dir",
            str(tmp_path / "remote.git"),
            "symbolic-ref",
            "HEAD",
            f"refs/heads/{default_branch}",
        )
    (seed / "code.txt").write_text("new remote main", encoding="utf-8")
    _preparation_git(seed, "commit", "-am", "Advance remote")
    _preparation_git(seed, "push", url, default_branch)
    source, worktree = tmp_path / "cache", tmp_path / "experiment"
    first = prepare_repository(source, worktree, url, base, "study/test", 30)
    assert first.cloned and first.created_worktree
    assert first.default_commit != base
    assert first.default_branch == default_branch
    assert (worktree / "code.txt").read_text(encoding="utf-8") == "pinned baseline"
    assert _preparation_git(worktree, "branch", "--show-current") == "study/test"
    again = prepare_repository(source, worktree, url, base, "study/test", 30)
    assert not again.cloned and not again.created_worktree
    assert again.base_commit == base
    (worktree / "code.txt").write_text("do not discard", encoding="utf-8")
    with pytest.raises(ValueError, match="local changes"):
        prepare_repository(source, worktree, url, base, "study/test", 30)
    assert (worktree / "code.txt").read_text(encoding="utf-8") == "do not discard"


def test_repository_preparation_preserves_dirty_source_and_fetches_default_branch(
    preparation_remote, tmp_path
):
    seed, url, base = preparation_remote
    _preparation_git(seed, "branch", "-m", "development")
    _preparation_git(tmp_path, "clone", url, str(tmp_path / "source"))
    source = tmp_path / "source"
    (source / "code.txt").write_text("staged local work", encoding="utf-8")
    _preparation_git(source, "add", "code.txt")
    (source / "untracked.txt").write_text("local note", encoding="utf-8")
    before = _preparation_git(source, "status", "--porcelain")
    (seed / "code.txt").write_text("updated remote", encoding="utf-8")
    _preparation_git(seed, "commit", "-am", "Advance remote")
    _preparation_git(seed, "push", url, "development:main")
    prepared = prepare_repository(
        source, tmp_path / "worktree", url, base, "study/preserved", 30
    )
    assert not prepared.cloned
    assert prepared.default_commit != base
    assert _preparation_git(source, "rev-parse", "HEAD") == base
    assert _preparation_git(source, "branch", "--show-current") == "main"
    assert _preparation_git(source, "status", "--porcelain") == before
    assert (source / "code.txt").read_text(encoding="utf-8") == "staged local work"
    assert (source / "untracked.txt").read_text(encoding="utf-8") == "local note"


def test_repository_preparation_rejects_wrong_remote_and_unavailable_pin(
    preparation_remote, tmp_path
):
    _, url, base = preparation_remote
    source, worktree = tmp_path / "source", tmp_path / "worktree"
    _preparation_git(tmp_path, "clone", url, str(source))
    with pytest.raises(ValueError, match="does not match"):
        prepare_repository(
            source, worktree, (tmp_path / "other.git").as_uri(), base, "study/test", 30
        )
    with pytest.raises(RuntimeError, match="Git fetch failed"):
        prepare_repository(source, worktree, url, "0" * 40, "study/test", 30)
    assert not worktree.exists()
    assert _preparation_git(source, "rev-parse", "HEAD") == base


@pytest.mark.parametrize("existing", [False, True])
def test_repository_start_folder_and_managed_worktree_paths(
    referenced_campaign, tmp_path, existing
):
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    execution_path = Path(data["execution_config"])
    execution = yaml.safe_load(execution_path.read_text(encoding="utf-8"))
    execution["repositories"] = {
        "root": str(tmp_path / "cache"),
        "worktree_root": str(tmp_path / "worktrees"),
    }
    execution_path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    target = tmp_path / "task.yaml"
    reference = data["subjects_registry"][0]
    task = yaml.safe_load(Path(reference).read_text(encoding="utf-8"))
    task.update(
        base_commit="a" * 40,
        repo_path=str(tmp_path / "existing") if existing else None,
    )
    target.write_text(yaml.safe_dump(task), encoding="utf-8")
    data["subjects_registry"][0] = str(target)
    referenced_campaign.write_text(yaml.safe_dump(data), encoding="utf-8")
    plan = build_campaign_plan(referenced_campaign)
    assert len({job.repo_path for job in plan.jobs}) == 1
    for job in plan.jobs:
        assert Path(job.source_repo_path) == (
            tmp_path / "existing"
            if existing
            else tmp_path / "cache" / "dotnet" / "runtime"
        )
        assert Path(job.repo_path).is_relative_to(tmp_path / "worktrees")
        assert job.repository_branch.startswith(f"study/{plan.campaign.campaign_id}/")
        assert any("preparation record is missing" in item for item in job.blockers)


def test_repository_preparation_cli_deduplicates_without_launching_or_freezing(
    ready_plan, tmp_path, monkeypatch
):
    plan = ready_plan.model_copy(deep=True)
    plan.campaign.execution.repositories = RepositoryPreparationConfig(
        root=str(tmp_path / "cache"), worktree_root=str(tmp_path / "worktrees")
    )
    for index, job in enumerate(plan.jobs):
        job.source_repo_path = str(tmp_path / "source")
        job.repo_path = str(tmp_path / f"worktree-{index // 3}")
        job.repository_url = "https://github.com/example/repo.git"
        job.repository_branch = f"study/test-{index // 3}"
        job.base_commit = "a" * 40
    plan.inputs[plan.manifest_path] = file_hash(Path(plan.manifest_path))
    freeze(plan)

    def prepared(source, worktree, url, base, branch, timeout):
        return PreparedRepository(
            source_repo=str(source),
            worktree_path=str(worktree),
            repository_url=url,
            base_commit=base,
            branch=branch,
            default_branch="main",
            default_commit="b" * 40,
            cloned=False,
            created_worktree=True,
        )

    prepare = Mock(side_effect=prepared)
    initialize = Mock(side_effect=AssertionError("Must not initialize a ledger."))
    run = Mock(side_effect=AssertionError("Must not execute trials."))
    monkeypatch.setattr(campaign_runner, "build_campaign_plan", Mock(return_value=plan))
    monkeypatch.setattr(campaign_runner, "prepare_repository", prepare)
    monkeypatch.setattr(campaign_runner, "initialize_ledger", initialize)
    monkeypatch.setattr(campaign_runner, "run_campaign", run)
    assert (
        campaign_runner.main(["prepare-repositories", "--config", "campaign.yaml"]) == 0
    )
    assert prepare.call_count == 2
    record = json.loads(
        (Path(plan.artifact_root) / "repository-preparation.json").read_text(
            encoding="utf-8"
        )
    )
    assert len(record["repositories"]) == 2
    assert not Path(plan.ledger_path).exists()
    initialize.assert_not_called()
    run.assert_not_called()
    plan.jobs[-1].base_commit = None
    freeze(plan)
    prepare.reset_mock()
    with pytest.raises(ValueError, match="pinned base_commit"):
        prepare_campaign_repositories(plan)
    prepare.assert_not_called()


def test_model_campaigns_share_balanced_sources_but_isolate_outputs(ablation_plan):
    sonnet = build_campaign_plan(
        Path(ablation_plan.manifest_path).with_name("campaign-sonnet.yaml")
    )
    assert sonnet.campaign.execution == ablation_plan.campaign.execution
    assert sonnet.campaign.subjects_registry == ablation_plan.campaign.subjects_registry
    assert sonnet.campaign.execution.repair == ablation_plan.campaign.execution.repair
    assert (
        sonnet.campaign.execution.verification
        == ablation_plan.campaign.execution.verification
    )
    assert sonnet.campaign.model != ablation_plan.campaign.model
    assert sonnet.ledger_path != ablation_plan.ledger_path
    assert sonnet.artifact_root != ablation_plan.artifact_root
    assert {job.id for job in sonnet.jobs}.isdisjoint(
        job.id for job in ablation_plan.jobs
    )
    for plan in (ablation_plan, sonnet):
        assert len(plan.jobs) == 30
        assert len({job.slot for job in plan.jobs}) == 10
        assert Counter(job.planning_mode for job in plan.jobs) == {
            "none": 10,
            "generic": 10,
            "grounded": 10,
        }
        assert all(job.blockers for job in plan.jobs)
    assert {job.task_config for job in sonnet.jobs} == {
        job.task_config for job in ablation_plan.jobs
    }
    assert {job.slot: Path(job.task_config).name for job in ablation_plan.jobs} == {
        "task01": "S001-130982.yaml",
        "task02": "S002-67858.yaml",
        "task03": "S003-3123.yaml",
        "task04": "S004-2211.yaml",
        "task05": "S005-8349.yaml",
        "task06": "S011-306.yaml",
        "task07": "S012-1493.yaml",
        "task08": "S009-38032.yaml",
        "task09": "S010-3086.yaml",
        "task10": "S006-5323.yaml",
    }
    assert all(
        Path(job.task_config) in map(Path, plan.inputs)
        for plan in (ablation_plan, sonnet)
        for job in plan.jobs
    )


@pytest.mark.parametrize("mode", ["none", "generic", "grounded"])
def test_ablation_mode_cannot_run_even_if_blockers_are_cleared(
    ablation_plan, tmp_path, mode
):
    job = next(job for job in ablation_plan.jobs if job.planning_mode == mode)
    job = job.model_copy(update={"blockers": []})
    output = tmp_path / "must-not-exist"
    with pytest.raises(ValueError, match="unsupported or blocked"):
        campaign_runner.execute_trial(
            job, ablation_plan, output, "test", threading.Event()
        )
    assert not output.exists()


@pytest.fixture
def referenced_campaign(ablation_plan, tmp_path):
    task = yaml.safe_load(
        Path(ablation_plan.jobs[0].task_config).read_text(encoding="utf-8")
    )
    target = tmp_path / "task.yaml"
    target.write_text(yaml.safe_dump(task), encoding="utf-8")
    return temporary_manifest(
        ablation_plan,
        tmp_path,
        lambda data: data.update(subjects_registry=[str(target)]),
    )


def test_ablation_rejects_partial_or_duplicate_mode_definitions(referenced_campaign):
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    path = Path(data["execution_config"])
    execution = yaml.safe_load(path.read_text(encoding="utf-8"))
    condition = execution["conditions"][0]
    condition["planning_mode"] = None
    path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    with pytest.raises(ValidationError, match="distinct explicit modes"):
        build_campaign_plan(referenced_campaign)
    condition["planning_mode"] = "generic"
    path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    with pytest.raises(ValidationError, match="distinct explicit modes"):
        build_campaign_plan(referenced_campaign)


def test_model_override_is_frozen_and_cannot_reuse_another_models_ledger(
    ablation_plan, tmp_path
):
    override = build_campaign_plan(
        Path(ablation_plan.manifest_path), model_alias="copilot-claude-sonnet-5.5"
    )
    assert override.campaign.model.provider == "CopilotSDK"
    assert override.plan_sha256 != ablation_plan.plan_sha256
    ledger = initialize_ledger(ablation_plan, tmp_path / "pilot.sqlite")
    with pytest.raises(ValueError, match="different frozen plan"):
        initialize_ledger(override, ledger)
    with pytest.raises(ValueError, match="exactly one available-model"):
        build_campaign_plan(
            Path(ablation_plan.manifest_path), model_alias="not-registered"
        )


def test_model_override_preserves_and_validates_sampling_controls(
    ablation_plan, tmp_path
):
    path = temporary_manifest(
        ablation_plan,
        tmp_path,
        lambda data: data["model"].update(alias="gpt-4", seed=1),
    )
    with pytest.raises(ValidationError, match="CopilotSDK"):
        build_campaign_plan(path, model_alias="copilot-gpt-5.3-codex")


def test_shared_conditions_and_task_inputs_are_frozen(referenced_campaign):
    plan = build_campaign_plan(referenced_campaign)
    assert len(plan.jobs) == 3
    task_path = Path(plan.jobs[0].task_config)
    assert {job.task_config for job in plan.jobs} == {str(task_path)}
    task = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    task["issue_context_cutoff"] = "2026-01-01T00:00:00Z"
    task_path.write_text(yaml.safe_dump(task), encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen campaign input"):
        verify_plan_inputs(plan)
    updated = build_campaign_plan(referenced_campaign)
    assert all(
        job.issue_context_cutoff == task["issue_context_cutoff"] for job in updated.jobs
    )
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    execution_path = Path(data["execution_config"])
    execution = yaml.safe_load(execution_path.read_text(encoding="utf-8"))
    execution["conditions"][0]["strictness"] = 0.65
    execution_path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen campaign input"):
        verify_plan_inputs(updated)
    changed = build_campaign_plan(referenced_campaign)
    assert (
        next(
            job for job in changed.jobs if job.condition == "no-plan"
        ).runtime.judging.strictness
        == 0.65
    )
    assert changed.plan_sha256 != plan.plan_sha256


@pytest.mark.parametrize(
    "change", ["missing", "duplicate", "legacy", "missing-profile"]
)
def test_shared_ablation_rejects_invalid_inputs(referenced_campaign, change):
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    if change == "missing":
        data["subjects_registry"][0] = "missing.yaml"
    elif change == "duplicate":
        data["subjects_registry"].append(data["subjects_registry"][0])
    elif change == "missing-profile":
        task_path = Path(data["subjects_registry"][0])
        task = yaml.safe_load(task_path.read_text(encoding="utf-8"))
        task["runtime_profile"] = "missing.yaml"
        task_path.write_text(yaml.safe_dump(task), encoding="utf-8")
    else:
        data["studies"] = []
    referenced_campaign.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises((ValueError, FileNotFoundError)):
        build_campaign_plan(referenced_campaign)


def test_shared_plan_expands_every_task_arm_and_repetition(ablation_plan, tmp_path):
    path = temporary_manifest(
        ablation_plan,
        tmp_path,
        lambda data: data["execution"].update(repetitions=2),
    )
    plan = build_campaign_plan(path)
    assert len(plan.jobs) == 60
    assert len({job.slot for job in plan.jobs}) == 10
    blocks = {}
    for job in plan.jobs:
        blocks.setdefault((job.slot, job.repetition), set()).add(job.planning_mode)
    assert len(blocks) == 20
    assert all(modes == {"none", "generic", "grounded"} for modes in blocks.values())
    assert not list(tmp_path.rglob("*-plan.yaml"))


@pytest.mark.parametrize(
    "field,value",
    [
        ("ai_use_approved", True),
        ("paraphrases_file", "paraphrases.json"),
    ],
)
def test_removed_task_fields_are_rejected(field, value):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SubjectBinding.model_validate({field: value})


def test_task_profiles_are_preserved_overridden_and_frozen(referenced_campaign):
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    directory = referenced_campaign.parent
    task = yaml.safe_load(
        Path(data["subjects_registry"][0]).read_text(encoding="utf-8")
    )
    execution_path = Path(data["execution_config"])
    execution = yaml.safe_load(execution_path.read_text(encoding="utf-8"))
    execution.pop("repair")
    execution.pop("verification")
    execution["conditions"] = [{"id": "collect", "worker": "mcp_supervised"}]
    data["subjects_registry"] = []
    profiles = []
    for index in (1, 2):
        runtime = SweMcpConfig()
        runtime.planning.max_steps = index + 4
        runtime.execution.repair_agent_max_seconds = index * 100
        profile = directory / f"runtime-{index}.yaml"
        profile.write_text(
            yaml.safe_dump(runtime.model_dump(mode="json")), encoding="utf-8"
        )
        profiles.append(profile)
        task.update(
            issue_url=f"{task['repository_url']}/issues/{index}",
            runtime_profile=str(profile),
        )
        task_path = directory / f"task-{index}.yaml"
        task_path.write_text(yaml.safe_dump(task), encoding="utf-8")
        data["subjects_registry"].append(str(task_path))
    execution_path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    referenced_campaign.write_text(yaml.safe_dump(data), encoding="utf-8")
    plan = build_campaign_plan(referenced_campaign)
    assert len(plan.jobs) == 2
    assert [job.runtime.execution.repair_agent_max_seconds for job in plan.jobs] == [
        100,
        200,
    ]
    assert all(str(profile) in plan.inputs for profile in profiles)
    assert Path(plan.ledger_path) == Path(plan.artifact_root) / "ledger.sqlite"

    execution["repair"] = {"repair_agent_max_seconds": 300}
    execution_path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    updated = build_campaign_plan(referenced_campaign)
    assert [job.runtime.execution.repair_agent_max_seconds for job in updated.jobs] == [
        300,
        300,
    ]
    assert [job.runtime.planning.max_steps for job in updated.jobs] == [5, 6]
    profiles[0].write_text("planning: {max_steps: 7}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen campaign input"):
        verify_plan_inputs(updated)


def test_duplicate_anchors_in_different_files_require_repetitions(referenced_campaign):
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    task = yaml.safe_load(
        Path(data["subjects_registry"][0]).read_text(encoding="utf-8")
    )
    task["repository_url"] += ".git"
    task["issue_url"] += "/"
    duplicate = referenced_campaign.with_name("duplicate-task.yaml")
    duplicate.write_text(yaml.safe_dump(task), encoding="utf-8")
    data["subjects_registry"].append(str(duplicate))
    referenced_campaign.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate tasks"):
        build_campaign_plan(referenced_campaign)


@pytest.mark.parametrize(
    "change,message",
    [
        (lambda data: data["conditions"].append(data["conditions"][0]), "unique"),
        (lambda data: data.update(conditions=[]), "at least 1"),
        (lambda data: data.update(variants=["original", "original"]), "unique"),
    ],
)
def test_invalid_shared_execution_is_rejected(referenced_campaign, change, message):
    data = yaml.safe_load(referenced_campaign.read_text(encoding="utf-8"))
    path = Path(data["execution_config"])
    execution = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(execution)
    path.write_text(yaml.safe_dump(execution), encoding="utf-8")
    with pytest.raises(ValidationError, match=message):
        build_campaign_plan(referenced_campaign)
