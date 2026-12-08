from __future__ import annotations

import hashlib
import json
import multiprocessing
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.experiments.p1_retrieval_pilot import (
    PilotConfig,
    RankedFile,
    _strategy_worker,
    materialize_snapshot,
    measure_strategy,
    pack_context,
    resolve_reference,
    run_pilot,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def pilot(tmp_path: Path) -> tuple[Path, PilotConfig]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    (repo / "WidgetRegistry.cs").write_text(
        "class WidgetRegistry { }\n", encoding="utf-8"
    )
    (repo / "Other.cs").write_text("class Other { }\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "Excluded.cs").write_text(
        "class WidgetRegistry {}", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=P1 test",
        "-c",
        "user.email=p1@example.invalid",
        "-c",
        "commit.gpgSign=false",
        "commit",
        "--quiet",
        "-m",
        "P1 test fixture\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
    )
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "WidgetRegistry.cs").write_text(
        "changed working-tree content", encoding="utf-8"
    )
    (repo / "UntrackedSolution.cs").write_text(
        "class WidgetRegistry {}", encoding="utf-8"
    )
    config = PilotConfig(
        schema_version=1,
        pilot_id="test-p1",
        purpose="instrumentation_only",
        source_task_config="task.yaml",
        source_report="source.json",
        issue_url="https://github.com/example/project/issues/1",
        repo_path=str(repo),
        base_commit=base,
        query="WidgetRegistry fails",
        query_evidence="cached_title_only_pre_solution_status_unverified",
        strategies=["filename"],
        order_seed=1,
        context_budgets_bytes=[16, 64, 512],
        per_file_context_bytes=128,
        max_context_files=20,
        strategy_timeout_seconds=30,
        total_timeout_seconds=120,
        git_timeout_seconds=10,
        max_snapshot_bytes=1024,
        max_candidate_files=5,
        artifact_root="artifacts",
        planning_enabled=False,
    )
    path = tmp_path / "pilot.yaml"
    path.write_text(yaml.safe_dump(config.model_dump()), encoding="utf-8")
    (tmp_path / "task.yaml").write_text(
        yaml.safe_dump({
            "issue_url": config.issue_url,
            "repository_url": config.issue_url.split("/issues/")[0],
            "runtime_profile": "swe_mcp_config.yaml",
        }),
        encoding="utf-8",
    )
    (tmp_path / "source.json").write_text(
        json.dumps(
            {
                "issue": {"title": config.query, "url": config.issue_url},
                "diff": "A historical solution must not enter retrieval.",
            }
        ),
        encoding="utf-8",
    )
    return path, config


def test_snapshot_uses_exact_base_blobs_not_working_tree(pilot, tmp_path):
    _, config = pilot
    destination = tmp_path / "snapshot"
    destination.mkdir()
    manifest = materialize_snapshot(config, destination, time.perf_counter() + 30)

    assert {entry.path for entry in manifest} == {"WidgetRegistry.cs", "Other.cs"}
    assert (
        destination / "WidgetRegistry.cs"
    ).read_text() == "class WidgetRegistry { }\n"
    assert not (destination / "UntrackedSolution.cs").exists()
    assert not (destination / "docs").exists()
    assert (
        Path(config.repo_path) / "WidgetRegistry.cs"
    ).read_text() == "changed working-tree content"


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_candidate_files", 1),
        ("max_snapshot_bytes", 1),
    ],
)
def test_snapshot_caps_are_enforced(pilot, tmp_path, field, value):
    _, config = pilot
    config = PilotConfig.model_validate({**config.model_dump(), field: value})
    with pytest.raises(ValueError, match="approved snapshot cap"):
        materialize_snapshot(config, tmp_path / "snapshot", time.perf_counter() + 30)


def test_invalid_base_fails_without_current_tree_fallback(pilot, tmp_path):
    _, config = pilot
    config = config.model_copy(update={"base_commit": "f" * 40})
    with pytest.raises(subprocess.CalledProcessError):
        materialize_snapshot(config, tmp_path / "snapshot", time.perf_counter() + 30)


def test_utf8_context_prefix_obeys_exact_byte_budget(tmp_path):
    (tmp_path / "file.cs").write_text("ééa", encoding="utf-8")
    hit = RankedFile(
        path="file.cs", score=1, relative_score=1, selected=True, reasons=[]
    )
    header = b"\n### file.cs\n"
    context = pack_context(tmp_path, [hit], len(header) + 3, 100, 20)

    assert context["code_context_bytes"] == len(header) + 2
    assert (
        context["code_context_sha256"]
        == hashlib.sha256(header + "é".encode()).hexdigest()
    )
    assert context["files"][0]["included_source_bytes"] == 2
    assert context["files"][0]["truncated"] is True


