from __future__ import annotations

import csv
import json
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.evaluation.pipeline_metrics import build_pipeline_metrics, trace_path
from src.experiments import issue_mcp_experiment as experiment
from src.models.localizer.models import LocalizationHit, LocalizerResult
from src.models.swe_config import SweMcpConfig
from src.report.experiment_report_writer import metrics_rows, write_file_trace_csv
from src.service.localizer.orchestrator import RepositoryIssueLocalizer


def _step(path="a.cs", action="modify"):
    return {
        "step_id": path,
        "target_file": path,
        "symbol": "A",
        "action": action,
        "start_line": 1,
        "end_line": 1,
        "requirement_ids": ["R1"],
        "depends_on": [],
        "validation": ["Check requirement R1"],
    }


def _inputs():
    return {
        "localization": LocalizerResult(
            selected_files=["a.cs", "same.cs"],
            details=[{"path": "a.cs", "score": 1.0, "reasons": ["match"]}],
            candidate_count=4,
            elapsed_seconds=0.5,
            scope_status="pinned_base",
            scope_base_ref="base",
        ),
        "localized_files": ["a.cs", "same.cs"],
        "baseline": {"a.cs": "old", "same.cs": "same", "repair.cs": "old-repair"},
        "initial": {"a.cs": "initial", "same.cs": "same"},
        "final": {"a.cs": "final", "same.cs": "same", "repair.cs": "repaired"},
        "baseline_status": {},
        "plan": {
            "implementation_plan": [_step(), _step("planned.cs", "create")],
            "llm_prompt": "caf\u00e9",
        },
        "apply_results": {"a.cs": {"apply_outcome": "modified"}, "same.cs": {}},
        "repair_rounds": [
            {
                "attempt": 1,
                "repaired_files": ["a.cs", "repair.cs"],
                "candidate_accepted": False,
            }
        ],
        "verification": {
            "enabled": True,
            "testability_gate": {"build_status": "pass", "test_status": "pass"},
        },
        "historical_files": ["a.cs", "docs/reference-only.md"],
        "historical_status": "post_execution_historical_file_inventory",
        "stage_seconds": {"planning": 0.25},
        "planning_input_files": ["a.cs", "same.cs"],
        "planning_input_bytes": 7,
        "issue_prompt": "Issue",
        "context_payload_bytes": 20,
    }


def test_per_file_trace_keeps_planning_repair_and_reference_only_files():
    result = build_pipeline_metrics(**_inputs())
    files = {row["path"]: row for row in result["files"]}
    assert files["a.cs"]["localized"] is files["a.cs"]["planned"] is True
    assert files["a.cs"]["initial_changed"] is files["a.cs"]["repair_changed"] is True
    assert files["a.cs"]["final_changed"] is True
    assert files["repair.cs"]["localized"] is files["repair.cs"]["planned"] is False
    assert files["repair.cs"]["generation_attempted"] is False
    assert files["repair.cs"]["repair_changed"] is True
    assert files["planned.cs"]["planned"] is True
    assert files["planned.cs"]["generation_attempted"] is False
    assert files["docs/reference-only.md"]["historical_changed"] is True
    assert files["docs/reference-only.md"]["final_changed"] is None
    assert result["summary"]["changed_file_localizer_capture"] == 0.5
    assert result["summary"]["changed_file_planner_capture"] == 0.5
    assert result["summary"]["historical_file_localizer_overlap"] == 0.5
    assert all(
        row["correctness_status"] == "not_independently_assessed"
        for row in files.values()
    )
    assert result["planning"]["reported_plan_prompt_bytes"] == 5
    assert result["planning"]["model_token_usage"] is None


def test_failed_generation_and_restored_changes_are_not_called_corrected():
    inputs = _inputs()
    inputs["final"]["a.cs"] = "old"
    inputs["apply_results"]["same.cs"] = {"error": "invalid generation"}
    result = build_pipeline_metrics(**inputs)
    files = {row["path"]: row for row in result["files"]}
    assert files["a.cs"]["initial_changed"] is True
    assert files["a.cs"]["final_changed"] is False
    assert files["a.cs"]["repair_changed"] is True
    assert files["same.cs"]["generation_error"] == "invalid generation"
    assert files["same.cs"]["final_changed"] is False


