from __future__ import annotations

import hashlib
import json
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pytest

from src.experiments.evidence_dashboard import (
    Case,
    build_dashboard,
    group_rows,
    load_evidence,
    main,
    summarize,
)


def write_json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def embedded_data(page: str) -> dict:
    class Payload(HTMLParser):
        collecting = False
        parts: list[str]

        def __init__(self):
            super().__init__()
            self.parts = []

        def handle_starttag(self, tag, attrs):
            if tag == "script":
                self.collecting = dict(attrs).get("id") == "dashboard-data"

        def handle_data(self, data):
            if self.collecting:
                self.parts.append(data)

        def handle_endtag(self, tag):
            if tag == "script":
                self.collecting = False

    parser = Payload()
    parser.feed(page)
    return json.loads("".join(parser.parts))


def report(execution: str = "run-1", issue: int = 1) -> dict:
    return {
        "run": {"execution_id": execution},
        "issue": {
            "url": f"https://github.com/example/library/issues/{issue}",
            "owner": "example",
            "repo": "library",
        },
        "subject": {"base_ref": "a" * 40, "target_files": ["Main.java"]},
        "testability_gate": {"build_status": "pass", "test_status": "pass"},
        "metrics": {
            "original": {
                "complexity": {"cognitive_complexity": 1, "cyclomatic_complexity": 2}
            },
            "modified": {
                "complexity": {"cognitive_complexity": 3, "cyclomatic_complexity": 2}
            },
        },
    }

def test_dashboard_scoped_replay_preserves_lineage_and_does_not_duplicate_report(tmp_path):
    from src.evaluation.metrics.source_scopes import SourceScopePolicy, measure_source_files

    parent = report()
    before = "class A { int f() { return 1; } }"
    after = "class A { int f() { if (true) return 1; return 0; } }"
    parent["measurement_snapshot"] = {
        "base_commit": "a" * 40,
        **{
            stage: {"Main.java": {
                "source": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
            }}
            for stage, text in (("before", before), ("after", after))
        },
        "baseline_status": {"Main.java": "git_source_string"},
    }
    inputs = tmp_path / "inputs"
    original_path = write_json(inputs / "original.json", parent)
    fingerprint = hashlib.sha256(original_path.read_bytes()).hexdigest()
    policy = SourceScopePolicy(policy_id="main", rules={"Main.java": "production"})
    replay = {
        "mode": "metrics-only-replay-v1", "input_report": str(original_path),
        "input_report_sha256": fingerprint,
        "measurement_snapshot": parent["measurement_snapshot"],
        "source_metrics": {
            "original": measure_source_files({"Main.java": before}, None, policy),
            "modified": measure_source_files({"Main.java": after}, None, policy),
        },
        "structural": {"status": "not_requested"},
    }
    replay_path = write_json(inputs / "replay.json", replay)
    evidence = load_evidence(inputs)
    assert len(evidence["cases"]) == 1
    case = evidence["cases"][0]
    assert case["report_sha256"] == fingerprint
    assert case["metric_replay"] == str(replay_path.resolve())
    assert case["scope_deltas"]["production"]["cyclomatic_complexity"] == 1
    assert case["scope_deltas"]["test"]["cyclomatic_complexity"] is None
    assert case["scope_changes"]["production"]["growth_group"] == "net_zero"
    assert case["measurement_extent"] == "selected_files"
    assert summarize(evidence)["measurement_scope"] == "production"
    evidence["cases"].append({**case, "measurement_extent": "whole_project"})
    with pytest.raises(ValueError, match="Do not pool"):
        summarize(evidence)
    original_path.write_text(json.dumps({**parent, "changed": True}))
    with pytest.raises(ValueError, match="fingerprint changed"):
        load_evidence(inputs)

def test_authentic_readability_is_not_pooled_with_legacy_proxy(tmp_path):
    payload = report()
    payload["metrics"]["original"]["complexity"]["protocol"] = "source-functions-v2"
    payload["metrics"]["original"]["readability"] = {"buse_weimer": 0.2}
    payload["metrics"]["modified"]["readability"] = {"buse_weimer": 0.8}
    source = tmp_path / "reports"
    write_json(source / "report.json", payload)
    case = load_evidence(source)["cases"][0]
    assert case["deltas"]["readability_proxy"] is None
    assert case["deltas"]["buse_weimer"] == pytest.approx(0.6)
    assert case["protocol"] == "source-functions-v2"


