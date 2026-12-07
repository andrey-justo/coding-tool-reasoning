from __future__ import annotations

import argparse
import asyncio
import contextlib
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import requests
from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from src.evaluation.experiment_metrics import ExperimentMetricsEvaluator
from src.evaluation.metrics.source_metrics import BuseWeimerModel
from src.evaluation.metrics.source_scopes import load_scope_policy, production_sources
from src.evaluation.metrics.structural import (
    canonical_hash,
    compare_structural_metrics,
    source_hash,
    validate_metric_sources,
)
from src.evaluation.pipeline_metrics import build_pipeline_metrics
from src.evaluation.sonarqube_client import SonarIssueQuery, SonarQubeClient
from src.evaluation.structural_analysis import (
    StructuralAnalysisConfig,
    collect_reports,
    discover_analyzers,
    metric_input,
)
from src.experiments.repair_agent_loop import repair_with_agent
from src.models.issue_planning import IssueDiscussion
from src.models.issue_tracking import ParsedIssueUrl
from src.models.localizer.models import LocalizerResult
from src.models.structural_metrics import MeasurementSnapshot
from src.models.swe_config import SweMcpConfig, ToolExecutionConfig
from src.report.experiment_report_writer import (
    metrics_rows,
    write_csv_report,
    write_file_trace_csv,
    write_log_report,
    write_markdown_report,
)
from src.service.issue_discussion_service import IssueDiscussionService
from src.service.localizer import RepositoryIssueLocalizer
from src.service.localizer.strategies.filename import FilenameMatchingStrategy
from src.service.localizer.strategies.regex_content import RegexContentMatchingStrategy
from src.service.localizer.strategies.tfidf_content import TfIdfContentStrategy
from src.service.localizer.utils import extract_focus_symbols
from src.service.source_text import decode_source, write_source
from src.service.verification_outcomes import coverage_only_failure

logger = logging.getLogger(__name__)


def _default_execution_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _render_with_execution_id(value: str | None, execution_id: str) -> str | None:
    if value is None:
        return None
    try:
        return value.format(execution_id=execution_id)
    except Exception:
        return value


def _run_git(repo_path: Path, args: list[str]) -> str:
    output = subprocess.check_output(["git", "-C", str(repo_path), *args])
    if args and args[0] == "show" and any(":" in value for value in args[1:]):
        return decode_source(output, label=f"git {' '.join(args)}").text
    return output.decode("utf-8", errors="strict").strip()


def _coerce_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _extract_code_blocks(markdown_text: str | None) -> list[dict[str, str]]:
    if not markdown_text:
        return []
    pattern = re.compile(r"```([a-zA-Z0-9_+-]*)\n(.*?)```", re.DOTALL)
    blocks: list[dict[str, str]] = []
    for match in pattern.finditer(markdown_text):
        language = (match.group(1) or "text").strip() or "text"
        code = (match.group(2) or "").strip()
        if code:
            blocks.append({"language": language, "code": code})
    return blocks


def _as_pretty_json(value: Any) -> str:
    try:
        return json.dumps(value, indent=2, ensure_ascii=False)
    except TypeError:
        return str(value)


def _count_apply_outcomes(
    apply_results: dict[str, dict[str, Any]],
) -> dict[str, int]:
    """Aggregate per-file apply outcomes into explicit state counts."""

    counts: dict[str, int] = {}
    for payload in apply_results.values():
        if not isinstance(payload, dict):
            continue
        outcome = payload.get("apply_outcome")
        if not outcome:
            outcome = (
                "unchanged_model_output"
                if payload.get("used_fallback_to_original", False)
                else "modified"
            )
        counts[str(outcome)] = counts.get(str(outcome), 0) + 1
    return counts


def _baseline_coverage_only_failure(
    return_code: int, test_counters: list[dict[str, str]], output: str,
) -> bool:
    return coverage_only_failure(return_code, test_counters, output)


def _enforce_verification_verdict(
    judgement: Any,
    apply_results: dict[str, dict[str, Any]],
    verification_gate: dict[str, Any],
) -> dict[str, Any]:
    result = dict(judgement) if isinstance(judgement, dict) else {}
    blocking_reasons: list[str] = []

    for target_file, apply_result in apply_results.items():
        syntax_validation = apply_result.get("syntax_validation")
        if isinstance(syntax_validation, dict) and syntax_validation.get(
            "rejected_invalid_generation"
        ):
            blocking_reasons.append(
                f"{target_file}: generated code failed syntax validation after repair."
            )
        elif apply_result.get("error"):
            blocking_reasons.append(
                f"{target_file}: apply stage reported {apply_result['error']}"
            )

    gate_status = verification_gate.get("testability_gate")
    if isinstance(gate_status, dict):
        build_status = str(gate_status.get("build_status", "not-run"))
        test_status = str(gate_status.get("test_status", "not-run"))
        if build_status in {"fail", "timeout"}:
            blocking_reasons.append(f"verification build status is {build_status}.")
        if test_status in {"fail", "timeout"}:
            blocking_reasons.append(f"verification test status is {test_status}.")

    if not blocking_reasons:
        return result

    prior_verdict = result.get("overall_verdict")
    prior_rationale = str(result.get("rationale", "")).strip()
    result["llm_overall_verdict"] = prior_verdict
    result["overall_verdict"] = "rejected"
    result["verification_blocking_reasons"] = blocking_reasons
    result["rationale"] = " ".join(
        [
            "Automated verification rejected the generated change:",
            " ".join(blocking_reasons),
            prior_rationale,
        ]
    ).strip()
    return result