def test_unknown_baseline_disables_generated_change_capture_denominator():
    inputs = _inputs()
    inputs["baseline_status"]["a.cs"] = "git_read_failed"
    result = build_pipeline_metrics(**inputs)
    a = next(row for row in result["files"] if row["path"] == "a.cs")
    assert a["baseline_sha256"] is a["final_changed"] is None
    assert result["summary"]["final_change_unknown_files"] == 1
    assert result["summary"]["changed_file_localizer_capture"] is None
    assert result["summary"]["changed_file_planner_capture"] is None


def test_missing_plan_reference_and_empty_changes_stay_undefined():
    inputs = _inputs()
    inputs.update(plan={}, historical_files=None, initial=None, repair_rounds=[])
    inputs["final"] = dict(inputs["baseline"])
    result = build_pipeline_metrics(**inputs)
    assert all(row["planned"] is None for row in result["files"])
    assert all(row["initial_sha256"] is None for row in result["files"])
    assert result["summary"]["changed_file_localizer_capture"] is None
    assert result["summary"]["changed_file_planner_capture"] is None
    assert result["summary"]["historical_file_localizer_overlap"] is None


def test_empty_final_source_is_a_real_change_not_a_fallback():
    inputs = _inputs()
    inputs["final"]["a.cs"] = ""
    result = build_pipeline_metrics(**inputs)
    a = next(row for row in result["files"] if row["path"] == "a.cs")
    assert a["final_changed"] is True
    assert a["final_sha256"] is not None


def test_empty_created_source_is_a_presence_change():
    inputs = _inputs()
    inputs["baseline"]["created.py"] = ""
    inputs["baseline_status"]["created.py"] = "absent_at_base"
    inputs["final"]["created.py"] = ""
    inputs["repair_rounds"].append({"repaired_files": ["created.py"]})
    result = build_pipeline_metrics(**inputs)
    created = next(row for row in result["files"] if row["path"] == "created.py")
    assert created["final_changed"] is True
    assert created["repair_changed"] is True


def test_path_normalization_includes_non_source_reference_files():
    assert trace_path(r".\docs\reference.md") == "docs/reference.md"
    for path in ("../outside.cs", r"C:\outside.cs", ""):
        with pytest.raises(ValueError):
            trace_path(path)
    inputs = _inputs()
    inputs["baseline"] = {"a.cs": "old", r".\a.cs": "same"}
    with pytest.raises(ValueError, match="Duplicate canonical"):
        build_pipeline_metrics(**inputs)


def test_file_csv_keeps_unknown_cells_and_plan_identifiers(tmp_path):
    result = build_pipeline_metrics(**_inputs())
    path = tmp_path / "files.csv"
    write_file_trace_csv(path, result["files"])
    with path.open(encoding="utf-8", newline="") as handle:
        rows = {row["path"]: row for row in csv.DictReader(handle)}
    assert json.loads(rows["a.cs"]["plan_step_ids"]) == ["a.cs"]
    assert rows["docs/reference-only.md"]["final_changed"] == ""
    assert rows["a.cs"]["correctness_status"] == "not_independently_assessed"


def test_localizer_measures_each_configured_scorer_once(tmp_path):
    class Strategy:
        def __init__(self, name, hits):
            self.name, self.hits, self.calls = name, hits, 0

        def score(self, *args):
            self.calls += 1
            return self.hits

    hit = Strategy("hit", {"a.cs": LocalizationHit(path="a.cs", score=1)})
    empty = Strategy("empty", {})
    result = RepositoryIssueLocalizer(
        strategies=[hit, empty], strategy_weights={"hit": 0.75}
    ).localize(tmp_path, "issue", ["a.cs"])
    assert result.selected_files == ["a.cs"]
    assert hit.calls == empty.calls == 1
    assert result.candidate_count == 1
    assert result.elapsed_seconds >= 0
    assert [row.hit_count for row in result.strategy_measurements] == [1, 0]
    assert result.strategy_measurements[0].weight == 0.75
    assert all(row.elapsed_seconds >= 0 for row in result.strategy_measurements)


def test_empty_localizer_records_an_observed_empty_scope(tmp_path):
    result = RepositoryIssueLocalizer(strategies=[]).localize(tmp_path, "issue")
    assert result.candidate_count == 0
    assert result.elapsed_seconds >= 0
    assert result.strategy_measurements == []