def test_readability_indicators_keep_opposite_directions_and_missing_pairs(tmp_path):
    payload = report()
    payload["metrics"]["original"]["readability"] = {
        "buse_weimer": 0.8, "buse_weimer_proxy": 0.2
    }
    payload["metrics"]["modified"]["readability"] = {
        "buse_weimer": 0.3, "buse_weimer_proxy": 0.7
    }
    incomplete = report("run-2", 2)
    incomplete["metrics"]["original"]["readability"] = {"buse_weimer": 0.4}
    incomplete["metrics"]["modified"]["readability"] = {
        "buse_weimer": None, "buse_weimer_proxy": 0.9
    }
    source = tmp_path / "reports"
    write_json(source / "one.json", payload)
    write_json(source / "two.json", incomplete)
    summary = summarize(load_evidence(source))
    assert summary["directions"]["all"]["buse_weimer"] == {
        "decreased": 1, "missing": 1
    }
    assert summary["directions"]["all"]["readability_proxy"] == {
        "increased": 1, "missing": 1
    }


def matrix_case(index: int, issue: int = 1, delta: int | None = 1) -> dict:
    return {
        "execution_id": f"run-{index}",
        "report_sha256": f"{index:064x}",
        "issue": f"https://github.com/example/library/issues/{issue}",
        "repository": "example/library",
        "language": "java",
        "task_family": "compatibility_defect_repair",
        "growth_group": "growth",
        "verification": "pass/pass",
        "snapshot_status": "verified",
        "proxy_directions_not_m1_components": {"cyclomatic_complexity": delta},
        "m1_before": None,
        "m1_after": None,
    }


def matrix_folder(tmp_path: Path, rows: list[dict] | None = None) -> Path:
    folder = tmp_path / "input"
    records = rows if rows is not None else [matrix_case(1)]
    write_json(
        folder / "matrix.json", {"counts": {"reports": len(records)}, "cases": records}
    )
    return folder


def test_archival_recovery_counts_sources_without_promoting_historical_pass(tmp_path):
    recovered = {
        **matrix_case(1), "snapshot_status": "archived_final_overlay_hash_validated",
        "report_origin": "historical_fallback", "report_is_latest_attempt": False,
    }
    unverified = {**recovered, "execution_id": "run-2", "report_sha256": f"{2:064x}",
                  "snapshot_status": "archive_unverified"}
    evidence = load_evidence(matrix_folder(tmp_path, [recovered, unverified]))
    counts = summarize(evidence)["counts"]
    assert counts["source_pairs"] == 1
    assert counts["strict_passes"] == 0
    assert counts["recorded_m1_pairs"] == 0


def pilot_pair(after: dict | None = None) -> dict:
    return {
        "execution_id": "run-1",
        "issue": "https://github.com/example/library/issues/1",
        "stages": {
            "before": {
                "status": "collected_not_construct_qualified",
                "rule_counts": {"Rule": 0},
                "sloc": 10,
            },
            "after": after
            or {
                "status": "collected_not_construct_qualified",
                "rule_counts": {"Rule": 0},
                "sloc": 10,
            },
        },
    }


def test_raw_folder_deduplicates_only_exact_report_bytes_and_keeps_missingness(
    tmp_path,
):
    source = tmp_path / "reports"
    write_json(source / "one.json", report())
    write_json(source / "copy.json", report())
    write_json(source / "nested" / "two.json", report("run-2", 2))
    write_json(source / "plan.json", {"status": "planned"})
    data = load_evidence(source)
    assert len(data["cases"]) == 2
    assert len(data["duplicates_excluded"]) == 1
    assert data["cases"][0]["deltas"]["readability_proxy"] is None
    assert data["cases"][0]["deltas"]["cyclomatic_complexity"] == 0
    assert data["cases"][0]["m1_before"] is None
    assert data["cases"][0]["task_family"] == "unknown"