def _write_llm_debug_artifacts(
    debug_dir: Path,
    issue_prompt: str,
    original_code: str,
    reference_modified_code: str,
    mcp_payload: dict[str, Any],
    generated_code_for_diff: str | None = None,
) -> list[str]:
    debug_dir.mkdir(parents=True, exist_ok=True)
    for old_md in debug_dir.glob("*.md"):
        old_md.unlink(missing_ok=True)

    apply_value = mcp_payload.get("apply")
    apply_payload = (
        apply_value if isinstance(apply_value, dict) else {"error": str(apply_value)}
    )
    generated_code: str
    if isinstance(generated_code_for_diff, str):
        generated_code = generated_code_for_diff
    elif isinstance(mcp_payload.get("combined_generated_code"), str):
        generated_code = str(mcp_payload.get("combined_generated_code"))
    else:
        generated_code = str(apply_payload.get("generated_code", original_code))

    plan_payload = mcp_payload.get("plan") or {}
    judge_payload = mcp_payload.get("judgement") or {}

    debug_items: list[dict[str, Any]] = [
        {
            "prefix": "01-plan_swe_code_change",
            "call_name": "plan_swe_code_change",
            "llm_input": plan_payload.get("llm_prompt")
            or _as_pretty_json(
                {
                    "problem_description": issue_prompt,
                    "nfr_focus": plan_payload.get("nfr_focus"),
                }
            ),
            "llm_output": plan_payload.get("llm_raw_response"),
            "parsed_output": plan_payload,
        },
        {
            "prefix": "02-build_swe_code_context",
            "call_name": "build_swe_code_context",
            "llm_input": (
                "No direct LLM call in this step.\n\n"
                "Context is assembled from SWE knowledge base + templates based on the plan."
            ),
            "llm_output": None,
            "parsed_output": mcp_payload.get("context"),
        },
        {
            "prefix": "03-apply_plan_swe_code_change",
            "call_name": "apply_plan_swe_code_change",
            "llm_input": apply_payload.get("prompt")
            or "Prompt not captured for apply_plan_swe_code_change.",
            "llm_output": apply_payload.get("raw_response"),
            "parsed_output": mcp_payload.get("apply"),
        },
        {
            "prefix": "04-judge_swe_code_change",
            "call_name": "judge_swe_code_change",
            "llm_input": judge_payload.get("llm_prompt")
            or "Prompt not captured for judge_swe_code_change.",
            "llm_output": judge_payload.get("llm_raw_response"),
            "parsed_output": judge_payload,
        },
    ]

    build_repair_rounds = mcp_payload.get("build_repair")
    if isinstance(build_repair_rounds, list):
        for round_payload in build_repair_rounds:
            if not isinstance(round_payload, dict):
                continue
            attempt = round_payload.get("attempt")
            for index, file_result in enumerate(
                round_payload.get("file_results") or [], start=1
            ):
                if not isinstance(file_result, dict) or not file_result.get("prompt"):
                    continue
                target_file = str(file_result.get("target_file") or "unknown")
                safe_target = re.sub(r"[^A-Za-z0-9_.-]+", "_", target_file)
                debug_items.append(
                    {
                        "prefix": f"05-repair_build_failure-attempt{attempt}-{index:02d}-{safe_target}",
                        "call_name": (
                            f"repair_build_failure (attempt {attempt}, {target_file})"
                        ),
                        "llm_input": file_result.get("prompt"),
                        "llm_output": file_result.get("raw_response"),
                        "parsed_output": {
                            key: value
                            for key, value in file_result.items()
                            if key not in {"prompt", "raw_response"}
                        },
                    }
                )

    test_repair_rounds = mcp_payload.get("test_repair")
    if isinstance(test_repair_rounds, list):
        for round_payload in test_repair_rounds:
            if not isinstance(round_payload, dict):
                continue
            attempt = round_payload.get("attempt")
            for index, file_result in enumerate(
                round_payload.get("file_results") or [], start=1
            ):
                if not isinstance(file_result, dict) or not file_result.get("prompt"):
                    continue
                target_file = str(file_result.get("target_file") or "unknown")
                safe_target = re.sub(r"[^A-Za-z0-9_.-]+", "_", target_file)
                debug_items.append(
                    {
                        "prefix": f"06-repair_test_failure-attempt{attempt}-{index:02d}-{safe_target}",
                        "call_name": (
                            f"repair_test_failure (attempt {attempt}, {target_file})"
                        ),
                        "llm_input": file_result.get("prompt"),
                        "llm_output": file_result.get("raw_response"),
                        "parsed_output": {
                            key: value
                            for key, value in file_result.items()
                            if key not in {"prompt", "raw_response"}
                        },
                    }
                )

    written_files: list[str] = []
    for item in debug_items:
        llm_input = str(item.get("llm_input") or "")
        llm_output = item.get("llm_output")
        parsed_output = item.get("parsed_output")
        extracted_blocks = _extract_code_blocks(
            llm_output if isinstance(llm_output, str) else None
        )

        input_lines: list[str] = []
        input_lines.append(f"# LLM Input Prompt: {item['call_name']}")
        input_lines.append("")
        input_lines.append("```text")
        input_lines.append(llm_input)
        input_lines.append("```")

        output_lines: list[str] = []
        output_lines.append(f"# LLM Output: {item['call_name']}")
        output_lines.append("")
        if llm_output:
            output_lines.append("```text")
            output_lines.append(str(llm_output))
            output_lines.append("```")
        else:
            output_lines.append("No raw LLM response captured for this step.")
        output_lines.append("")
        output_lines.append("## Parsed Output Snapshot")
        output_lines.append("")
        output_lines.append("```json")
        output_lines.append(_as_pretty_json(parsed_output))
        output_lines.append("```")
        output_lines.append("")
        output_lines.append("## Extracted Code Blocks")
        output_lines.append("")
        if extracted_blocks:
            for idx, block in enumerate(extracted_blocks, start=1):
                output_lines.append(f"### Block {idx} ({block['language']})")
                output_lines.append("")
                output_lines.append(f"```{block['language']}")
                output_lines.append(block["code"])
                output_lines.append("```")
                output_lines.append("")
        else:
            output_lines.append("No fenced code blocks were found in the LLM output.")

        input_file = debug_dir / f"{item['prefix']}-input.md"
        output_file = debug_dir / f"{item['prefix']}-output.md"
        input_file.write_text("\n".join(input_lines) + "\n", encoding="utf-8")
        output_file.write_text("\n".join(output_lines) + "\n", encoding="utf-8")
        written_files.append(str(input_file))
        written_files.append(str(output_file))

    # Keep convenience side-by-side snapshots for quick diff-oriented inspection.
    compare_file = debug_dir / "05-original_vs_generated_code.md"
    compare_file.write_text(
        "\n".join(
            [
                "# Original Vs Generated Code",
                "",
                "## Original Code",
                "",
                "```",
                original_code,
                "```",
                "",
                "## Reference Modified Code",
                "",
                "```",
                reference_modified_code,
                "```",
                "",
                "## Generated Code",
                "",
                "```",
                str(
                    generated_code if isinstance(generated_code, str) else original_code
                ),
                "```",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    written_files.append(str(compare_file))

    diff_file = debug_dir / "06-generated_code_diff.md"
    diff_file.write_text(
        "\n".join(
            [
                "# Generated Code Unified Diff",
                "",
                "```diff",
                "\n".join(
                    difflib.unified_diff(
                        original_code.splitlines(),
                        str(
                            generated_code
                            if isinstance(generated_code, str)
                            else original_code
                        ).splitlines(),
                        fromfile="original",
                        tofile="generated",
                        lineterm="",
                    )
                ),
                "```",
                "",
                "## Apply Metadata",
                "",
                "```json",
                _as_pretty_json(
                    {
                        "used_fallback_to_original": apply_payload.get(
                            "used_fallback_to_original"
                        ),
                        "apply_outcome": apply_payload.get("apply_outcome"),
                        "apply_error": apply_payload.get("error"),
                        "chunked": apply_payload.get("chunked"),
                        "chunk_count": apply_payload.get("chunk_count"),
                        "chunk_errors": apply_payload.get("chunk_errors"),
                    }
                ),
                "```",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    written_files.append(str(diff_file))

    return written_files


def _parse_issue_url(issue_url: str) -> ParsedIssueUrl:
    match = re.search(r"github\.com/([^/]+)/([^/]+)/issues/(\d+)", issue_url)
    if not match:
        raise ValueError(f"Unsupported issue URL format: {issue_url}")
    owner, repo, number_text = match.group(1), match.group(2), match.group(3)
    return ParsedIssueUrl(
        owner=owner, repo=repo, issue_number=int(number_text), url=issue_url
    )


def _tail_text(text: str | None, lines: int = 20) -> str:
    if not text:
        return ""
    chunks = text.splitlines()
    return "\n".join(chunks[-lines:])


def _parse_junit_totals(junit_xml_path: Path) -> dict[str, int] | None:
    if not junit_xml_path.exists():
        return None
    try:
        root = ET.parse(junit_xml_path).getroot()
    except ET.ParseError:
        return None

    if root.tag == "testsuite":
        tests = int(root.attrib.get("tests", 0))
        failures = int(root.attrib.get("failures", 0))
        errors = int(root.attrib.get("errors", 0))
        skipped = int(root.attrib.get("skipped", 0))
        return {
            "tests": tests,
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
            "passed": max(tests - failures - errors - skipped, 0),
        }

    if root.tag == "testsuites":
        tests = failures = errors = skipped = 0
        for suite in root.findall("testsuite"):
            tests += int(suite.attrib.get("tests", 0))
            failures += int(suite.attrib.get("failures", 0))
            errors += int(suite.attrib.get("errors", 0))
            skipped += int(suite.attrib.get("skipped", 0))
        return {
            "tests": tests,
            "failures": failures,
            "errors": errors,
            "skipped": skipped,
            "passed": max(tests - failures - errors - skipped, 0),
        }

    return None


def _run_command_with_timeout(
    command: list[str],
    cwd: Path,
    timeout_seconds: int,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
        duration = time.monotonic() - started
        return {
            "status": "pass" if completed.returncode == 0 else "fail",
            "exit_code": completed.returncode,
            "duration_seconds": round(duration, 3),
            "stdout_tail": _tail_text(completed.stdout),
            "stderr_tail": _tail_text(completed.stderr),
            "timed_out": False,
        }
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - started
        return {
            "status": "timeout",
            "exit_code": None,
            "duration_seconds": round(duration, 3),
            "stdout_tail": _tail_text(
                exc.stdout if isinstance(exc.stdout, str) else ""
            ),
            "stderr_tail": _tail_text(
                exc.stderr if isinstance(exc.stderr, str) else ""
            ),
            "timed_out": True,
        }


def _discover_verification_commands(
    repo_path: Path,
    junit_xml_path: Path,
    coverage_xml_path: Path,
) -> dict[str, Any]:
    pyproject = repo_path / "pyproject.toml"
    pytest_ini = repo_path / "pytest.ini"
    tests_dir = repo_path / "tests"
    src_dir = repo_path / "src"

    has_python_project = pyproject.exists() or pytest_ini.exists() or tests_dir.exists()
    has_pytest = shutil.which("pytest") is not None

    build_command: list[str] | None = None
    if has_python_project and src_dir.exists():
        build_command = [sys.executable, "-m", "compileall", "-q", "src"]

    test_command: list[str] | None = None
    if has_python_project and (has_pytest or pytest_ini.exists() or tests_dir.exists()):
        test_command = [
            sys.executable,
            "-m",
            "pytest",
            "--maxfail=1",
            "--disable-warnings",
            f"--junitxml={junit_xml_path.as_posix()}",
            f"--cov-report=xml:{coverage_xml_path.as_posix()}",
            "--cov=src",
        ]

    return {
        "project_type": "python" if has_python_project else "unknown",
        "build_command": build_command,
        "test_command": test_command,
    }


def _run_pre_judgement_verification_gate(
    repo_path: Path,
    base_ref: str,
    generated_code_by_file: dict[str, str],
    timeout_seconds: int,
    log_lines: list[str],
) -> dict[str, Any]:
    gate_result: dict[str, Any] = {
        "enabled": True,
        "build": {
            "status": "not-run",
            "command": None,
        },
        "test": {
            "status": "not-run",
            "command": None,
        },
        "coverage": {
            "available": False,
            "path": None,
        },
        "junit": {
            "available": False,
            "path": None,
            "totals": None,
        },
        "testability_gate": {
            "build_status": "not-run",
            "test_status": "not-run",
            "reason": "Gate not executed.",
        },
        "test_pass_rate_source": "not-run",
        "test_pass_rate": None,
    }

    with tempfile.TemporaryDirectory(prefix="issue-mcp-gate-") as temp_dir:
        worktree_path = Path(temp_dir)
        setup_result = subprocess.run(
            [
                "git",
                "-C",
                str(repo_path),
                "worktree",
                "add",
                "--detach",
                str(worktree_path),
                base_ref,
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        if setup_result.returncode != 0:
            reason = (
                "Could not create temporary worktree for verification gate: "
                f"{_tail_text(setup_result.stderr) or _tail_text(setup_result.stdout)}"
            )
            gate_result["testability_gate"] = {
                "build_status": "not-run",
                "test_status": "not-run",
                "reason": reason,
            }
            log_lines.append(reason)
            return gate_result

        try:
            for relative_path, content in generated_code_by_file.items():
                file_path = worktree_path / relative_path
                file_path.parent.mkdir(parents=True, exist_ok=True)
                write_source(file_path, content)

            artifacts_dir = worktree_path / ".experiment_artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            junit_xml_path = artifacts_dir / "junit.xml"
            coverage_xml_path = artifacts_dir / "coverage.xml"

            discovery = _discover_verification_commands(
                repo_path=worktree_path,
                junit_xml_path=junit_xml_path,
                coverage_xml_path=coverage_xml_path,
            )

            build_command = discovery.get("build_command")
            test_command = discovery.get("test_command")

            if isinstance(build_command, list):
                gate_result["build"]["command"] = build_command
                log_lines.append(
                    "Verification gate build command discovered: "
                    + " ".join(build_command)
                )
                build_execution = _run_command_with_timeout(
                    build_command,
                    cwd=worktree_path,
                    timeout_seconds=timeout_seconds,
                )
                gate_result["build"].update(build_execution)
            else:
                gate_result["build"]["status"] = "not-run"

            if isinstance(test_command, list):
                gate_result["test"]["command"] = test_command
                log_lines.append(
                    "Verification gate test command discovered: "
                    + " ".join(test_command)
                )
                test_execution = _run_command_with_timeout(
                    test_command,
                    cwd=worktree_path,
                    timeout_seconds=timeout_seconds,
                )
                gate_result["test"].update(test_execution)
            else:
                gate_result["test"]["status"] = "not-run"

            junit_totals = _parse_junit_totals(junit_xml_path)
            if junit_totals is not None:
                tests = int(junit_totals.get("tests", 0))
                failures = int(junit_totals.get("failures", 0))
                errors = int(junit_totals.get("errors", 0))
                passed = int(junit_totals.get("passed", 0))
                rate = (passed / tests) if tests > 0 else 0.0
                gate_result["junit"] = {
                    "available": True,
                    "path": str(junit_xml_path),
                    "totals": junit_totals,
                }
                gate_result["test_pass_rate_source"] = "junit_xml"
                gate_result["test_pass_rate"] = {
                    "rate": rate,
                    "total": tests,
                    "passed": passed,
                    "failures": failures,
                    "errors": errors,
                }

            if coverage_xml_path.exists():
                gate_result["coverage"] = {
                    "available": True,
                    "path": str(coverage_xml_path),
                }

            build_status = str(gate_result["build"].get("status", "not-run"))
            test_status = str(gate_result["test"].get("status", "not-run"))
            if build_status == "pass" and test_status == "pass":
                reason = (
                    "Build and tests passed in generated-code verification worktree."
                )
            elif test_status in {"fail", "timeout"}:
                reason = (
                    "Tests failed or timed out in generated-code verification worktree."
                )
            elif build_status in {"fail", "timeout"}:
                reason = (
                    "Build failed or timed out in generated-code verification worktree."
                )
            elif build_status == "not-run" and test_status == "not-run":
                reason = "No build/test command discovered for this repository."
            else:
                reason = "Verification gate completed with partial execution."

            gate_result["testability_gate"] = {
                "build_status": build_status,
                "test_status": test_status,
                "reason": reason,
            }
            log_lines.append(
                "Verification gate result: "
                f"build={build_status}, test={test_status}, reason={reason}"
            )
            return gate_result
        finally:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_path),
                    "worktree",
                    "remove",
                    "--force",
                    str(worktree_path),
                ],
                text=True,
                capture_output=True,
                check=False,
            )


class GitHubIssueClient:
    def __init__(
        self, token: str | None = None, api_base: str = "https://api.github.com"
    ) -> None:
        self._api_base = api_base.rstrip("/")
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "User-Agent": "coding-tool-reasoning-experiment-runner",
            }
        )
        if token:
            self._session.headers["Authorization"] = f"Bearer {token}"

    @property
    def authenticated(self) -> bool:
        return "Authorization" in self._session.headers

    @property
    def api_base(self) -> str:
        return self._api_base

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self._api_base}{path}"
        response = self._session.get(url, params=params, timeout=30)
        response.raise_for_status()
        return response.json()

    def fetch_issue(self, owner: str, repo: str, issue_number: int) -> dict[str, Any]:
        return self._get(f"/repos/{owner}/{repo}/issues/{issue_number}")

    def fetch_issue_comments(
        self, owner: str, repo: str, issue_number: int, per_page: int = 20
    ) -> list[dict[str, Any]]:
        if per_page < 0:
            raise ValueError("The maximum issue comment count cannot be negative.")
        comments: list[dict[str, Any]] = []
        page = 1
        page_size = min(100, per_page)
        while len(comments) < per_page:
            batch = self._get(
                f"/repos/{owner}/{repo}/issues/{issue_number}/comments",
                params={"per_page": page_size, "page": page},
            )
            if not isinstance(batch, list) or not all(
                isinstance(item, dict) for item in batch
            ):
                raise ValueError(
                    "GitHub issue comments response is not a list of objects."
                )
            comments.extend(batch[: per_page - len(comments)])
            if len(batch) < page_size:
                break
            page += 1
        return comments

    def detect_linked_pr(self, owner: str, repo: str, issue_number: int) -> int | None:
        query = f'repo:{owner}/{repo} is:pr "#{issue_number}" in:body'
        data = self._get("/search/issues", params={"q": query, "per_page": 1})
        items = data.get("items", [])
        if not items:
            return None
        return int(items[0]["number"])

    def fetch_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        return self._get(f"/repos/{owner}/{repo}/pulls/{pull_number}")

    def fetch_pull_files(
        self, owner: str, repo: str, pull_number: int, per_page: int = 100
    ) -> list[dict[str, Any]]:
        return self._get(
            f"/repos/{owner}/{repo}/pulls/{pull_number}/files",
            params={"per_page": per_page},
        )


def _build_issue_prompt(issue: dict[str, Any], comments: list[dict[str, Any]]) -> str:
    return IssueDiscussionService.render(
        IssueDiscussionService().build(issue, comments)
    )


def _resolve_head_ref(
    repo_path: Path,
    gh_client: GitHubIssueClient,
    parsed_issue: ParsedIssueUrl,
    pull_number: int | None,
    explicit_head_ref: str | None,
    log_lines: list[str],
) -> str:
    if explicit_head_ref:
        return explicit_head_ref
    if pull_number is None:
        return "HEAD"

    local_branch = f"pr-{pull_number}"
    try:
        _run_git(
            repo_path, ["fetch", "origin", f"pull/{pull_number}/head:{local_branch}"]
        )
        log_lines.append(f"Fetched PR #{pull_number} into local branch {local_branch}")
        return local_branch
    except subprocess.CalledProcessError:
        pull = gh_client.fetch_pull(parsed_issue.owner, parsed_issue.repo, pull_number)
        head_sha = ((pull.get("head") or {}).get("sha")) or ""
        if head_sha:
            try:
                _run_git(repo_path, ["fetch", "origin", head_sha])
                log_lines.append(
                    f"Could not fetch PR branch directly. Fetched PR head sha {head_sha} instead."
                )
                return head_sha
            except subprocess.CalledProcessError:
                pass
        log_lines.append("Could not fetch PR head reference; falling back to HEAD.")
        return "HEAD"








def _summarize_repair_round(round_payload: dict[str, Any]) -> str:
    repaired = round_payload.get("repaired_files") or []
    return (
        f"build repair attempt {round_payload.get('attempt')}: "
        f"parser={round_payload.get('diagnostics_parser')}, "
        f"files_repaired={len(repaired)}, "
        f"build_after={round_payload.get('build_status_after', 'n/a')}, "
        f"candidate_accepted={round_payload.get('candidate_accepted', 'not-evaluated')}, "
        f"decision={round_payload.get('decision_reason', 'n/a')}"
    )


def _sanitize_build_repair_rounds(rounds: Any) -> list[dict[str, Any]]:
    return [dict(row) for row in rounds if isinstance(row, dict)] if isinstance(rounds, list) else []


def _sanitize_test_repair_rounds(rounds: Any) -> list[dict[str, Any]]:
    return [dict(row) for row in rounds if isinstance(row, dict)] if isinstance(rounds, list) else []




def _resolve_repair_execution(args: argparse.Namespace, config: ToolExecutionConfig) -> ToolExecutionConfig:
    settings = config.model_dump()
    override = getattr(args, 'repair_agent_max_seconds', None)
    if override is not None:
        settings['repair_agent_max_seconds'] = override
    for field in ("repair_mode", "repair_concurrency", "max_build_repair_attempts"):
        override = getattr(args, field, None)
        if override is not None:
            settings[field] = override
    return ToolExecutionConfig.model_validate(settings)




async def _run_mcp_workflow(
    repo_path: Path,
    base_ref: str,
    issue_prompt: str,
    target_files: list[str],
    original_code_by_file: dict[str, str],
    nfr_focus: list[str],
    temperature: float,
    seed: int,
    verification_timeout_seconds: int,
    skip_verification_gate: bool,
    log_lines: list[str],
    max_build_repair_attempts: int = 10,
    issue_discussion: IssueDiscussion | None = None,
    repair_agent_max_seconds: float = 300,
    repair_mode: str = "loop",
    repair_concurrency: int = 3,
    checkpoint_path: Path | None = None,
) -> dict[str, Any]:
    workspace_root = Path(__file__).resolve().parents[2]
    from src.experiments.verification_preflight import run_baseline_preflight
    from src.service.evidence_io import write_json_atomic
    runtime = SweMcpConfig.load(str(workspace_root))
    checkpoint = {
        "version": "workflow-checkpoint-v1", "status": "started",
        "repo_path": str(repo_path), "base_ref": base_ref,
        "generated_code_by_file": {},
    }

    def persist(**values):
        checkpoint.update(values)
        if checkpoint_path is not None:
            write_json_atomic(checkpoint_path, checkpoint)

    persist()
    if runtime.verification.baseline_preflight:
        preflight = await asyncio.to_thread(
            run_baseline_preflight, repo_path, base_ref, runtime.verification,
            timeout_seconds=verification_timeout_seconds,
        )
        persist(baseline_preflight=preflight)
        if preflight["status"] != "pass":
            persist(status="baseline_blocked")
            raise RuntimeError(f"Baseline preflight blocked ({preflight['failure_category']}).")
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "src.main", "mcp-server"],
        cwd=str(workspace_root),
        env=os.environ.copy(),
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            tool_names = [tool.name for tool in tools.tools]
            log_lines.append(f"MCP tools available: {', '.join(tool_names)}")

            stage_seconds: dict[str, float | None] = {}
            apply_seconds: dict[str, float] = {}
            verification_calls: list[dict[str, Any]] = []
            repair_baseline_status: dict[str, str] = {}
            phase_started = time.perf_counter()
            plan_result = await session.call_tool(
                "plan_swe_code_change",
                {
                    "problem_description": issue_prompt,
                    "target_file_hints": target_files,
                    "nfr_focus": nfr_focus,
                    "issue_discussion": issue_discussion.model_dump()
                    if issue_discussion
                    else None,
                    "baseline_code_by_file": original_code_by_file
                    if issue_discussion
                    else None,
                },
            )
            plan_content = _coerce_json(
                plan_result.content[0].text if plan_result.content else None
            )
            if not isinstance(plan_content, dict):
                raise ValueError(
                    f"Planning failed before code generation: {plan_content}"
                )
            if issue_discussion and not plan_content.get("implementation_plan"):
                raise ValueError(
                    "Evidence-grounded planning produced no validated implementation plan."
                )
            stage_seconds["planning"] = time.perf_counter() - phase_started
            log_lines.append("plan_swe_code_change completed")
            for step in plan_content.get("implementation_plan", []):
                path = step["target_file"]
                if (
                    step["action"] != "reuse"
                    and path in original_code_by_file
                    and path not in target_files
                ):
                    target_files.append(path)
                    log_lines.append(f"Validated plan added a supporting edit: {path}")

            phase_started = time.perf_counter()
            context_result = await session.call_tool(
                "build_swe_code_context",
                {
                    "plan": plan_content,
                    "include_templates": False,
                },
            )
            context_content = _coerce_json(
                context_result.content[0].text if context_result.content else None
            )
            stage_seconds["context"] = time.perf_counter() - phase_started
            log_lines.append("build_swe_code_context completed")

            apply_results: dict[str, dict[str, Any]] = {}
            generated_code_by_file: dict[str, str] = {}

            phase_started = time.perf_counter()
            for target_file in target_files:
                original_code = original_code_by_file.get(target_file, "")
                apply_started = time.perf_counter()
                apply_result = await session.call_tool(
                    "apply_plan_swe_code_change",
                    {
                        "swe_context": context_content,
                        "original_code": original_code,
                        "target_file": target_file,
                        "temperature": temperature,
                        "seed": seed,
                    },
                )
                apply_content = _coerce_json(
                    apply_result.content[0].text if apply_result.content else None
                )
                apply_seconds[target_file] = time.perf_counter() - apply_started
                if not isinstance(apply_content, dict):
                    apply_content = {
                        "target_file": target_file,
                        "generated_code": original_code,
                        "raw_response": "",
                        "extracted_code_blocks": [],
                        "used_fallback_to_original": True,
                        "error": str(apply_content),
                    }

                log_lines.append(
                    f"apply_plan_swe_code_change completed for {target_file}"
                )
                if apply_content.get("error"):
                    log_lines.append(
                        f"apply_plan_swe_code_change error for {target_file}: {apply_content['error']}"
                    )

                generated_code = original_code
                if isinstance(apply_content.get("generated_code"), str):
                    generated_code = str(apply_content.get("generated_code"))

                apply_results[target_file] = apply_content
                generated_code_by_file[target_file] = generated_code
                persist(
                    status="generating", generated_code_by_file=dict(generated_code_by_file),
                    plan=plan_content, apply_results=apply_results,
                )
            stage_seconds["generation"] = time.perf_counter() - phase_started
            initial_generated_code_by_file = dict(generated_code_by_file)

            async def _run_verification_gate(
                code_by_file: dict[str, str],
                *,
                focus_files: list[str] | None = None,
                compile_only: bool = False,
                remaining_seconds: float | None = None,
            ) -> dict[str, Any]:
                logger.info(
                    "Verifying generated changes in %s files", len(code_by_file)
                )
                gate_started = time.perf_counter()
                verification_result = await session.call_tool(
                    "verify_testability_gate",
                    {
                        "repo_path": str(repo_path),
                        "base_ref": base_ref,
                        "generated_code_by_file": code_by_file,
                        "timeout_seconds": verification_timeout_seconds,
                        **({"total_timeout_seconds": remaining_seconds}
                           if remaining_seconds is not None else {}),
                        **(
                            {"focus_files": focus_files, "compile_only": compile_only}
                            if focus_files is not None
                            else {}
                        ),
                    },
                )
                verification_content = _coerce_json(
                    verification_result.content[0].text
                    if verification_result.content
                    else None
                )
                if not isinstance(verification_content, dict):
                    verification_content = {
                        "enabled": True,
                        "build": {"status": "not-run", "command": None},
                        "test": {"status": "not-run", "command": None},
                        "coverage": {"available": False, "path": None},
                        "junit": {"available": False, "path": None, "totals": None},
                        "testability_gate": {
                            "build_status": "not-run",
                            "test_status": "not-run",
                            "reason": "Verification gate returned invalid payload.",
                        },
                        "test_pass_rate_source": "not-run",
                        "test_pass_rate": None,
                        "log_lines": [
                            f"verify_testability_gate invalid payload: {verification_content}"
                        ],
                    }
                extra_logs = verification_content.get("log_lines")
                if isinstance(extra_logs, list):
                    log_lines.extend(
                        str(line) for line in extra_logs if str(line).strip()
                    )
                logger.info(
                    "Verification finished: build=%s, tests=%s",
                    verification_content.get("build", {}).get("status"),
                    verification_content.get("test", {}).get("status"),
                )
                verification_calls.append({
                    "elapsed_seconds": time.perf_counter() - gate_started,
                    "focus_files": focus_files,
                    "compile_only": compile_only,
                })
                return verification_content

            build_repair_rounds: list[dict[str, Any]] = []
            test_repair_rounds: list[dict[str, Any]] = []
            repair_problem_summary = (
                issue_prompt
                + "\nValidated planning and NFR guidance:\n"
                + json.dumps(
                    {
                        "issue_summary": plan_content.get("issue_summary"),
                        "nfr_focus": plan_content.get("nfr_focus"),
                        "nfr_discovery_source": plan_content.get(
                            "nfr_discovery_source"
                        ),
                        "nfr_discovery": plan_content.get("nfr_discovery"),
                        "endorsed_entities": plan_content.get("related_entities"),
                        "swe_summary": context_content.get("swe_summary")
                        if isinstance(context_content, dict)
                        else None,
                    }
                )
            )
            verification_started = time.perf_counter()
            stage_seconds["repair_controller"] = None
            if skip_verification_gate:
                verification_gate = {
                    "enabled": False,
                    "build": {"status": "not-run", "command": None},
                    "test": {"status": "not-run", "command": None},
                    "coverage": {"available": False, "path": None},
                    "junit": {"available": False, "path": None, "totals": None},
                    "testability_gate": {
                        "build_status": "not-run",
                        "test_status": "not-run",
                        "reason": "Verification gate explicitly skipped by configuration.",
                    },
                    "test_pass_rate_source": "not-run",
                    "test_pass_rate": None,
                }
                log_lines.append("Pre-judgement verification gate skipped by CLI flag.")
            else:
                verification_gate = await _run_verification_gate(generated_code_by_file)

                with _base_ref_worktree(
                    repo_path, base_ref, log_lines
                ) as symbol_context_repo:

                    repair_started = time.perf_counter()
                    repair_deadline = time.monotonic() + repair_agent_max_seconds

                    async def budgeted_gate(candidate):
                        remaining = repair_deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("Repair verification budget exhausted.")
                        return await _run_verification_gate(
                            candidate, remaining_seconds=remaining
                        )

                    verification_gate, build_repair_rounds = await repair_with_agent(
                        session=session,
                        verification_gate=verification_gate,
                        generated_code_by_file=generated_code_by_file,
                        apply_results=apply_results,
                        problem_summary=repair_problem_summary,
                        max_attempts=max_build_repair_attempts,
                        run_gate=budgeted_gate,
                        log_lines=log_lines,
                        symbol_context_repo=symbol_context_repo,
                        max_seconds=repair_agent_max_seconds,
                        mode=repair_mode, concurrency=repair_concurrency,
                        checkpoint_path=checkpoint_path.with_suffix(".repair.json")
                        if checkpoint_path is not None else None,
                        checkpoint_metadata={"base_commit": base_ref,
                                             "repo_path": str(repo_path)},
                    )
                    stage_seconds["repair_controller"] = time.perf_counter() - repair_started
                    for path in generated_code_by_file:
                        if path not in target_files:
                            target_files.append(path)
                            baseline_path = symbol_context_repo / path if symbol_context_repo is not None else None
                            original_code_by_file[path] = (
                                baseline_path.read_text(encoding="utf-8-sig")
                                if baseline_path is not None and baseline_path.is_file()
                                else ""
                            )
                            repair_baseline_status[path] = (
                                "not_available" if baseline_path is None
                                else "base_snapshot_file" if baseline_path.is_file()
                                else "absent_at_base"
                            )
                            if baseline_path is None:
                                log_lines.append(f"Baseline unavailable for repair-added file {path}; change attribution is unknown.")
            stage_seconds["verification_and_repair"] = (
                None if skip_verification_gate
                else time.perf_counter() - verification_started
            )

            combined_original = "\n\n".join(
                f"### FILE: {path}\n{original_code_by_file.get(path, '')}"
                for path in target_files
            )
            combined_modified = "\n\n".join(
                f"### FILE: {path}\n{generated_code_by_file.get(path, '')}"
                for path in target_files
            )

            judgement_payload = combined_modified
            judgement_summary = {
                "testability_gate": verification_gate.get("testability_gate"),
                "build": verification_gate.get("build"),
                "test": verification_gate.get("test"),
                "coverage": verification_gate.get("coverage"),
                "junit": verification_gate.get("junit"),
                "build_repair": {
                    "controller": "llm",
                    "mode": repair_mode,
                    "attempts": len(build_repair_rounds),
                    "max_attempts": int(max_build_repair_attempts),
                    "repaired_files": sorted(
                        {
                            target_file
                            for round_payload in build_repair_rounds
                            for target_file in round_payload.get("repaired_files") or []
                        }
                    ),
                    "related_symbol_files": sorted(
                        {
                            related_file
                            for round_payload in build_repair_rounds
                            for file_result in round_payload.get("file_results") or []
                            for related_file in file_result.get("related_symbol_files")
                            or []
                        }
                    ),
                },
                "test_repair": {
                    "attempts": len(test_repair_rounds),
                    "handled_by": "llm_repair_controller",
                    "repaired_files": sorted(
                        {
                            target_file
                            for round_payload in test_repair_rounds
                            for target_file in round_payload.get("repaired_files") or []
                        }
                    ),
                    "related_symbol_files": sorted(
                        {
                            related_file
                            for round_payload in test_repair_rounds
                            for file_result in round_payload.get("file_results") or []
                            for related_file in file_result.get("related_symbol_files")
                            or []
                        }
                    ),
                },
            }
            judgement_payload = (
                judgement_payload
                + "\n\n### PRE_JUDGEMENT_VERIFICATION_GATE\n"
                + _as_pretty_json(judgement_summary)
            )

            phase_started = time.perf_counter()
            judge_result = await session.call_tool(
                "judge_swe_code_change",
                {
                    "swe_context": context_content,
                    "original_code": combined_original,
                    "modified_code": judgement_payload,
                },
            )
            judge_content = _coerce_json(
                judge_result.content[0].text if judge_result.content else None
            )
            judge_content = _enforce_verification_verdict(
                judgement=judge_content,
                apply_results=apply_results,
                verification_gate=verification_gate,
            )
            stage_seconds["judgement"] = time.perf_counter() - phase_started
            log_lines.append("judge_swe_code_change completed")

            first_target = target_files[0] if target_files else ""
            first_apply = apply_results.get(first_target, {}) if first_target else {}

            return {
                "tool_names": tool_names,
                "plan": plan_content,
                "context": context_content,
                "apply": first_apply,
                "apply_results": apply_results,
                "generated_code_by_file": generated_code_by_file,
                "initial_generated_code_by_file": initial_generated_code_by_file,
                "repair_baseline_status": repair_baseline_status,
                "stage_seconds": stage_seconds,
                "apply_seconds": apply_seconds,
                "verification_calls": verification_calls,
                "verification": verification_gate,
                "build_repair": build_repair_rounds,
                "test_repair": test_repair_rounds,
                "judgement": judge_content,
                "combined_original_code": combined_original,
                "combined_generated_code": combined_modified,
                "server": {
                    "command": server_params.command,
                    "args": server_params.args,
                    "cwd": server_params.cwd,
                },
            }


@contextlib.contextmanager
def _base_ref_worktree(
    repo_path: Path,
    base_ref: str,
    log_lines: list[str],
) -> Iterator[Path | None]:
    """Materialize ``base_ref`` once for the whole run, or yield ``None``.

    Repair stages resolve cross-file symbol declarations from the repository.
    Reading them from the working tree would describe a different commit than
    the one being built and tested, so the base commit is checked out once and
    reused by every repair round instead of per round, which would be costly.
    """

    with tempfile.TemporaryDirectory(prefix="issue-mcp-baseref-") as temp_dir:
        worktree_path = Path(temp_dir) / "base"
        setup_result = subprocess.run(
            [
                "git",
                "-C",
                str(repo_path),
                "worktree",
                "add",
                "--detach",
                str(worktree_path),
                base_ref,
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        if setup_result.returncode != 0:
            log_lines.append(
                "Could not materialize base ref for symbol context "
                f"({base_ref}); repair stages will run without it: "
                f"{_tail_text(setup_result.stderr) or _tail_text(setup_result.stdout)}"
            )
            yield None
            return

        try:
            yield worktree_path
        finally:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_path),
                    "worktree",
                    "remove",
                    "--force",
                    str(worktree_path),
                ],
                text=True,
                capture_output=True,
                check=False,
            )


def _localize_at_base_ref(
    repo_path: Path,
    base_ref: str,
    localizer: RepositoryIssueLocalizer,
    issue_text: str,
    candidate_paths: list[str] | None,
    log_lines: list[str],
) -> LocalizerResult:
    """Localize against the base commit rather than the current working tree.

    Every later stage of the experiment (original file contents, the build and
    test gate, the reference diff) is anchored on ``base_ref``. Localizing on
    whatever the working tree happens to contain would rank a different set of
    files than the one that is later generated and verified, so the candidate
    universe is materialized from ``base_ref`` in a disposable worktree.
    """

    with tempfile.TemporaryDirectory(prefix="issue-mcp-localize-") as temp_dir:
        worktree_path = Path(temp_dir) / "base"
        setup_result = subprocess.run(
            [
                "git",
                "-C",
                str(repo_path),
                "worktree",
                "add",
                "--detach",
                str(worktree_path),
                base_ref,
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        if setup_result.returncode != 0:
            log_lines.append(
                "Could not materialize base ref for localization "
                f"({base_ref}); falling back to the working tree: "
                f"{_tail_text(setup_result.stderr) or _tail_text(setup_result.stdout)}"
            )
            result = localizer.localize(
                repo_path=repo_path,
                issue_text=issue_text,
                candidate_paths=candidate_paths,
            )
            result.scope_status = "working_tree_fallback"
            result.scope_base_ref = None
            return result

        try:
            log_lines.append(f"Localizing against base ref {base_ref}.")
            result = localizer.localize(
                repo_path=worktree_path,
                issue_text=issue_text,
                candidate_paths=candidate_paths,
            )
            result.scope_status = "pinned_base"
            result.scope_base_ref = base_ref
            return result
        finally:
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_path),
                    "worktree",
                    "remove",
                    "--force",
                    str(worktree_path),
                ],
                text=True,
                capture_output=True,
                check=False,
            )