@pytest.mark.parametrize("skip_verification", [False, True])
@pytest.mark.parametrize("inventory_failure", [False, True])
@pytest.mark.parametrize("skip_semantic_similarity", [False, True])
def test_main_cli_traces_real_workflow_boundaries_with_mocked_external_services(
    tmp_path: Path,
    monkeypatch,
    skip_verification,
    inventory_failure,
    skip_semantic_similarity,
):
    _exercise_main_cli_workflow(
        tmp_path, monkeypatch, skip_verification, inventory_failure,
        skip_semantic_similarity,
    )


@pytest.mark.parametrize("test_status,verdict", [("fail", "rejected"), ("warning", "risky")])
def test_final_reports_keep_metrics_despite_failed_verification_or_quality_and_analyzer(
    tmp_path, monkeypatch, test_status, verdict,
):
    _exercise_main_cli_workflow(
        tmp_path, monkeypatch, False, False, True,
        test_status=test_status, verdict=verdict, structural_failure=True,
    )
    report = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert report["testability_gate"]["test_status"] == test_status
    assert report["mcp"]["judgement"]["overall_verdict"] == verdict
    assert report["metrics"]["design_quality"]["structural"]["status"] == "unavailable"
    assert report["metrics"]["modified"]["complexity"]["cyclomatic_complexity"] >= 1
    assert report["metrics"]["modified"]["readability"]["buse_weimer_proxy"] == 0.5
    assert "cannot compile" in (tmp_path / "run.log").read_text(encoding="utf-8")
    assert (tmp_path / "run.csv").stat().st_size > 0
    assert (tmp_path / "run.md").stat().st_size > 0


