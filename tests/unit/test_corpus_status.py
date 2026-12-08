import hashlib
import json

import pytest

from src.experiments.corpus_status import consolidate_corpus
from src.experiments.evidence_dashboard import load_evidence, summarize


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def report(index):
    def source(text):
        return {"source": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}

    return {
        "issue": {
            "url": f"https://github.com/example/repo/issues/{index}",
            "owner": "example", "repo": "repo",
        },
        "subject": {"base_ref": "a" * 40, "target_files": ["Main.java"]},
        "testability_gate": {"build_status": "pass", "test_status": "pass"},
        "measurement_snapshot": {
            "base_commit": "a" * 40,
            "before": {"Main.java": source("class Main {}")},
            "after": {"Main.java": source("class Main { int x; }")},
            "baseline_status": {"Main.java": "git_source_string"},
        },
        "metrics": {
            "original": {"complexity": {"cyclomatic_complexity": 1}},
            "modified": {"complexity": {"cyclomatic_complexity": 2}},
        },
    }


def frozen(tmp_path, count=3):
    cases = []
    for index in range(1, count + 1):
        path = save(tmp_path / f"historical-{index}.json", report(index))
        cases.append({
            "report": str(path),
            "report_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "issue": report(index)["issue"]["url"],
        })
    return save(tmp_path / "frozen.json", {"counts": {"reports": count}, "cases": cases})


def summary(path, batch, rows):
    return save(path, {"batch": batch, "records": rows})


def test_latest_incomplete_attempt_retains_report_without_promoting_old_pass(tmp_path):
    matrix = frozen(tmp_path)
    latest = save(tmp_path / "latest.json", report(1))
    prior = save(tmp_path / "prior.json", report(2))
    first = summary(tmp_path / "first.json", "first", [
        {"task": "01-one", "status": "completed", "report": str(latest)},
        {"task": "02-two", "status": "completed", "report": str(prior)},
        {"task": "03-three", "status": "blocked-baseline"},
    ])
    second = summary(tmp_path / "second.json", "second", [
        {"task": "02-two", "status": "execution-failed", "report": str(prior)},
        {"task": "03-three", "status": "queued"},
    ])
    output = tmp_path / "merged"
    result = consolidate_corpus(matrix, [first, second], output)
    assert [row["report_origin"] for row in result["cases"]] == [
        "latest_attempt", "previous_completed", "historical_fallback"
    ]
    assert [row["latest_attempt_status"] for row in result["cases"]] == [
        "completed", "execution-failed", "queued"
    ]
    assert result["cases"][1]["report"] == str(prior)
    evidence = load_evidence(output)
    assert summarize(evidence)["counts"]["strict_passes"] == 1
    assert all(row["verification"] == "pass/pass" for row in evidence["cases"])
    assert len(evidence["attempts_without_report"]) == 2
    with pytest.raises(FileExistsError):
        consolidate_corpus(matrix, [first, second], output)


def test_replay_updates_metrics_only_for_the_exact_saved_source_pair(tmp_path):
    matrix = frozen(tmp_path, 1)
    payload = report(1)
    path = save(tmp_path / "latest.json", payload)
    attempts = summary(tmp_path / "attempts.json", "new", [
        {"task": "01-one", "status": "completed", "report": str(path)},
    ])
    replay = {
        "input_report_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "issue": payload["issue"], "measurement_snapshot": payload["measurement_snapshot"],
        "source_metrics": {
            "status": "ok",
            "original": {
                "complexity": {"cyclomatic_complexity": 3},
                "readability": {"buse_weimer": 0.6},
            },
            "modified": {
                "complexity": {"cyclomatic_complexity": 2},
                "readability": {"buse_weimer": 0.4},
            },
        },
    }
    replay_path = save(tmp_path / "replay.json", replay)
    output = tmp_path / "merged"
    result = consolidate_corpus(matrix, [attempts], output, metric_replays=[replay_path])
    deltas = result["cases"][0]["proxy_directions_not_m1_components"]
    assert deltas["cyclomatic_complexity"] == -1
    assert deltas["buse_weimer"] == pytest.approx(-0.2)
    assert deltas["readability_proxy"] is None
    assert result["cases"][0]["metric_replay"] == str(replay_path)
    replay["measurement_snapshot"] = {
        **payload["measurement_snapshot"], "base_commit": "b" * 40
    }
    save(replay_path, replay)
    with pytest.raises(ValueError, match="source pair"):
        consolidate_corpus(
            matrix, [attempts], tmp_path / "invalid", metric_replays=[replay_path]
        )


@pytest.mark.parametrize("failure", ["wrong-slot", "duplicate-slot"])
def test_ambiguous_lineage_is_rejected(tmp_path, failure):
    matrix = frozen(tmp_path, 1)
    row = {"task": "01-one", "status": "queued"}
    if failure == "wrong-slot":
        row["historical_report_sha256"] = "0" * 64
    rows = [row, row] if failure == "duplicate-slot" else [row]
    attempts = summary(tmp_path / "attempts.json", "new", rows)
    with pytest.raises(ValueError):
        consolidate_corpus(matrix, [attempts], tmp_path / "invalid")
