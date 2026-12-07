import hashlib
import json
import subprocess
from unittest.mock import Mock

import pytest

from src.experiments.human_reference import (
    _legacy_scores,
    compare_human_reference,
    main,
    preflight_reference,
)

def test_scoped_reference_scores_production_without_discarding_rejected_tests():
    from src.evaluation.metrics.source_metrics import BuseWeimerModel
    from src.evaluation.metrics.source_scopes import SourceScopePolicy
    from src.experiments.human_reference import _source_scores

    model = Mock(spec=BuseWeimerModel)
    model.csharp_parser = None
    model.jar_sha256 = "registered"
    model.source_url = "registered-source"
    model.predict.side_effect = lambda snippets: [.5] * len(snippets)
    scores, evidence = _source_scores({
        "src/A.java": "class A { int f() { return 1; } }",
        "tests/B.java": "class B { void broken(",
    }, model, SourceScopePolicy(
        policy_id="java", rules={"src/": "production", "tests/": "test"}
    ))
    assert scores["cyclomatic_complexity"] == 1
    assert scores["buse_weimer"] == .5
    assert evidence["complexity"]["cyclomatic_complexity"] is None
    assert evidence["source_scopes"]["scopes"]["test"]["complexity"]["cyclomatic_complexity"] is None


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()


def commit(repo, message):
    git(repo, "add", ".")
    git(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        message,
    )
    return git(repo, "rev-parse", "HEAD")


def archived(scores):
    return {
        "complexity": {
            name: scores[name]
            for name in ("cyclomatic_complexity", "cognitive_complexity")
        },
        "readability": {"buse_weimer_proxy": scores["readability_proxy"]},
    }


@pytest.fixture
def history(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "core.autocrlf", "false")
    before = "\n\n    class C {\n int F(int x) { return x; }\n" + "\n" * 20 + "}\n\n"
    after = before.replace("return x;", "if (x > 0) return x; return 0;")
    (repo / "A.cs").write_text(before, newline="\n")
    (repo / "Other.cs").write_text("class Other {}\n", newline="\n")
    base = commit(repo, "base")
    unrelated = before + "// unrelated later change\n"
    (repo / "A.cs").write_text(unrelated, newline="\n")
    commit(repo, "intervening change outside the fix hunk")
    (repo / "A.cs").write_text(after + "// unrelated later change\n", newline="\n")
    (repo / "Other.cs").write_text("class Other { int unrelated; }\n", newline="\n")
    head = commit(repo, "human fix")
    report = {
        "run": {"execution_id": "fixture"},
        "issue": {"url": "https://github.com/example/repo/issues/1"},
        "testability_gate": {"build_status": "pass", "test_status": "fail"},
        "subject": {
            "repo_path": str(repo),
            "base_ref": base,
            "head_ref": head,
            "linked_pr_number": 2,
            "target_files": ["A.cs"],
        },
        "metrics": {
            "original": archived(_legacy_scores({"A.cs": before})),
            "modified": archived(_legacy_scores({"A.cs": after})),
        },
    }
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return repo, path, report, before, after


def test_replays_only_human_fix_on_same_baseline_without_touching_worktree(
    history, monkeypatch
):
    repo, path, report, before, after = history
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.autocrlf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    (repo / "A.cs").write_text("uncommitted user work\n")
    status = git(repo, "status", "--porcelain")
    result = compare_human_reference(path)
    assert git(repo, "status", "--porcelain") == status
    assert (repo / "A.cs").read_text() == "uncommitted user work\n"
    assert result["comparison"][0]["human_delta"] == 1
    assert all(row["same_numeric_direction"] for row in result["comparison"])
    assert result["scope"]["human_changed_paths_outside_scope"] == ["Other.cs"]
    assert result["ai_source_status"] == "reported_only_final_sources_not_captured"
    assert result["per_file_diagnostics"][0]["ai"] is None
    assert (
        result["per_file_diagnostics"][0]["human_source_sha256"]
        == hashlib.sha256(after.encode()).hexdigest()
    )
    assert result["reference"]["quality_ground_truth"] is False
    assert result["ai_verification_as_reported"]["test_status"] == "fail"
    assert result["reference"]["human_verification"] == "not_run"


