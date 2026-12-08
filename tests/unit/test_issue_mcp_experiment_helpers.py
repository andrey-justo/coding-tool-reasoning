from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.experiments.issue_mcp_experiment import (
    _as_pretty_json,
    _baseline_coverage_only_failure,
    _coerce_json,
    _count_apply_outcomes,
    _default_execution_id,
    _enforce_verification_verdict,
    _evaluate_structural_block,
    _extract_code_blocks,
    _parse_issue_url,
    _render_with_execution_id,
    _run_git,
    _write_llm_debug_artifacts,
)


def test_default_execution_id_format() -> None:
    execution_id = _default_execution_id()
    assert re.match(r"^\d{8}T\d{6}Z$", execution_id)


def test_git_source_transport_is_utf8_and_preserves_whitespace(monkeypatch, tmp_path):
    text = "  // Caf\u00e9\r\nclass X {}\r\n"
    monkeypatch.setattr(
        "src.experiments.issue_mcp_experiment.subprocess.check_output",
        lambda *args, **kwargs: b"\xef\xbb\xbf" + text.encode("utf-8"),
    )
    assert _run_git(tmp_path, ["show", "HEAD:Source.cs"]) == text


def test_coverage_warning_and_quality_concerns_do_not_become_verification_rejection():
    judgement = {"overall_verdict": "risky", "rationale": "Missing round-trip tests."}
    assert _enforce_verification_verdict(
        judgement, {}, {"testability_gate": {"build_status": "pass", "test_status": "warning"}},
    ) == judgement


def test_failed_structural_instrument_is_explicitly_unavailable_not_an_aborted_run(
    monkeypatch, tmp_path, caplog,
):
    def failed(*args, **kwargs):
        raise RuntimeError("Roslyn cannot compile the failed candidate.")

    monkeypatch.setattr("src.experiments.issue_mcp_experiment._collect_structural_block", failed)
    logs = []
    result = _evaluate_structural_block(
        "analysis.json", tmp_path, "HEAD", {"A.cs": "before"}, {"A.cs": "after"}, logs,
    )
    assert result["status"] == "unavailable"
    assert "cannot compile" in result["reason"]
    assert "comparison" not in result
    assert result["reason"] in logs
    assert "Structural metrics unavailable" in caplog.text


def test_count_apply_outcomes_aggregates_states_and_legacy_payloads() -> None:
    counts = _count_apply_outcomes(
        {
            "a.cs": {"apply_outcome": "modified"},
            "b.cs": {"apply_outcome": "unchanged_model_output"},
            "c.cs": {"apply_outcome": "modified"},
            "d.cs": {"used_fallback_to_original": True},
            "e.cs": {"used_fallback_to_original": False},
            "f.cs": "not-a-dict",
        }
    )

    assert counts == {"modified": 3, "unchanged_model_output": 2}



def test_render_with_execution_id_supports_errors_and_none() -> None:
    assert _render_with_execution_id(None, "x") is None
    assert _render_with_execution_id("out_{execution_id}.json", "abc") == "out_abc.json"
    assert _render_with_execution_id("{", "abc") == "{"


def test_coerce_json_and_extract_code_blocks() -> None:
    assert _coerce_json('{"a": 1}') == {"a": 1}
    assert _coerce_json("not-json") == "not-json"
    assert _extract_code_blocks(None) == []

    blocks = _extract_code_blocks("```python\nprint('x')\n```")
    assert len(blocks) == 1
    assert blocks[0]["language"] == "python"


def test_as_pretty_json_fallback_to_str() -> None:
    class _Unserializable:
        pass

    text = _as_pretty_json(_Unserializable())
    assert "_Unserializable" in text


def test_parse_issue_url_valid_and_invalid() -> None:
    parsed = _parse_issue_url("https://github.com/org/repo/issues/123")
    assert parsed.owner == "org"
    assert parsed.repo == "repo"
    assert parsed.issue_number == 123

    with pytest.raises(ValueError):
        _parse_issue_url("https://example.com/not-github")