def _exercise_main_cli_workflow(
    tmp_path, monkeypatch, skip_verification, inventory_failure, skip_semantic_similarity,
    *, test_status="pass", verdict="acceptable", structural_failure=False,
):
    selected = LocalizerResult(
        selected_files=["a.cs"],
        details=[{"path": "a.cs", "score": 1.0, "reasons": []}],
        candidate_count=3,
        elapsed_seconds=0.1,
        scope_status="pinned_base",
        scope_base_ref="base",
    )
    git_reads = []
    tool_calls = []
    structural_sources = []
    similarity_requests = []
    (tmp_path / "repair.cs").write_text("repair-base", encoding="utf-8")

    class GitHub:
        api_base = "https://api.github.com"
        authenticated = False

        def __init__(self, **kwargs):
            pass

        def fetch_issue(self, *args):
            return {
                "title": "Fix A",
                "body": "A fails; preserve compatibility.",
                "state": "open",
                "html_url": "https://github.com/example/project/issues/1",
            }

        def fetch_issue_comments(self, *args, **kwargs):
            return []

        def detect_linked_pr(self, *args):
            return None

    class Localizer:
        DEFAULT_MIN_RELATIVE_SCORE = 0.5

        def __init__(self, **kwargs):
            self.strategies = []
            self.min_relative_score = 0.5

    class Session:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(tools=[])

        async def call_tool(self, name, arguments):
            tool_calls.append(name)
            if name == "plan_swe_code_change":
                assert not any("historical" in " ".join(args) for args in git_reads)
                assert arguments["baseline_code_by_file"]["tests/A.Tests.cs"] == "test-base"
                payload = {
                    "implementation_plan": [
                        _step(), _step("planned.cs", "create"),
                        _step("tests/A.Tests.cs"), _step("support.cs", "reuse"),
                    ]
                }
            elif name == "build_swe_code_context":
                payload = {"swe_summary": "Preserve compatibility"}
            elif name == "apply_plan_swe_code_change":
                payload = {"generated_code": "initial", "apply_outcome": "modified"}
            elif name == "verify_testability_gate":
                payload = {
                    "enabled": True,
                    "testability_gate": {
                        "build_status": "pass",
                        "test_status": test_status,
                        "reason": "Mock gate",
                    },
                    "build": {"status": "pass"},
                    "test": {"status": test_status},
                }
            elif name == "judge_swe_code_change":
                payload = {"overall_verdict": verdict}
            else:
                raise AssertionError(f"Unexpected mocked tool: {name}")
            return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(payload))])

    @asynccontextmanager
    async def transport(*args):
        yield None, None

    @contextmanager
    def base_snapshot(*args):
        yield tmp_path

    async def repair(**kwargs):
        kwargs["generated_code_by_file"].update(
            {"a.cs": "final", "repair.cs": "repaired"}
        )
        gate = await kwargs["run_gate"](kwargs["generated_code_by_file"])
        return gate, [{"attempt": 1, "repaired_files": ["a.cs", "repair.cs"]}]

    def git(repo, args):
        git_reads.append(args)
        return "base" if args == ["show", "base:a.cs"] else "historical-content"

    def inventory(args, **kwargs):
        assert "judge_swe_code_change" in tool_calls
        assert "--no-renames" in args and "-z" in args
        if inventory_failure:
            raise experiment.subprocess.CalledProcessError(1, args)
        return SimpleNamespace(stdout="a.cs\0missed.cs\0docs/reference.md\0")

    class Evaluator:
        def __init__(self, *, readability_model=None, source_scope_policy=None):
            self.readability_model = readability_model
            self.source_scope_policy = source_scope_policy

        def evaluate_all(self, **kwargs):
            similarity_requests.append(kwargs["compute_semantic_similarity"])
            return {
                "complexity": {"cognitive_complexity": 1, "cyclomatic_complexity": 1},
                "intent_adherence": {
                    "requirements_coverage": {"coverage": 0.5},
                    "test_pass_rate": {"rate": None},
                },
                "readability": {"buse_weimer_proxy": 0.5},
            }

    def structural(config, repo, base, original, modified, logs, **kwargs):
        structural_sources.append(dict(modified))
        if structural_failure:
            raise RuntimeError("Structural analyzer cannot compile this candidate.")
        return {"status": "not-run", "reason": "Mocked structural collection"}

    monkeypatch.setattr(experiment, "GitHubIssueClient", GitHub)
    monkeypatch.setattr(experiment, "ClientSession", Session)
    monkeypatch.setattr(experiment, "stdio_client", transport)
    monkeypatch.setattr(experiment, "_base_ref_worktree", base_snapshot)
    monkeypatch.setattr(experiment, "repair_with_agent", repair)
    monkeypatch.setattr(experiment, "_run_git", git)
    monkeypatch.setattr(experiment.subprocess, "run", inventory)
    monkeypatch.setattr(experiment, "RepositoryIssueLocalizer", Localizer)
    monkeypatch.setattr(experiment, "_localize_at_base_ref", lambda **kw: selected)
    monkeypatch.setattr(
        experiment, "_planning_support_at_base_ref",
        lambda *args: {"tests/A.Tests.cs": "test-base", "support.cs": "support-base"},
    )
    monkeypatch.setattr(experiment.SweMcpConfig, "load", lambda *args: SweMcpConfig())
    monkeypatch.setattr(experiment, "ExperimentMetricsEvaluator", Evaluator)
    monkeypatch.setattr(experiment, "_collect_structural_block", structural)
    monkeypatch.setattr(experiment, "load_dotenv", lambda *args: None)
    args = [
        "--issue-url",
        "https://github.com/example/project/issues/1",
        "--repo-path",
        str(tmp_path),
        "--base-ref",
        "base",
        "--head-ref",
        "historical",
        "--out-json",
        str(tmp_path / "run.json"),
        "--out-md",
        str(tmp_path / "run.md"),
        "--out-csv",
        str(tmp_path / "run.csv"),
        "--out-log",
        str(tmp_path / "run.log"),
    ]
    if skip_verification:
        args.append("--skip-verification-gate")
    if skip_semantic_similarity:
        args.append("--skip-semantic-similarity")
    assert experiment.main(args) == 0
    assert similarity_requests == [not skip_semantic_similarity] * 2
    report_settings = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))[
        "run_config"
    ]["metrics"]
    assert report_settings["semantic_similarity_status"] == (
        "disabled-by-request" if skip_semantic_similarity else "enabled"
    )
    assert report_settings["semantic_similarity_model"] == (
        None if skip_semantic_similarity else "microsoft/codebert-base"
    )
    assert structural_sources[0]["a.cs"] == (
        "initial" if skip_verification else "final"
    )
    report = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    pipeline = report["metrics"]["pipeline"]
    files = {row["path"]: row for row in pipeline["files"]}
    assert (
        selected.selected_files
        == report["subject"]["localizer"]["selected_files"]
        == ["a.cs"]
    )
    assert set(pipeline["planning"]["input_files"]) == {
        "a.cs", "tests/A.Tests.cs", "support.cs",
    }
    assert files["tests/A.Tests.cs"]["generation_attempted"] is True
    assert files["tests/A.Tests.cs"]["localized"] is False
    assert files["support.cs"]["generation_attempted"] is False
    assert (
        files["a.cs"]["initial_sha256"] != files["a.cs"]["final_sha256"]
        if not skip_verification
        else files["a.cs"]["initial_sha256"] == files["a.cs"]["final_sha256"]
    )
    if inventory_failure:
        assert (
            pipeline["historical_reference_status"]
            == "historical_file_inventory_failed"
        )
        assert pipeline["summary"]["historical_file_localizer_overlap"] is None
    else:
        assert files["missed.cs"]["historical_changed"] is True
        assert files["missed.cs"]["localized"] is False
    assert files["planned.cs"]["planned"] is True
    assert files["planned.cs"]["generation_attempted"] is False
    if skip_verification:
        assert pipeline["stage_seconds"]["verification_and_repair"] is None
        assert pipeline["verification_calls"] == []
    else:
        assert files["repair.cs"]["localized"] is False
        assert files["repair.cs"]["repair_changed"] is True
        assert "+final" in report["diff"]["generated_unified_diff_by_file"]["a.cs"]
        assert (
            "+initial" not in report["diff"]["generated_unified_diff_by_file"]["a.cs"]
        )
        assert len(pipeline["verification_calls"]) == 2
    assert pipeline["stage_seconds"]["planning"] >= 0
    assert pipeline["stage_seconds"]["generation"] >= 0
    assert files["a.cs"]["generation_elapsed_seconds"] >= 0
    assert (tmp_path / "run.files.csv").is_file()
    assert "Changed is not corrected" in (tmp_path / "run.md").read_text(
        encoding="utf-8"
    )
    rows = metrics_rows(report)
    assert any(row["dimension"] == "Pipeline file lifecycle" for row in rows)
    total = next(row for row in rows if row["metric"] == "runner processing elapsed")
    assert total["modified"] >= 0


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("baseline", {"a.cs": 1}, "source must be text"),
        ("plan", {"implementation_plan": "invalid"}, "must be a list"),
    ],
)
def test_invalid_trace_inputs_fail_explicitly(field, value, message):
    inputs = _inputs()
    inputs[field] = value
    with pytest.raises(ValueError, match=message):
        build_pipeline_metrics(**inputs)