def _planning_support_at_base_ref(
    repo_path: Path,
    base_ref: str,
    issue_text: str,
    primary_files: list[str],
    log_lines: list[str],
) -> dict[str, str]:
    """Retrieve bounded supporting/test sources without consulting later revisions."""
    query = " ".join(
        [*(Path(path).stem for path in primary_files), *extract_focus_symbols(issue_text)]
    )
    localizer = RepositoryIssueLocalizer(
        strategies=[
            FilenameMatchingStrategy(), RegexContentMatchingStrategy(),
            TfIdfContentStrategy(),
        ]
    )
    with _base_ref_worktree(repo_path, base_ref, log_lines) as snapshot:
        if snapshot is None:
            raise ValueError("Planning support requires a materialized pinned baseline.")
        ranking = localizer.localize(snapshot, query)
        candidates = [
            item["path"] for item in ranking.details
            if item["score"] > 0 and item["path"] not in primary_files
        ]
        tests = [
            path for path in candidates
            if re.search(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)", path, re.I)
            or re.search(r"(Tests?|Specs?)$", Path(path).stem)
        ]
        supporting = [path for path in candidates if path not in tests]
        supporting_stems = [Path(path).stem.lower() for path in supporting[:3]]
        primary_stems = [Path(path).stem for path in primary_files]
        primary_test_scores = {
            path: hit.score
            for path, hit in RegexContentMatchingStrategy().score(
                snapshot, " ".join(primary_stems), tests
            ).items()
        }
        primary_test_names = {
            name.lower() for stem in primary_stems
            for name in (f"{stem}Test", f"{stem}Tests", f"Test{stem}", f"Tests{stem}")
        }
        primary_tests = sorted(
            tests,
            key=lambda path: (
                Path(path).stem.lower() not in primary_test_names,
                -primary_test_scores.get(path, 0),
            )
        )
        related_tests = [
            path for path in tests
            if any(stem in Path(path).stem.lower() for stem in supporting_stems)
        ]
        related_tests.sort(
            key=lambda path: -max(
                len(stem) for stem in supporting_stems if stem in Path(path).stem.lower()
            )
        )
        tests = list(dict.fromkeys([*primary_tests[:1], *related_tests[:1], *tests]))
        selected = list(dict.fromkeys([*tests[:3], *supporting[:3], *candidates]))[:6]
        sources = {}
        for path in selected:
            source_path = snapshot / path
            if source_path.is_symlink() or not source_path.resolve().is_relative_to(snapshot.resolve()):
                raise ValueError(f"Planning support escapes the pinned source tree: {path}")
            if source_path.stat().st_size > 350_000:
                log_lines.append(f"Planning support omitted oversized source: {path}")
                continue
            sources[path] = _run_git(repo_path, ["show", f"{base_ref}:{path}"])
        log_lines.append(
            f"Planning support selected {len(sources)} pinned baseline files "
            f"(maximum six, up to three reserved for tests): {', '.join(sources)}"
        )
        return sources