def test_grouping_matches_fingerprint_not_only_issue(tmp_path):
    source = tmp_path / "reports"
    path = write_json(source / "report.json", report())
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    grouping = write_json(
        tmp_path / "classification.json",
        {
            "reports": [
                {"sha256": sha, "task_family": "defect", "growth_group": "shrinkage"},
                {"sha256": "f" * 64, "task_family": "wrong", "growth_group": "growth"},
            ]
        },
    )
    case = load_evidence(source, grouping=grouping)["cases"][0]
    assert case["task_family"] == "defect"
    assert case["growth_group"] == "shrinkage"


def test_issue_balanced_directions_do_not_let_repeats_dominate(tmp_path):
    rows = [matrix_case(i) for i in range(1, 4)] + [matrix_case(4, issue=2, delta=-1)]
    data = load_evidence(matrix_folder(tmp_path, rows))
    groups = group_rows([Case.model_validate(row) for row in data["cases"]])
    language = next(
        row
        for row in groups
        if row["stratum"] == "all"
        and row["dimension"] == "language"
        and row["metric"] == "cyclomatic_complexity"
    )
    assert language["reports"] == 4 and language["issues"] == 2
    assert language["increased"] == 3 and language["decreased"] == 1
    assert language["issue_balanced_increased"] == 0.5


def test_successful_zero_scan_is_not_missing_or_unqualified_m1_zero(tmp_path):
    folder = matrix_folder(tmp_path)
    write_json(folder / "java-pmd-pilot" / "pilot.json", {"cases": [pilot_pair()]})
    output = tmp_path / "output"
    summary = build_dashboard(folder, output)
    assert summary["native_complete_pairs"] == 1
    assert summary["native_directions"] == {"unchanged": 1}
    assert summary["counts"]["recorded_m1_pairs"] == 0
    page = (output / "dashboard.html").read_text(encoding="utf-8")
    data = embedded_data(page)
    assert data["evidence"]["native_pairs"][0]["stages"]["before"]["rule_counts"] == {
        "Rule": 0
    }
    assert data["evidence"]["cases"][0]["m1_before"] is None
    assert 'data-ui="react"' in page
    assert not list(output.glob("native-rule-*.svg"))
    assert (output / "findings.md").is_file()
    for path in output.glob("*.svg"):
        ElementTree.parse(path)
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert all(
        hashlib.sha256((output / name).read_bytes()).hexdigest() == sha
        for name, sha in manifest["outputs"].items()
    )


def test_incomplete_native_pair_is_not_clean_zero_or_complete(tmp_path):
    folder = matrix_folder(tmp_path)
    write_json(
        folder / "java-pmd-pilot" / "pilot.json",
        {
            "cases": [
                pilot_pair({"status": "failed", "rule_counts": None, "sloc": None})
            ]
        },
    )
    summary = build_dashboard(folder, tmp_path / "output")
    assert summary["native_complete_pairs"] == 0
    assert summary["native_incomplete_pairs"] == 1
    assert summary["native_directions"] == {}
    page = (tmp_path / "output" / "dashboard.html").read_text(encoding="utf-8")
    data = embedded_data(page)
    assert data["evidence"]["native_pairs"][0]["stages"]["after"]["status"] == "failed"
    assert data["summary"]["native_complete_pairs"] == 0


@pytest.mark.parametrize(
    ("role", "extent", "comparable"),
    [("production", "whole_project", True), ("test", "whole_project", False), ("production", "selected_files", False)],
)
def test_declared_native_burden_preserves_scope_and_comparability(tmp_path, role, extent, comparable):
    case = {
        **matrix_case(1), "measurement_extent": "whole_project",
        "scope_deltas": {"production": {"cyclomatic_complexity": 1}},
    }
    folder = matrix_folder(tmp_path, [case])
    pair = {
        **pilot_pair({"status": "collected", "rule_counts": {"Rule": 3}, "sloc": 10}),
        "source_role": role, "measurement_extent": extent,
        "measurement_kind": "operational_burden_counts",
    }
    write_json(folder / "java-pmd-pilot" / "pilot.json", {"cases": [pair]})
    evidence = load_evidence(folder)
    assert evidence["native_pairs"][0]["source_role"] == role
    summary = summarize(evidence)
    assert summary["native_complete_pairs"] == int(comparable)
    assert summary["native_directions"] == ({"more_burden": 1} if comparable else {})