def test_clean_output_removes_old_file_trace_before_failed_execution(
    tmp_path, monkeypatch
):
    old_trace = tmp_path / "run.files.csv"
    old_trace.write_text("old trace", encoding="utf-8")
    monkeypatch.setattr(experiment, "load_dotenv", lambda *args: None)

    def fail(args):
        raise ValueError("Execution blocked")

    monkeypatch.setattr(experiment, "_run_experiment", fail)
    with pytest.raises(ValueError, match="Execution blocked"):
        experiment.main(
            [
                "--issue-url",
                "https://github.com/example/project/issues/1",
                "--repo-path",
                str(tmp_path),
                "--out-csv",
                str(tmp_path / "run.csv"),
                "--out-json",
                str(tmp_path / "run.json"),
                "--out-md",
                str(tmp_path / "run.md"),
                "--out-log",
                str(tmp_path / "run.log"),
                "--clean-output",
            ]
        )
    assert not old_trace.exists()


def test_file_trace_output_collision_fails_before_overwriting(tmp_path, monkeypatch):
    existing = tmp_path / "run.files.csv"
    existing.write_text("existing JSON", encoding="utf-8")
    monkeypatch.setattr(experiment, "load_dotenv", lambda *args: None)
    with pytest.raises(ValueError, match="collides"):
        experiment.main(
            [
                "--issue-url",
                "https://github.com/example/project/issues/1",
                "--repo-path",
                str(tmp_path),
                "--out-csv",
                str(tmp_path / "run.csv"),
                "--out-json",
                str(existing),
                "--clean-output",
            ]
        )
    assert existing.read_text(encoding="utf-8") == "existing JSON"