def _collect_structural_block(
    config_path: str | None,
    repo_path: Path,
    base_ref: str,
    original: dict[str, str],
    modified: dict[str, str],
    log_lines: list[str],
    registered_config: StructuralAnalysisConfig | None = None,
    baseline_status: dict[str, str] | None = None,
) -> dict[str, Any]:
    if not config_path:
        return {
            "status": "not-run",
            "reason": "No pre-registered structural analysis configuration supplied.",
        }
    path = Path(config_path).resolve()
    config = registered_config or StructuralAnalysisConfig.model_validate_json(path.read_text(encoding="utf-8"))
    if set(original) != set(modified):
        raise ValueError("M-1 requires identical before/after target paths.")
    if any(
        Path(name).is_absolute() or ".." in Path(name).parts or ":" in name or "\\" in name
        for name in original
    ):
        raise ValueError("M-1 targets must be canonical repository-relative paths.")
    collected = []
    discovery = []
    stages: dict[str, Any] = {}
    for stage, sources in (("before", original), ("after", modified)):
        try:
            with _base_ref_worktree(repo_path, base_ref, log_lines) as worktree:
                if worktree is None:
                    raise RuntimeError("Cannot materialize an isolated source snapshot for M-1.")
                if stage == "before":
                    discovery = discover_analyzers(worktree)
                for name, source in sources.items():
                    target = worktree / name
                    if not target.resolve().is_relative_to(worktree.resolve()) or target.is_symlink():
                        raise ValueError(f"M-1 target resolves outside its isolated source scope: {name}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(source, encoding="utf-8", newline="")
                reports = collect_reports(config, stage, worktree, sources, path.parent)
                collected.append(reports)
                stages[stage] = {
                    "status": "ok",
                    "reports": [report.model_dump(mode="json") for report in reports],
                }
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, requests.RequestException) as error:
            reason = f"{stage}: {type(error).__name__}: {error}"
            logger.error("Structural metrics unavailable: %s", reason)
            log_lines.append(f"Structural metrics unavailable: {reason}")
            stages[stage] = {"status": "unavailable", "reason": reason}
    if any(stage["status"] != "ok" for stage in stages.values()):
        return {
            "status": "unavailable",
            "reason": "; ".join(
                stage["reason"] for stage in stages.values() if stage["status"] != "ok"
            ),
            "registration_sha256": canonical_hash(config.model_dump(mode="json")),
            "stages": stages,
        }
    try:
        if baseline_status is not None and (
            set(baseline_status) != set(original)
            or any(
                status not in {"git_source_string", "base_snapshot_file"}
                for status in baseline_status.values()
            )
        ):
            raise ValueError("M-1 comparison requires known baseline sources for every path.")
        inputs = metric_input(config, collected[0], collected[1])
        validate_metric_sources(inputs, original, modified)
        comparison = compare_structural_metrics(inputs)
    except ValueError as error:
        reason = f"Structural comparison unavailable: {error}"
        logger.error(reason)
        log_lines.append(reason)
        return {
            "status": "unavailable", "reason": reason, "stages": stages,
            "registration_sha256": canonical_hash(config.model_dump(mode="json")),
        }
    log_lines.append(f"M-1 structural effectiveness: {comparison.effectiveness_verdict}.")
    return {
        "status": "ok",
        "stages": stages,
        "discovery": discovery,
        "registration_sha256": canonical_hash(config.model_dump(mode="json")),
        "selection": [
            analyzer.model_dump(include={
                "instrument", "kind", "enabled", "expected_version",
                "ruleset_id", "ruleset_version", "timeout_seconds",
            })
            for analyzer in config.analyzers
        ],
        "comparison": comparison.model_dump(mode="json"),
    }