@pytest.mark.parametrize("value", [True, float("nan"), float("inf")])
def test_invalid_proxy_numbers_fail_explicitly(tmp_path, value):
    data = report()
    data["metrics"]["original"]["complexity"]["cognitive_complexity"] = value
    write_json(tmp_path / "reports" / "report.json", data)
    with pytest.raises(ValueError, match="finite"):
        load_evidence(tmp_path / "reports")


def test_no_reports_and_malformed_json_fail_explicitly(tmp_path, capsys):
    source = tmp_path / "reports"
    write_json(source / "plan.json", {"status": "planned"})
    with pytest.raises(ValueError, match="No saved full"):
        load_evidence(source)
    (source / "bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        main(
            ["--experiments-dir", str(source), "--output-dir", str(tmp_path / "output")]
        )
    assert error.value.code == 2
    assert "Evidence dashboard failed" in capsys.readouterr().err
    assert not (tmp_path / "output").exists()


def test_native_evidence_outside_selected_cohort_is_rejected(tmp_path):
    folder = matrix_folder(tmp_path, [matrix_case(2, issue=2)])
    write_json(folder / "java-pmd-pilot" / "pilot.json", {"cases": [pilot_pair()]})
    with pytest.raises(ValueError, match="outside the selected cohort"):
        load_evidence(folder)


def test_output_safety_and_source_immutability(tmp_path):
    folder = matrix_folder(tmp_path)
    before = (folder / "matrix.json").read_bytes()
    with pytest.raises(ValueError, match="outside"):
        build_dashboard(folder, folder / "output")
    out = tmp_path / "existing"
    out.mkdir()
    with pytest.raises(ValueError, match="never overwritten"):
        build_dashboard(folder, out)
    assert before == (folder / "matrix.json").read_bytes()


def test_model_rejects_javascript_issue_links(tmp_path):
    row = matrix_case(1)
    row["issue"] = "javascript:alert(1)"
    with pytest.raises(ValueError, match="HTTP"):
        load_evidence(matrix_folder(tmp_path, [row]))


def test_hash_checked_snapshot_growth_is_not_labeled_git_verified(tmp_path):
    data = report()
    before, after = "class A {}\n", "class A {\n}\n"

    def source(text):
        return {"source": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}

    data["measurement_snapshot"] = {
        "base_commit": "a" * 40,
        "before": {"Main.java": source(before)},
        "after": {"Main.java": source(after)},
        "baseline_status": {"Main.java": "git_source_string"},
    }
    write_json(tmp_path / "reports" / "one.json", data)
    evidence = load_evidence(tmp_path / "reports")
    assert evidence["cases"][0]["snapshot_status"] == "captured_hash_validated"
    assert evidence["cases"][0]["growth_group"] == "growth"
    assert summarize(evidence)["counts"]["source_pairs"] == 1