def test_full_reference_preflight_rejects_missing_intervening_files(history):
    repo, _, report, _, _ = history
    (repo / "Prerequisite.cs").write_text("class Prerequisite { int Value = 1; }")
    parent = commit(repo, "intervening prerequisite")
    (repo / "Prerequisite.cs").write_text("class Prerequisite { int Value = 2; }")
    head = commit(repo, "fix requires prerequisite")
    dirty = "uncommitted source to preserve"
    (repo / "A.cs").write_text(dirty)
    result = preflight_reference(repo, report["subject"]["base_ref"], head, parent)
    assert result["status"] == "ineligible"
    assert "Prerequisite.cs" in result["diagnostics"]
    assert result["verification"] == "not_run"
    assert (repo / "A.cs").read_text() == dirty


def test_captured_ai_source_is_remeasured_and_invalid_hash_rejected(history):
    _, path, report, before, after = history

    def source(text):
        return {"source": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}

    report["measurement_snapshot"] = {
        "base_commit": report["subject"]["base_ref"],
        "before": {"A.cs": source(before)},
        "after": {"A.cs": source(after)},
        "baseline_status": {"A.cs": "git_source_string"},
    }
    path.write_text(json.dumps(report))
    assert (
        compare_human_reference(path)["ai_source_status"] == "captured_and_reproduced"
    )
    report["measurement_snapshot"]["after"]["A.cs"]["source"] += "tampered"
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="hash does not match"):
        compare_human_reference(path)


def test_refuses_missing_human_reference_and_nonreproducible_baseline(history):
    _, path, report, _, _ = history
    head = report["subject"]["head_ref"]
    report["subject"]["linked_pr_number"] = None
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="No linked human PR"):
        compare_human_reference(path)
    report["subject"]["linked_pr_number"] = 2
    report["subject"]["head_ref"] = "HEAD"
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="pinned full commit SHA"):
        compare_human_reference(path)
    report["subject"]["head_ref"] = head
    report["metrics"]["original"]["complexity"]["cyclomatic_complexity"] += 1
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="cannot be reproduced"):
        compare_human_reference(path)


def test_historical_source_stripping_requires_explicit_compatibility(history):
    _, path, report, before, after = history
    for stage, source in (("original", before), ("modified", after)):
        report["metrics"][stage] = archived(
            _legacy_scores({"A.cs": source}, strip_source_whitespace=True)
        )
    path.write_text(json.dumps(report))
    with pytest.raises(
        ValueError, match="Baseline readability_proxy cannot be reproduced"
    ):
        compare_human_reference(path)
    result = compare_human_reference(path, strip_source_whitespace=True)
    assert result["strip_source_whitespace"] is True
    assert all(row["same_numeric_direction"] for row in result["comparison"])


def test_conflicting_patch_is_not_replaced_with_reference_head(history):
    repo, path, report, before, _ = history
    parent = git(repo, "rev-parse", report["subject"]["head_ref"] + "^")
    git(repo, "checkout", "--detach", parent)
    (repo / "A.cs").write_text(
        before.replace("return x;", "return x + 7;"), newline="\n"
    )
    commit(repo, "incompatible context")
    (repo / "A.cs").write_text(
        before.replace("return x;", "if (x > 0) return x + 7; return 0;"), newline="\n"
    )
    incompatible = commit(repo, "human patch requiring incompatible context")
    with pytest.raises(subprocess.CalledProcessError):
        compare_human_reference(path, human_ref=incompatible)