def test_baseline_coverage_failure_can_be_attempted_without_passing_final_gate():
    counters = [{"total": "762", "executed": "762", "passed": "762", "failed": "0"}]
    origin = "coverlet.msbuild.targets(72,5): error : "
    output = "\n".join([
        origin + "The minimum line coverage is below the specified 100 [Project.csproj]",
        origin + " [Project.csproj]",
        origin + "at Coverlet.MSbuild.Tasks.CoverageResultTask.Execute() in /_/src/CoverageResultTask.cs:line 251 [Project.csproj]",
    ])
    assert _baseline_coverage_only_failure(1, counters, output)
    judgement = _enforce_verification_verdict(
        {"overall_verdict": "acceptable"},
        {},
        {"testability_gate": {"build_status": "pass", "test_status": "fail"}},
    )
    assert judgement["overall_verdict"] == "rejected"


@pytest.mark.parametrize(
    "return_code,counters,output",
    [
        (0, [{"total": "1", "executed": "1", "passed": "1"}], "error : The minimum line coverage is below 100"),
        (1, [], "error : The minimum line coverage is below 100"),
        (1, [{"total": "2", "executed": "2", "passed": "1", "failed": "1"}], "error : The minimum line coverage is below 100"),
        (1, [{"total": "2", "executed": "1", "passed": "1"}], "error : The minimum line coverage is below 100"),
        (1, [{"total": "1", "executed": "1", "passed": "1"}], "error CS1002: ; expected"),
        (1, [{"total": "1", "executed": "1", "passed": "1"}], "error : The minimum line coverage is below 100\nerror MSB1009: Project file does not exist."),
        (1, [{"total": "1", "executed": "1", "passed": "1"}], ""),
        (-1, [{"total": "1", "executed": "1", "passed": "1"}], "error : The minimum line coverage is below 100"),
        (1, [{"total": "1", "executed": "1", "passed": "1", "passedButRunAborted": "1"}], "error : The minimum line coverage is below 100"),
        (1, [{"total": "1", "executed": "1", "passed": "1"}], "coverlet.msbuild.targets(72,5): error : The minimum line coverage is below 100\ncoverlet.msbuild.targets(72,5): error : Invalid assembly input"),
    ],
)
def test_non_coverage_failures_are_not_eligible_for_coverage_only_attempt(
    return_code, counters, output,
):
    assert not _baseline_coverage_only_failure(return_code, counters, output)


def test_enforce_verification_verdict_rejects_syntax_and_build_failures() -> None:
    result = _enforce_verification_verdict(
        judgement={
            "overall_verdict": "acceptable",
            "rationale": "LLM considered the change acceptable.",
        },
        apply_results={
            "src/Broken.cs": {
                "syntax_validation": {"rejected_invalid_generation": True}
            }
        },
        verification_gate={
            "testability_gate": {
                "build_status": "fail",
                "test_status": "not-run",
            }
        },
    )

    assert result["overall_verdict"] == "rejected"
    assert result["llm_overall_verdict"] == "acceptable"
    assert len(result["verification_blocking_reasons"]) == 2
    assert "Automated verification rejected" in result["rationale"]


def test_enforce_verification_verdict_preserves_non_blocked_judgement() -> None:
    judgement = {"overall_verdict": "acceptable", "rationale": "Verified."}

    result = _enforce_verification_verdict(
        judgement=judgement,
        apply_results={"src/Valid.cs": {"error": None}},
        verification_gate={
            "testability_gate": {
                "build_status": "pass",
                "test_status": "pass",
            }
        },
    )

    assert result == judgement


def test_write_llm_debug_artifacts_creates_markdown_files(tmp_path: Path) -> None:
    payload = {
        "plan": {"llm_prompt": "plan prompt", "llm_raw_response": "{}"},
        "context": {"x": 1},
        "apply": {
            "prompt": "apply prompt",
            "raw_response": "```python\nprint('ok')\n```",
            "generated_code": "print('ok')",
            "used_fallback_to_original": False,
            "chunked": False,
            "chunk_count": 1,
            "chunk_errors": [],
            "error": None,
        },
        "judgement": {"llm_prompt": "judge", "llm_raw_response": "{}"},
    }

    files = _write_llm_debug_artifacts(
        debug_dir=tmp_path,
        issue_prompt="issue",
        original_code="print('old')",
        reference_modified_code="print('ref')",
        mcp_payload=payload,
    )

    assert files
    assert (tmp_path / "05-original_vs_generated_code.md").exists()
    assert (tmp_path / "06-generated_code_diff.md").exists()