def test_multiple_report_folders_merge_by_hash_without_double_counting(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    write_json(first / "one.json", report())
    write_json(second / "copy.json", report())
    write_json(second / "two.json", report("run-2", 2))
    data = load_evidence([first, second])
    assert len(data["cases"]) == 2
    assert len(data["duplicates_excluded"]) == 1
    with pytest.raises(ValueError, match="outside"):
        build_dashboard([first, second], second / "generated")


def test_recorded_m1_zero_remains_distinct_from_unavailable(tmp_path):
    from src.evaluation.metrics.structural import compare_structural_metrics
    from src.models.structural_metrics import StructuralMetricInput

    # Arithmetic-only instrument fixture, not a production mapping.
    native = {
        "instrument": "fixture",
        "instrument_version": "1",
        "ruleset_id": "test",
        "ruleset_version": "1",
        "configuration_sha256": "a" * 64,
        "timestamp": "2026-01-01T00:00:00Z",
        "loc_method": "fixture",
        "source": "fixture",
        "files": [{"path": "Main.java", "sha256": "b" * 64, "loc": 10}],
        "analyzed_rules": ["solid", "arch", "smell"],
        "counts": [],
    }
    inputs = StructuralMetricInput.model_validate(
        {
            "protocol": {
                "protocol_id": "test-only",
                "mapping_version": "1",
                "normalization": {
                    name: {"solid": 1, "arch": 1, "smell": 1}
                    for name in ("kloc", "per_file", "unweighted_severity")
                },
                "rules": [
                    {
                        "instrument": "fixture",
                        "rule_id": name,
                        "component": name,
                        "severity": "minor",
                        "rationale": "Arithmetic fixture only",
                    }
                    for name in ("solid", "arch", "smell")
                ],
            },
            "before": [native],
            "after": [native],
        }
    )
    comparison = compare_structural_metrics(inputs)
    data = report()
    data["metrics"]["design_quality"] = {
        "structural": {"status": "ok", "comparison": comparison.model_dump(mode="json")}
    }
    write_json(tmp_path / "reports" / "one.json", data)
    evidence = load_evidence(tmp_path / "reports")
    assert evidence["cases"][0]["m1_before"] == 0
    assert evidence["cases"][0]["m1_after"] == 0
    assert evidence["cases"][0]["protocol"] == comparison.protocol_sha256
    assert summarize(evidence)["counts"]["recorded_m1_pairs"] == 1


def test_native_rule_inventory_mismatch_cannot_look_unchanged(tmp_path):
    folder = matrix_folder(tmp_path)
    write_json(
        folder / "java-pmd-pilot" / "pilot.json",
        {
            "cases": [
                pilot_pair(
                    {
                        "status": "collected_not_construct_qualified",
                        "rule_counts": {"Rule": 0, "Other": 0},
                        "sloc": 10,
                    }
                )
            ]
        },
    )
    summary = build_dashboard(folder, tmp_path / "output")
    assert summary["native_complete_pairs"] == 0
    assert summary["diagnostics"]
    page = (tmp_path / "output" / "dashboard.html").read_text(encoding="utf-8")
    assert embedded_data(page)["summary"]["native_complete_pairs"] == 0


def test_duplicate_classification_fingerprints_are_not_silently_overwritten(tmp_path):
    source = tmp_path / "reports"
    path = write_json(source / "one.json", report())
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    grouping = write_json(
        tmp_path / "grouping.json",
        {
            "reports": [
                {"sha256": sha, "task_family": "first"},
                {"sha256": sha, "task_family": "second"},
            ]
        },
    )
    with pytest.raises(ValueError, match="duplicate report fingerprints"):
        load_evidence(source, grouping=grouping)


def test_native_repeated_pair_is_not_an_extra_case(tmp_path):
    folder = matrix_folder(tmp_path)
    write_json(
        folder / "java-pmd-pilot" / "pilot.json",
        {"cases": [pilot_pair(), pilot_pair()]},
    )
    with pytest.raises(ValueError, match="Duplicate native"):
        load_evidence(folder)


def test_react_payload_cannot_close_the_embedded_json_script(tmp_path):
    row = matrix_case(1)
    row["task_family"] = "</script><script>window.injected=true</script>"
    build_dashboard(matrix_folder(tmp_path, [row]), tmp_path / "output")
    page = (tmp_path / "output" / "dashboard.html").read_text(encoding="utf-8")
    assert (
        embedded_data(page)["evidence"]["cases"][0]["task_family"] == row["task_family"]
    )
    assert row["task_family"] not in page


def test_missing_react_assets_fail_explicitly_without_a_light_style_fallback(
    tmp_path, monkeypatch
):
    from src.report import evidence_dashboard as renderer

    monkeypatch.setattr(renderer, "UI_ROOT", tmp_path / "missing-ui")
    folder = matrix_folder(tmp_path)
    with pytest.raises(ValueError, match="React dashboard assets are missing or stale"):
        build_dashboard(folder, tmp_path / "output")
    assert not (tmp_path / "output").exists()