def _evaluate_structural_block(
    config_path: str | None,
    repo_path: Path,
    base_ref: str,
    original: dict[str, str],
    modified: dict[str, str],
    log_lines: list[str],
    registered_config: StructuralAnalysisConfig | None = None,
    baseline_status: dict[str, str] | None = None,
) -> dict[str, Any]:
    try:
        return _collect_structural_block(
            config_path, repo_path, base_ref, original, modified, log_lines,
            registered_config=registered_config,
            baseline_status=baseline_status,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, requests.RequestException) as error:
        reason = f"Structural metrics unavailable: {type(error).__name__}: {error}"
        logger.error(reason)
        log_lines.append(reason)
        return {"status": "unavailable", "reason": reason}


def _run_experiment(args: argparse.Namespace) -> dict[str, Any]:
    if args.nfr_focus.strip():
        raise ValueError(
            "NFR focus must be inferred from request evidence; manual overrides are not supported."
        )
    log_lines: list[str] = []
    run_started = datetime.now(timezone.utc).isoformat()
    experiment_started = time.perf_counter()

    repo_path = Path(args.repo_path).resolve()
    measurement_mode = getattr(args, "measurement_mode", "standard")
    measurement_required = measurement_mode == "required"
    capture_sources = measurement_mode in {"capture", "required"}
    structural_config_path = getattr(args, "structural_analysis_config", None)
    readability_config_path = getattr(args, "readability_model_config", None)
    scope_config_path = getattr(args, "source_scope_config", None)
    source_scope_policy = load_scope_policy(Path(scope_config_path) if scope_config_path else None)
    readability_model = (
        BuseWeimerModel.from_config(Path(readability_config_path))
        if readability_config_path else None
    )
    if measurement_required and not structural_config_path:
        raise ValueError(
            "--measurement-mode required needs --structural-analysis-config; "
            "rule mappings and normalization scales cannot be inferred."
        )
    registered_structural_config = (
        StructuralAnalysisConfig.model_validate_json(
            Path(structural_config_path).read_text(encoding="utf-8")
        )
        if structural_config_path else None
    )
    if capture_sources:
        args.base_ref = _run_git(repo_path, ["rev-parse", "--verify", f"{args.base_ref}^{{commit}}"])
    parsed_issue = _parse_issue_url(args.issue_url)

    token = args.github_token or os.getenv("GITHUB_TOKEN")
    gh_client = GitHubIssueClient(token=token)

    issue = gh_client.fetch_issue(
        parsed_issue.owner, parsed_issue.repo, parsed_issue.issue_number
    )
    comments = gh_client.fetch_issue_comments(
        parsed_issue.owner,
        parsed_issue.repo,
        parsed_issue.issue_number,
        per_page=args.max_issue_comments,
    )
    # IMPORTANT: linked PR metadata is intentionally not used before MCP execution
    # to avoid future-knowledge leakage in open-world issue runs.
    detected_pr: int | None = None

    discussion = IssueDiscussionService().build(
        issue,
        comments,
        max_chars=getattr(args, "max_issue_evidence_chars", 20000),
        cutoff=getattr(args, "issue_context_cutoff", None),
    )
    issue_prompt = IssueDiscussionService.render(discussion)
    task_prompt = None
    if getattr(args, "task_prompt_file", None):
        task_prompt = Path(args.task_prompt_file).read_bytes().decode("utf-8")
        if not task_prompt.strip():
            raise ValueError("An explicit task prompt must not be empty.")
        issue_prompt = f"Task wording:\n{task_prompt}\n\nIssue evidence:\n{issue_prompt}"
    log_lines.extend(discussion.notes)
    logger.info(
        "Issue evidence selected: %s sources, %s omitted comments, %s omitted blocks",
        len(discussion.evidence),
        discussion.omitted_comments,
        discussion.omitted_blocks,
    )

    pr_candidate_files = [
        item.strip() for item in (args.candidate_files or "").split(",") if item.strip()
    ] or None

    config = SweMcpConfig.load(str(repo_path))
    repair_execution = _resolve_repair_execution(args, config.execution)
    log_lines.append(
        f"LLM repair controller; seconds={repair_execution.repair_agent_max_seconds}."
    )
    semantic_index_config = config.semantic_index
    localizer = RepositoryIssueLocalizer(
        enable_semantic_nlp=args.enable_nlp_localizer,
        enable_graph_memory=semantic_index_config.enable_graph_memory,
        graph_memory_hops=semantic_index_config.graph_memory_hops,
        semantic_index_dir=semantic_index_config.semantic_index_dir,
        persist_semantic_index=semantic_index_config.persist_semantic_index,
        vector_backend=semantic_index_config.vector_backend,
        graph_storage_backend=semantic_index_config.graph_storage_backend,
        enable_neo4j_beta=semantic_index_config.enable_neo4j_beta,
        neo4j_uri=semantic_index_config.neo4j_uri,
        neo4j_username=semantic_index_config.neo4j_username,
        neo4j_password=semantic_index_config.neo4j_password,
        neo4j_password_env_var=semantic_index_config.neo4j_password_env_var,
        neo4j_database=semantic_index_config.neo4j_database,
        min_relative_score=args.localizer_relative_score_threshold,
    )
    localization_started = time.perf_counter()
    localization = _localize_at_base_ref(
        repo_path=repo_path,
        base_ref=args.base_ref,
        localizer=localizer,
        issue_text=issue_prompt,
        candidate_paths=pr_candidate_files,
        log_lines=log_lines,
    )
    localization_seconds = time.perf_counter() - localization_started
    localized_files = list(localization.selected_files)
    target_files = list(localized_files)
    if not target_files:
        raise ValueError("Localizer could not identify candidate files for this issue.")
    log_lines.append(
        f"Localizer selected {len(target_files)} files: {', '.join(target_files)}"
    )
    head_ref = _resolve_head_ref(
        repo_path,
        gh_client,
        parsed_issue,
        None,
        args.head_ref,
        log_lines,
    )
    base_ref = args.base_ref

    original_code_by_file: dict[str, str] = {}
    reference_modified_by_file: dict[str, str] = {}
    reference_diff_by_file: dict[str, str] = {}
    baseline_status: dict[str, str] = {}
    for target_file in target_files:
        try:
            original_code_by_file[target_file] = _run_git(
                repo_path, ["show", f"{base_ref}:{target_file}"]
            )
            baseline_status[target_file] = "git_source_string"
        except subprocess.CalledProcessError:
            original_code_by_file[target_file] = ""
            baseline_status[target_file] = "git_read_failed"
            log_lines.append(
                f"Base ref file not found ({base_ref}:{target_file}); using empty original content."
            )

    if args.model:
        os.environ["DEFAULT_MODEL"] = args.model
    if args.model_endpoint:
        os.environ["DEFAULT_MODEL_ENDPOINT"] = args.model_endpoint

    nfr_focus = [entry.strip() for entry in args.nfr_focus.split(",") if entry.strip()]
    support_sources = _planning_support_at_base_ref(
        repo_path, base_ref,
        "\n".join([discussion.title, *(item.body for item in discussion.evidence)]),
        target_files, log_lines,
    )
    original_code_by_file.update(support_sources)
    baseline_status.update({path: "git_source_string" for path in support_sources})
    planning_input_files = list(original_code_by_file)
    planning_input_bytes = sum(len(source.encode("utf-8")) for source in original_code_by_file.values())
    mcp_payload = asyncio.run(
        _run_mcp_workflow(
            repo_path=repo_path,
            base_ref=base_ref,
            issue_prompt=issue_prompt,
            target_files=target_files,
            original_code_by_file=original_code_by_file,
            nfr_focus=nfr_focus,
            temperature=args.temperature,
            seed=args.seed,
            verification_timeout_seconds=args.verification_timeout_seconds,
            skip_verification_gate=args.skip_verification_gate,
            log_lines=log_lines,
            max_build_repair_attempts=repair_execution.max_build_repair_attempts,
            issue_discussion=discussion,
            repair_agent_max_seconds=repair_execution.repair_agent_max_seconds,
            repair_mode=repair_execution.repair_mode,
            repair_concurrency=repair_execution.repair_concurrency,
            checkpoint_path=Path(args.out_json).with_suffix(".checkpoint.json")
            if getattr(args, "out_json", None) else None,
        )
    )

    apply_results = (
        mcp_payload.get("apply_results")
        if isinstance(mcp_payload.get("apply_results"), dict)
        else {}
    )
    final_sources = mcp_payload.get("generated_code_by_file")
    if final_sources is not None:
        if not isinstance(final_sources, dict) or any(
            not isinstance(path, str) or not isinstance(source, str)
            for path, source in final_sources.items()
        ):
            raise ValueError("MCP final source snapshot must map file paths to source text.")
        generated_code_by_file = dict(final_sources)
    else:
        generated_code_by_file = {
            path: payload["generated_code"] if isinstance(payload.get("generated_code"), str)
            else original_code_by_file.get(path, "")
            for path, payload in apply_results.items() if isinstance(payload, dict)
        }
    baseline_status.update(mcp_payload.get("repair_baseline_status") or {})
    for path in generated_code_by_file:
        if path not in target_files:
            target_files.append(path)
        if path not in original_code_by_file:
            try:
                original_code_by_file[path] = _run_git(repo_path, ["show", f"{base_ref}:{path}"])
                baseline_status[path] = "git_source_string"
            except subprocess.CalledProcessError:
                original_code_by_file[path] = ""
                baseline_status[path] = "git_read_failed"
                log_lines.append(f"Baseline read failed for final file {path}; change attribution is unknown.")
    for target_file in target_files:
        if final_sources is not None and target_file not in generated_code_by_file:
            raise ValueError(f"MCP final source snapshot is missing execution file: {target_file}")
        generated_code_by_file.setdefault(
            target_file, original_code_by_file.get(target_file, "")
        )

    verification_gate = (
        mcp_payload.get("verification")
        if isinstance(mcp_payload.get("verification"), dict)
        else {
            "enabled": False,
            "build": {"status": "not-run", "command": None},
            "test": {"status": "not-run", "command": None},
            "coverage": {"available": False, "path": None},
            "junit": {"available": False, "path": None, "totals": None},
            "testability_gate": {
                "build_status": "not-run",
                "test_status": "not-run",
                "reason": "Verification gate payload missing in MCP workflow result.",
            },
            "test_pass_rate_source": "not-run",
            "test_pass_rate": None,
        }
    )

    # Post-execution paired validation: detect/use linked PR only after generation.
    post_execution_pr = args.pull_request_number
    if post_execution_pr is None and args.auto_detect_pr:
        post_execution_pr = gh_client.detect_linked_pr(
            parsed_issue.owner,
            parsed_issue.repo,
            parsed_issue.issue_number,
        )

    if post_execution_pr is not None:
        detected_pr = post_execution_pr
        head_ref = _resolve_head_ref(
            repo_path,
            gh_client,
            parsed_issue,
            detected_pr,
            args.head_ref,
            log_lines,
        )
        log_lines.append(
            f"Post-execution paired validation enabled with PR #{detected_pr} and head ref {head_ref}."
        )

        for target_file in target_files:
            try:
                reference_modified_by_file[target_file] = _run_git(
                    repo_path, ["show", f"{head_ref}:{target_file}"]
                )
            except subprocess.CalledProcessError:
                reference_modified_by_file[target_file] = ""
                log_lines.append(
                    f"Head ref file not found ({head_ref}:{target_file}); using empty reference content."
                )

            try:
                reference_diff_by_file[target_file] = _run_git(
                    repo_path, ["diff", f"{base_ref}..{head_ref}", "--", target_file]
                )
            except subprocess.CalledProcessError:
                reference_diff_by_file[target_file] = ""
                log_lines.append(
                    f"Could not compute reference diff for {target_file} between {base_ref} and {head_ref}."
                )

    historical_files: list[str] | None = None
    historical_status = "unavailable_no_explicit_historical_reference"
    if head_ref != "HEAD" and (args.head_ref or detected_pr is not None):
        try:
            inventory = subprocess.run(
                ["git", "-C", str(repo_path), "diff", "--name-only", "--no-renames",
                 "-z", f"{base_ref}..{head_ref}"],
                capture_output=True, text=True, check=True,
            ).stdout
            historical_files = [path for path in inventory.split("\0") if path]
            historical_status = "post_execution_historical_file_inventory"
        except subprocess.CalledProcessError as error:
            historical_status = "historical_file_inventory_failed"
            log_lines.append(f"Historical file inventory failed; overlap metrics are unavailable: {error}")

    stage_seconds = {"localization_including_materialization": localization_seconds}
    stage_seconds.update(mcp_payload.get("stage_seconds") or {})
    pipeline = build_pipeline_metrics(
        localization=localization, localized_files=localized_files,
        baseline=original_code_by_file,
        initial=mcp_payload.get("initial_generated_code_by_file"),
        final=generated_code_by_file, baseline_status=baseline_status,
        plan=mcp_payload["plan"], apply_results=apply_results,
        repair_rounds=_sanitize_build_repair_rounds(mcp_payload.get("build_repair"))
        + _sanitize_test_repair_rounds(mcp_payload.get("test_repair")),
        verification=verification_gate,
        historical_files=historical_files, historical_status=historical_status,
        stage_seconds=stage_seconds, planning_input_files=planning_input_files,
        planning_input_bytes=planning_input_bytes, issue_prompt=issue_prompt,
        context_payload_bytes=len(json.dumps(
            mcp_payload["context"], ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")),
        apply_seconds=mcp_payload.get("apply_seconds"),
    )
    pipeline["apply_seconds"] = mcp_payload.get("apply_seconds") or {}
    pipeline["verification_calls"] = mcp_payload.get("verification_calls") or []
    generated_diff_by_file: dict[str, str] = {}
    for target_file in target_files:
        generated_diff_by_file[target_file] = "\n".join(
            difflib.unified_diff(
                original_code_by_file.get(target_file, "").splitlines(),
                generated_code_by_file.get(target_file, "").splitlines(),
                fromfile=f"{base_ref}:{target_file}",
                tofile="generated_solution",
                lineterm="",
            )
        )

    original_code = "\n\n".join(
        f"### FILE: {path}\n{original_code_by_file.get(path, '')}"
        for path in target_files
    )
    reference_modified_code = "\n\n".join(
        f"### FILE: {path}\n{reference_modified_by_file.get(path, '')}"
        for path in target_files
    )
    generated_code = "\n\n".join(
        f"### FILE: {path}\n{generated_code_by_file.get(path, '')}"
        for path in target_files
    )

    reference_unified_diff = "\n\n".join(
        [
            f"### FILE: {path}\n{reference_diff_by_file.get(path, '')}"
            for path in target_files
        ]
    )
    generated_unified_diff = "\n\n".join(
        [
            f"### FILE: {path}\n{generated_diff_by_file.get(path, '')}"
            for path in target_files
        ]
    )

    llm_debug_files: list[str] = []
    llm_debug_dir = None
    if args.metrics_llm_debug_dir:
        llm_debug_dir = Path(args.metrics_llm_debug_dir).resolve()
        llm_debug_files = _write_llm_debug_artifacts(
            debug_dir=llm_debug_dir,
            issue_prompt=issue_prompt,
            original_code=original_code,
            reference_modified_code=reference_modified_code,
            mcp_payload=mcp_payload,
            generated_code_for_diff=generated_code,
        )
        log_lines.append(
            f"LLM debug artifacts written to {llm_debug_dir} ({len(llm_debug_files)} files)."
        )

    evaluator = ExperimentMetricsEvaluator(
        readability_model=readability_model, source_scope_policy=source_scope_policy,
    )
    structural_before = {path: original_code_by_file[path] for path in target_files}
    structural_after = {path: generated_code_by_file[path] for path in target_files}
    try:
        if source_scope_policy and structural_config_path:
            structural_before = production_sources(structural_before, source_scope_policy)
            structural_after = production_sources(structural_after, source_scope_policy)
        structural = _evaluate_structural_block(
            structural_config_path,
            repo_path, base_ref, structural_before, structural_after, log_lines,
            registered_config=registered_structural_config,
            baseline_status={path: baseline_status[path] for path in structural_before}
            if capture_sources else None,
        )
    except ValueError as error:
        reason = f"Production structural metrics unavailable: {error}"
        logger.error(reason)
        log_lines.append(reason)
        structural = {"status": "unavailable", "reason": reason}
    if source_scope_policy:
        structural.update(
            source_role="production", measurement_extent="selected_files",
            source_scope_policy_sha256=source_scope_policy.sha256,
        )
    if structural["status"] == "ok":
        comparison = structural["comparison"]
        mcp_payload["judgement"].update(
            objective_metrics=comparison,
            effectiveness_verdict=comparison["effectiveness_verdict"],
            objective_metrics_reason=comparison["rationale"],
        )
    measurement_snapshot = None
    if capture_sources:
        measurement_snapshot = MeasurementSnapshot(
            base_commit=base_ref,
            before={
                path: {"source": original_code_by_file[path], "sha256": source_hash(original_code_by_file[path])}
                for path in target_files
            },
            after={
                path: {"source": generated_code_by_file[path], "sha256": source_hash(generated_code_by_file[path])}
                for path in target_files
            },
            baseline_status={path: baseline_status[path] for path in target_files},
        ).model_dump(mode="json")

    solid_delta_payload: dict[str, Any] | None = None
    if args.sonar_url and args.sonar_token and args.sonar_project_key:
        try:
            sonar_client = SonarQubeClient(
                base_url=args.sonar_url, token=args.sonar_token
            )

            rule_keys = [
                item.strip()
                for item in (args.sonar_rule_keys or "").split(",")
                if item.strip()
            ]
            severities = [
                item.strip().upper()
                for item in (args.sonar_severities or "").split(",")
                if item.strip()
            ]
            component_keys = [
                item.strip()
                for item in (args.sonar_component_keys or "").split(",")
                if item.strip()
            ]

            before_query = SonarIssueQuery(
                project_key=args.sonar_project_key,
                branch=args.sonar_before_branch,
                pull_request=args.sonar_before_pr,
                rule_keys=rule_keys,
                severities=severities,
                component_keys=component_keys or target_files,
            )
            after_query = SonarIssueQuery(
                project_key=args.sonar_project_key,
                branch=args.sonar_after_branch,
                pull_request=args.sonar_after_pr,
                rule_keys=rule_keys,
                severities=severities,
                component_keys=component_keys or target_files,
            )

            violations_before = sonar_client.count_issues(before_query)
            violations_after = sonar_client.count_issues(after_query)
            solid_delta = evaluator.solid_violation_delta(
                violations_before, violations_after
            )
            solid_delta_payload = {
                "violations_before": solid_delta.violations_before,
                "violations_after": solid_delta.violations_after,
                "delta": solid_delta.delta,
                "absolute_delta": solid_delta.absolute_delta,
                "source": "sonarqube",
            }
            log_lines.append(
                "SOLID delta from SonarQube computed: "
                f"before={violations_before}, after={violations_after}, delta={solid_delta.delta:.4f}"
            )
        except Exception as exc:
            log_lines.append(
                f"SOLID SonarQube evaluation skipped due to error: {type(exc).__name__}: {exc}"
            )

    original_metrics = evaluator.evaluate_all(
        generated_code=original_code,
        source_files={path: original_code_by_file[path] for path in target_files},
        reference_code=original_code,
        requirements=[issue_prompt],
        artifacts=original_code,
        test_total=None,
        compute_semantic_similarity=not getattr(args, "skip_semantic_similarity", False),
    )
    gate_test_pass_rate = verification_gate.get("test_pass_rate")
    gate_test_total = None
    gate_test_failures = None
    gate_test_errors = 0
    if isinstance(gate_test_pass_rate, dict):
        gate_test_total = int(gate_test_pass_rate.get("total", 0))
        gate_test_failures = int(gate_test_pass_rate.get("failures", 0))
        gate_test_errors = int(gate_test_pass_rate.get("errors", 0))

    modified_metrics = evaluator.evaluate_all(
        generated_code=generated_code,
        source_files={path: generated_code_by_file[path] for path in target_files},
        reference_code=original_code,
        requirements=[issue_prompt],
        artifacts=generated_code,
        test_total=gate_test_total,
        test_failures=gate_test_failures,
        test_errors=gate_test_errors,
        compute_semantic_similarity=not getattr(args, "skip_semantic_similarity", False),
    )

    def metric_difference(group: str, key: str) -> float | None:
        before, after = original_metrics[group].get(key), modified_metrics[group].get(key)
        return None if before is None or after is None else after - before

    delta = {
        "solid_violation_delta": (
            solid_delta_payload.get("delta")
            if solid_delta_payload is not None
            else None
        ),
        "cognitive_complexity": metric_difference("complexity", "cognitive_complexity"),
        "cyclomatic_complexity": metric_difference("complexity", "cyclomatic_complexity"),
        "buse_weimer": metric_difference("readability", "buse_weimer"),
        "without_comments_debug": metric_difference("readability", "without_comments_debug"),
        "buse_weimer_proxy": None,
    }

    report = {
        "run": {
            "execution_id": args.execution_id,
            "started_at": run_started,
            "finished_at": datetime.now(timezone.utc).isoformat(),
        },
        "issue": {
            "url": parsed_issue.url,
            "owner": parsed_issue.owner,
            "repo": parsed_issue.repo,
            "number": parsed_issue.issue_number,
            "title": issue.get("title"),
            "state": issue.get("state"),
            "discussion": discussion.model_dump(),
        },
        "subject": {
            "repo_path": str(repo_path),
            "target_file": target_files[0] if target_files else None,
            "target_files": target_files,
            "target_file_count": len(target_files),
            "candidate_paths": pr_candidate_files or [],
            "candidate_source": (
                "explicit_candidate_paths"
                if pr_candidate_files
                else "repository_discovery"
            ),
            "localizer": {
                "strategy_count": len(localizer.strategies),
                "relative_score_threshold": localizer.min_relative_score,
                "details": localization.details,
                "selected_files": localized_files,
            },
            "base_ref": base_ref,
            "head_ref": head_ref,
            "linked_pr_number": detected_pr,
            "generated_code_source": (
                "mcp_apply_plan_swe_code_change"
                if any(
                    isinstance(payload, dict)
                    and not payload.get("used_fallback_to_original", False)
                    for payload in apply_results.values()
                )
                else "original_code_fallback"
            ),
            "apply_outcomes": {
                path: payload.get("apply_outcome")
                for path, payload in apply_results.items()
                if isinstance(payload, dict)
            },
            "apply_outcome_counts": _count_apply_outcomes(apply_results),
        },
        "run_config": {
            "swe_runtime": {
                "sha256": canonical_hash(config.model_dump(mode="json")),
                "judge_strictness": config.judging.strictness,
                "task_prompt_sha256": source_hash(task_prompt) if task_prompt is not None else None,
            },
            "auto_repair": {
                "controller": "llm",
                "mode": repair_execution.repair_mode,
                "concurrency": repair_execution.repair_concurrency,
                "max_seconds": repair_execution.repair_agent_max_seconds,
                "max_build_attempts": repair_execution.max_build_repair_attempts,
            },
            "github": {
                "api_base": gh_client.api_base,
                "authenticated": gh_client.authenticated,
                "detected_pr": detected_pr,
                "max_issue_comments": args.max_issue_comments,
            },
            "llm": {
                "model": args.model,
                "endpoint": args.model_endpoint,
                "temperature": None if getattr(args, "sampling_controls_unavailable", False) else args.temperature,
                "seed": None if getattr(args, "sampling_controls_unavailable", False) else args.seed,
                "sampling_control_status": "unsupported" if getattr(args, "sampling_controls_unavailable", False) else "requested-not-independently-verified",
                "notes": "Model and endpoint are passed through env vars to MCP tools. Unsupported sampling controls are not experimental controls.",
            },
            "mcp_server": {
                "command": mcp_payload["server"]["command"],
                "args": mcp_payload["server"]["args"],
                "cwd": mcp_payload["server"]["cwd"],
                "json_response": True,
            },
            "metrics": {
                "measurement_mode": getattr(args, "measurement_mode", "standard"),
                "pipeline_metric_version": pipeline["metric_version"],
                "semantic_similarity_model": (
                    None if getattr(args, "skip_semantic_similarity", False)
                    else "microsoft/codebert-base"
                ),
                "semantic_similarity_status": (
                    "disabled-by-request"
                    if getattr(args, "skip_semantic_similarity", False)
                    else "enabled"
                ),
                "requirements_coverage_strategy": "token-coverage",
                "source_metric_protocol": "source-functions-v2",
                "complexity_instrument": original_metrics["complexity"].get("instrument"),
                "readability_instrument": original_metrics["readability"].get("instrument"),
                "test_pass_rate_source": verification_gate.get(
                    "test_pass_rate_source", "not-run"
                ),
                "readability": ["buse_weimer", "without_comments_debug", "llm_evaluation"],
                "solid_delta_source": "sonarqube" if solid_delta_payload else "not-run",
                "sonarqube": {
                    "enabled": bool(
                        args.sonar_url and args.sonar_token and args.sonar_project_key
                    ),
                    "url": args.sonar_url,
                    "project_key": args.sonar_project_key,
                    "before_branch": args.sonar_before_branch,
                    "after_branch": args.sonar_after_branch,
                    "before_pr": args.sonar_before_pr,
                    "after_pr": args.sonar_after_pr,
                    "rule_keys": [
                        item.strip()
                        for item in (args.sonar_rule_keys or "").split(",")
                        if item.strip()
                    ],
                    "severities": [
                        item.strip().upper()
                        for item in (args.sonar_severities or "").split(",")
                        if item.strip()
                    ],
                    "component_keys": [
                        item.strip()
                        for item in (args.sonar_component_keys or "").split(",")
                        if item.strip()
                    ],
                },
                "llm_debug_dir": str(llm_debug_dir) if llm_debug_dir else None,
                "llm_debug_files": llm_debug_files,
                "verification_gate": {
                    "enabled": verification_gate.get("enabled", True),
                    "timeout_seconds": args.verification_timeout_seconds,
                },
            },
        },
        "mcp": {
            "tool_names": mcp_payload["tool_names"],
            "plan": mcp_payload["plan"],
            "context": mcp_payload["context"],
            "apply": mcp_payload.get("apply"),
            "apply_results": mcp_payload.get("apply_results", {}),
            "build_repair": _sanitize_build_repair_rounds(
                mcp_payload.get("build_repair")
            ),
            "test_repair": _sanitize_test_repair_rounds(mcp_payload.get("test_repair")),
            "judgement": mcp_payload["judgement"],
        },
        "testability_gate": {
            "build_status": verification_gate["testability_gate"]["build_status"],
            "test_status": verification_gate["testability_gate"]["test_status"],
            "reason": verification_gate["testability_gate"]["reason"],
        },
        "diff": {
            "reference_unified_diff": reference_unified_diff,
            "generated_unified_diff": generated_unified_diff,
            "reference_unified_diff_by_file": reference_diff_by_file,
            "generated_unified_diff_by_file": generated_diff_by_file,
        },
        "metrics": {
            "pipeline": pipeline,
            "design_quality": {
                "solid_violation_delta": solid_delta_payload,
                "structural": structural,
            },
            "original": original_metrics,
            "modified": modified_metrics,
            "delta": delta,
        },
        "measurement_snapshot": measurement_snapshot,
        "logs": {
            "lines": log_lines,
        },
        "verification": verification_gate,
    }
    pipeline["runner_processing_seconds"] = time.perf_counter() - experiment_started
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run generic MCP issue experiment")
    parser.add_argument(
        "--source-scope-config",
        help="Registered source-role path rules; production is primary, with separate test/auxiliary/all-source diagnostics.",
    )
    parser.add_argument(
        "--readability-model-config",
        help="Registered local Buse-Weimer Java/JAR/hash configuration; absent means unavailable, never proxy fallback.",
    )
    parser.add_argument("--issue-url", required=True, help="GitHub issue URL")
    parser.add_argument("--repo-path", required=True, help="Local repository path")
    parser.add_argument("--swe-config", help="Explicit SWE runtime snapshot shared with the MCP subprocess.")
    parser.add_argument("--task-prompt-file", help="Human-authored task wording added to the same issue evidence.")
    parser.add_argument("--sampling-controls-unavailable", action="store_true", help="Report seed/temperature as unsupported, not controlled experimental parameters.")
    parser.add_argument(
        "--skip-semantic-similarity",
        action="store_true",
        help="Skip CodeBERT similarity and its model download; report the metric as unavailable.",
    )
    parser.add_argument(
        "--measurement-mode",
        choices=("standard", "capture", "required"),
        default="standard",
        help=(
            "capture pins and saves before/final sources without requiring M-1; "
            "required also validates an explicit M-1 configuration before inference, "
            "attempts both snapshots independently of verification/judgment, saves "
            "replayable sources, and exits 2 after reporting unavailable M-1."
        ),
    )
    parser.add_argument(
        "--structural-analysis-config",
        help="Pre-registered JSON protocol and analyzer configuration for M-1. Omission explicitly records not-run.",
    )
    parser.add_argument(
        "--candidate-files",
        default="",
        help=(
            "Optional comma-separated candidate files for a controlled experiment. "
            "When omitted, the localizer searches the repository normally."
        ),
    )
    parser.add_argument(
        "--enable-nlp-localizer",
        action="store_true",
        help="Enable semantic NLP localizer strategy (TF-IDF cosine).",
    )
    parser.add_argument(
        "--localizer-relative-score-threshold",
        type=float,
        default=RepositoryIssueLocalizer.DEFAULT_MIN_RELATIVE_SCORE,
        help=(
            "Select every file whose score reaches this fraction of the best "
            "localization score; this does not limit the number of files."
        ),
    )
    parser.add_argument("--base-ref", default="HEAD", help="Git reference for baseline")
    parser.add_argument(
        "--head-ref",
        default=None,
        help="Git reference for candidate code. If omitted, PR ref is auto-resolved.",
    )
    parser.add_argument(
        "--pull-request-number",
        type=int,
        default=None,
        help="Optional explicit pull request number linked to the issue.",
    )
    parser.add_argument(
        "--auto-detect-pr",
        action="store_true",
        help=(
            "Detect linked PR from issue references only after execution for paired validation."
        ),
    )
    parser.add_argument(
        "--max-issue-comments",
        type=int,
        default=200,
        help="Maximum number of comments to fetch from GitHub issue API.",
    )
    parser.add_argument(
        "--max-issue-evidence-chars",
        type=int,
        default=20000,
        help="Maximum selected issue/comment body characters; complete code fences are preserved.",
    )
    parser.add_argument(
        "--issue-context-cutoff",
        default=None,
        help="Optional timezone-qualified ISO timestamp; exclude later comments and reject later-edited issue bodies.",
    )
    parser.add_argument(
        "--github-token", default=None, help="GitHub token for API requests"
    )
    parser.add_argument(
        "--nfr-focus",
        default="",
        help="Removed override: NFR focus is always inferred; nonempty values are rejected.",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("DEFAULT_MODEL"),
        help="Model name for MCP tools",
    )
    parser.add_argument(
        "--model-endpoint",
        default=os.getenv("DEFAULT_MODEL_ENDPOINT"),
        help="Model endpoint for MCP tools",
    )
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--sonar-url",
        default=os.getenv("SONAR_HOST_URL"),
        help="SonarQube base URL (for example https://sonar.mycompany.com)",
    )
    parser.add_argument(
        "--sonar-token",
        default=os.getenv("SONAR_TOKEN"),
        help="SonarQube user token",
    )
    parser.add_argument(
        "--sonar-project-key",
        default=os.getenv("SONAR_PROJECT_KEY"),
        help="SonarQube project key",
    )
    parser.add_argument(
        "--sonar-before-branch",
        default=None,
        help="Branch name for baseline count",
    )
    parser.add_argument(
        "--sonar-after-branch",
        default=None,
        help="Branch name for treatment count",
    )
    parser.add_argument(
        "--sonar-before-pr",
        default=None,
        help="PR key/id for baseline count (alternative to branch)",
    )
    parser.add_argument(
        "--sonar-after-pr",
        default=None,
        help="PR key/id for treatment count (alternative to branch)",
    )
    parser.add_argument(
        "--sonar-rule-keys",
        default="",
        help="Comma-separated Sonar rule keys used as SOLID proxy",
    )
    parser.add_argument(
        "--sonar-severities",
        default="MAJOR,CRITICAL,BLOCKER",
        help="Comma-separated severities filter for Sonar issues",
    )
    parser.add_argument(
        "--sonar-component-keys",
        default="",
        help="Comma-separated Sonar component keys to scope issue counting",
    )
    parser.add_argument(
        "--out-json",
        default="reports/openssl_issue_31332_experiment.json",
        help="Path to detailed JSON report",
    )
    parser.add_argument(
        "--out-md",
        default="reports/openssl_issue_31332_summary.md",
        help="Path to markdown summary",
    )
    parser.add_argument(
        "--out-csv",
        default="reports/openssl_issue_31332_metrics.csv",
        help="Path to CSV metrics",
    )
    parser.add_argument(
        "--out-log",
        default="reports/openssl_issue_31332_execution.log",
        help="Path to execution log",
    )
    parser.add_argument(
        "--metrics-llm-debug-dir",
        default=None,
        help=(
            "Optional folder to export per-call markdown debug files with raw LLM "
            "responses and extracted code blocks."
        ),
    )
    parser.add_argument(
        "--execution-id",
        default=None,
        help=(
            "Execution identifier used in metadata and output templates. "
            "Defaults to UTC timestamp when omitted."
        ),
    )
    parser.add_argument(
        "--verification-timeout-seconds",
        type=int,
        default=300,
        help="Timeout (seconds) for each build/test command in pre-judgement verification gate.",
    )
    parser.add_argument(
        "--skip-verification-gate",
        action="store_true",
        help="Skip the pre-judgement verification gate (build/test discovery and execution).",
    )
    parser.add_argument(
        "--max-build-repair-attempts",
        type=int,
        default=None,
        help=(
            "Maximum diagnostic-guided repair rounds when the generated code parses "
            "but fails to compile. Use 0 to disable the build repair loop."
        ),
    )
    parser.add_argument("--repair-mode", choices=["loop", "tree"], default=None)
    parser.add_argument("--repair-concurrency", type=int, default=None)
    parser.add_argument("--repair-agent-max-seconds", type=int, default=None)
    parser.add_argument(
        "--clean-output",
        action="store_true",
        help="Delete output artifacts for the selected output paths before writing new ones.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    workspace_root = Path(__file__).resolve().parents[2]
    load_dotenv(workspace_root / ".env")
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.swe_config:
        runtime_path = Path(args.swe_config).resolve()
        if not runtime_path.is_file():
            raise FileNotFoundError(f"Explicit SWE configuration is missing: {runtime_path}")
        os.environ["SWE_MCP_CONFIG_PATH"] = str(runtime_path)

    execution_id = args.execution_id or _default_execution_id()
    args.execution_id = execution_id
    args.out_json = _render_with_execution_id(args.out_json, execution_id)
    args.out_md = _render_with_execution_id(args.out_md, execution_id)
    args.out_csv = _render_with_execution_id(args.out_csv, execution_id)
    args.out_log = _render_with_execution_id(args.out_log, execution_id)
    args.metrics_llm_debug_dir = _render_with_execution_id(
        args.metrics_llm_debug_dir,
        execution_id,
    )

    out_json = Path(args.out_json).resolve()
    out_md = Path(args.out_md).resolve()
    out_csv = Path(args.out_csv).resolve()
    out_log = Path(args.out_log).resolve()
    out_files_csv = out_csv.with_name(f"{out_csv.stem}.files.csv")
    if out_files_csv in {out_json, out_md, out_csv, out_log}:
        raise ValueError("Derived file-trace CSV collides with another report output.")

    if args.clean_output:
        out_json.unlink(missing_ok=True)
        out_md.unlink(missing_ok=True)
        out_csv.unlink(missing_ok=True)
        out_log.unlink(missing_ok=True)
        out_files_csv.unlink(missing_ok=True)
        if args.metrics_llm_debug_dir:
            debug_dir = Path(args.metrics_llm_debug_dir).resolve()
            for old_md in debug_dir.glob("*.md"):
                old_md.unlink(missing_ok=True)

    try:
        report = _run_experiment(args)
    except (Exception, KeyboardInterrupt) as error:
        from src.service.evidence_io import write_json_atomic
        checkpoint_path = out_json.with_suffix(".checkpoint.json")
        checkpoint = (
            json.loads(checkpoint_path.read_bytes()) if checkpoint_path.exists() else {}
        )
        checkpoint.update(
            status="failed", error=f"{type(error).__name__}: {error}",
            execution_id=execution_id,
        )
        write_json_atomic(checkpoint_path, checkpoint)
        logger.exception("Experiment failed; retained evidence in %s", checkpoint_path)
        raise
    rows = metrics_rows(report)

    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    from src.service.evidence_io import write_json_atomic
    checkpoint_path = out_json.with_suffix(".checkpoint.json")
    if checkpoint_path.exists():
        checkpoint = json.loads(checkpoint_path.read_bytes())
        checkpoint.update(
            status="completed", final_report=str(out_json),
            final_report_sha256=hashlib.sha256(out_json.read_bytes()).hexdigest(),
            testability_gate=report.get("testability_gate"),
        )
        write_json_atomic(checkpoint_path, checkpoint)
    write_csv_report(out_csv, rows)
    write_file_trace_csv(out_files_csv, report["metrics"]["pipeline"]["files"])
    write_log_report(out_log, report["logs"]["lines"])
    write_markdown_report(out_md, report, rows, out_json, out_csv, out_log, file_trace_csv_path=out_files_csv)

    judgement = report["mcp"].get("judgement")
    if isinstance(judgement, dict):
        verdict = judgement.get("overall_verdict", "n/a")
    else:
        verdict = "n/a"

    print("=== Experiment completed ===")
    print(f"Execution ID: {execution_id}")
    print(f"Issue: {report['issue']['url']}")
    print(f"Target files: {report['subject'].get('target_file_count', 1)}")
    print(f"Verdict: {verdict}")
    print(f"JSON report: {out_json}")
    print(f"Markdown report: {out_md}")
    print(f"CSV report: {out_csv}")
    print(f"File trace CSV: {out_files_csv}")
    print(f"Log report: {out_log}")
    if args.measurement_mode == "required" and report["metrics"]["design_quality"]["structural"]["status"] != "ok":
        print("Required M-1 measurement unavailable; diagnostic reports were saved.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