@pytest.mark.parametrize("added", [True, False])
def test_added_and_deleted_human_files_preserve_absence(history, added):
    repo, path, report, before, _ = history
    git(repo, "checkout", "--detach", report["subject"]["base_ref"])
    name = "New.cs" if added else "A.cs"
    original = "" if added else before
    human = "class New {}\n" if added else ""
    if added:
        (repo / name).write_text(human, newline="\n")
    else:
        (repo / name).unlink()
    report["subject"]["head_ref"] = commit(repo, "human file addition or deletion")
    report["subject"]["target_files"] = [name]
    report["metrics"] = {
        "original": archived(_legacy_scores({name: original})),
        "modified": archived(_legacy_scores({name: human})),
    }
    path.write_text(json.dumps(report))
    result = compare_human_reference(path)
    row = result["per_file_diagnostics"][0]
    assert row["baseline_present"] is not added
    assert row["human_present"] is added
    assert (row["baseline"] is None) is added
    assert (row["human"] is None) is not added


def test_cli_persists_provenance_and_refuses_overwrite(history, tmp_path):
    _, path, _, _, _ = history
    output = tmp_path / "comparison.json"
    assert main(["--report", str(path), "--output", str(output)]) == 0
    result = json.loads(output.read_text())
    assert (
        result["input_report_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    with pytest.raises(SystemExit) as error:
        main(["--report", str(path), "--output", str(output)])
    assert error.value.code == 2


def test_corrected_reference_remeasures_all_sources_without_legacy_scores(
    history, monkeypatch, tmp_path
):
    _, path, report, before, after = history
    report["measurement_snapshot"] = {
        "base_commit": report["subject"]["base_ref"],
        "before": {
            "A.cs": {
                "source": before,
                "sha256": hashlib.sha256(before.encode()).hexdigest(),
            }
        },
        "after": {
            "A.cs": {
                "source": after,
                "sha256": hashlib.sha256(after.encode()).hexdigest(),
            }
        },
        "baseline_status": {"A.cs": "git_source_string"},
    }
    report.pop("metrics")
    path.write_text(json.dumps(report))
    monkeypatch.setattr(
        "src.experiments.human_reference.BuseWeimerModel.from_config",
        lambda path: object(),
    )
    monkeypatch.setattr(
        "src.experiments.human_reference.measure_readability",
        lambda sources, model: {
            "buse_weimer": 0.8 if "if (" in sources["A.cs"] else 0.2,
            "without_comments_debug": 0.7 if "if (" in sources["A.cs"] else 0.1,
        },
    )
    result = compare_human_reference(
        path, readability_model_config=tmp_path / "model.json"
    )
    assert result["protocol"] == "source-functions-v2"
    assert result["baseline"]["cyclomatic_complexity"] == 1
    assert result["human"]["cyclomatic_complexity"] == 2
    assert result["human"] == result["ai"]
    assert result["baseline"]["buse_weimer"] == 0.2
    assert result["ai"]["buse_weimer"] == 0.8
    assert result["reference_snapshot"]["after"]["A.cs"]["source"] == after
    assert "readability_proxy" not in result["baseline"]
    assert result["reference"]["quality_ground_truth"] is False
    assert result["reference"]["human_verification"] == "not_run"
    assert (
        result["per_file_diagnostics"][0]["human_source_sha256"]
        == hashlib.sha256(after.encode()).hexdigest()
    )


def test_corrected_reference_requires_final_ai_sources(history, monkeypatch, tmp_path):
    _, path, _, _, _ = history
    monkeypatch.setattr(
        "src.experiments.human_reference.BuseWeimerModel.from_config",
        lambda path: object(),
    )
    monkeypatch.setattr(
        "src.experiments.human_reference.measure_readability",
        lambda sources, model: {"buse_weimer": 0.2, "without_comments_debug": 0.1},
    )
    with pytest.raises(ValueError, match="requires captured final AI sources"):
        compare_human_reference(path, readability_model_config=tmp_path / "model.json")


def test_corrected_reference_rejects_legacy_source_transport(history, tmp_path):
    with pytest.raises(ValueError, match="does not use legacy whitespace stripping"):
        compare_human_reference(
            history[1],
            readability_model_config=tmp_path / "model.json",
            strip_source_whitespace=True,
        )