def test_context_caps_and_empty_rankings(tmp_path):
    (tmp_path / "file.cs").write_text("abcdefghij", encoding="utf-8")
    hit = RankedFile(
        path="file.cs", score=1, relative_score=1, selected=True, reasons=[]
    )
    assert pack_context(tmp_path, [], 100, 100, 20)["code_context_bytes"] == 0
    assert (
        pack_context(tmp_path, [hit], 100, 4, 20)["files"][0]["included_source_bytes"]
        == 4
    )
    assert pack_context(tmp_path, [hit], 1, 100, 20)["files"] == []


@pytest.mark.parametrize(
    "update",
    [
        {"planning_enabled": True},
        {"strategies": ["filename", "filename"]},
        {"context_budgets_bytes": [0]},
        {"context_budgets_bytes": [16, 16]},
        {"total_timeout_seconds": 601},
        {"strategy_timeout_seconds": 121},
    ],
)
def test_configuration_rejects_unapproved_execution(pilot, update):
    _, config = pilot
    with pytest.raises(ValidationError):
        PilotConfig.model_validate({**config.model_dump(), **update})


def test_worker_timeout_is_explicit_and_repeat_is_not_run(tmp_path):
    results = measure_strategy(
        "filename", tmp_path, "WidgetRegistry", [], 0.001, time.perf_counter() + 30
    )
    assert [result.status for result in results] == ["timed_out", "not_started"]
    assert all(result.elapsed_seconds is None for result in results)


def test_exhausted_total_budget_does_not_start_worker(tmp_path):
    results = measure_strategy(
        "filename", tmp_path, "query", [], 1, time.perf_counter() - 1
    )
    assert [result.status for result in results] == ["not_started", "not_started"]


@pytest.mark.parametrize("name", ["filename", "tfidf", "ast", "graph_memory", "hybrid"])
def test_strategies_repeat_deterministically_on_the_same_snapshot(
    pilot, tmp_path, name
):
    _, config = pilot
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    manifest = materialize_snapshot(config, snapshot, time.perf_counter() + 30)
    receiver, sender = multiprocessing.get_context("spawn").Pipe(duplex=True)
    try:
        receiver.send("repeat")
        _strategy_worker(
            sender, name, snapshot, config.query, [entry.path for entry in manifest]
        )
        first, repeat = receiver.recv(), receiver.recv()
        assert first["ranked_files"] == repeat["ranked_files"]
        assert first["status"] == repeat["status"] == "completed"
        assert repeat["construction_seconds"] == 0
    finally:
        sender.close()
        receiver.close()


def test_run_records_measurements_without_claiming_accuracy_or_planning(pilot):
    path, config = pilot
    result_path = run_pilot(path)
    report = json.loads(result_path.read_text(encoding="utf-8"))

    assert report["execution_status"] == "completed_instrumentation_only"
    assert report["scientific_status"] == "unqualified"
    assert report["model_calls"] == report["downloads"] == 0
    assert report["source_task_binding"]["issue_url"] == config.issue_url
    assert report["candidate_count"] == 2
    assert len(report["measurements"]) == 2
    first, repeat = report["measurements"]
    assert first["ranked_files"] == repeat["ranked_files"]
    assert first["contexts"] == repeat["contexts"]
    assert first["elapsed_seconds"] >= 0
    assert len(first["contexts"]) == 3
    for context in first["contexts"]:
        assert context["code_context_bytes"] <= context["budget_bytes"]
    assert "precision" not in report and "recall" not in report
    assert resolve_reference(path, config.artifact_root).is_dir()
    assert (result_path.parent / "timings.csv").is_file()
    assert (result_path.parent / "snapshot-manifest.json").is_file()
    assert (
        hashlib.sha256(
            (result_path.parent / "snapshot-manifest.json").read_bytes()
        ).hexdigest()
        == report["snapshot_manifest_sha256"]
    )
    assert (
        hashlib.sha256(
            (result_path.parent / "runner-source.py").read_bytes()
        ).hexdigest()
        == report["runner_sha256"]
    )


def test_failed_run_persists_error_not_success(pilot):
    path, config = pilot
    config = config.model_copy(update={"base_commit": "f" * 40})
    path.write_text(yaml.safe_dump(config.model_dump()), encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        run_pilot(path)
    result_path = (
        next(resolve_reference(path, config.artifact_root).glob("*")) / "results.json"
    )
    report = json.loads(result_path.read_text(encoding="utf-8"))
    assert report["execution_status"] == "error"
    assert report["measurements"] == []


def test_query_must_match_cached_title(pilot):
    path, config = pilot
    config = config.model_copy(update={"query": "A different query"})
    path.write_text(yaml.safe_dump(config.model_dump()), encoding="utf-8")
    with pytest.raises(ValueError, match="archived issue title/URL"):
        run_pilot(path)
