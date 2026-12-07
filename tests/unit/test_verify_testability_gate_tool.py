from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.mcp.tools.verify_testability_gate_tool import VerifyTestabilityGateTool
from src.models.swe_config import SweMcpConfig


def _dummy_registry():
    return object()


@pytest.mark.parametrize("error", [FileNotFoundError("missing runtime"), ValueError("invalid runtime")])
def test_verification_config_errors_are_not_replaced_with_defaults(error):
    def create_context():
        raise error

    tool = VerifyTestabilityGateTool(
        SimpleNamespace(_create_swe_server_context=create_context)
    )

    with pytest.raises(type(error), match=str(error)):
        tool._load_verification_config()


def test_explicit_runtime_controls_baseline_verification_commands(tmp_path):
    runtime_path = tmp_path / "runtime.yaml"
    runtime_path.write_text(
        "verification:\n"
        "  project_type: dotnet\n"
        "  language_overrides:\n"
        "    c#:\n"
        "      build_command: [dotnet, build, Subject.csproj, --no-restore]\n"
        "      test_command: [dotnet, test, Subject.Tests.csproj, --no-build]\n"
        "      pre_build_commands: []\n",
        encoding="utf-8",
    )
    tool = VerifyTestabilityGateTool(
        SimpleNamespace(
            _create_swe_server_context=lambda: SimpleNamespace(
                config=SweMcpConfig.load(str(tmp_path), config_path=str(runtime_path))
            )
        )
    )

    commands = tool._discover_verification_commands(
        repo_path=tmp_path,
        junit_xml_path=tmp_path / "junit.xml",
        coverage_xml_path=tmp_path / "coverage.xml",
        changed_files=[],
        verification_config=tool._load_verification_config(),
    )

    assert commands["build_command"] == ["dotnet", "build", "Subject.csproj", "--no-restore"]
    assert commands["test_command"] == ["dotnet", "test", "Subject.Tests.csproj", "--no-build"]


def test_empty_candidate_uses_declared_selection_and_keeps_real_failure_category(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(
        _dummy_registry(), verification_config={
            "selection_files": ["Subject.cs"], "build_recovery_policy": "disabled",
        }
    )

    def setup(command, **kwargs):
        if "add" in command:
            from src.service.source_text import write_source
            write_source(Path(command[-2]) / "Subject.cs", "class Subject {}")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("src.mcp.tools.verify_testability_gate_tool.subprocess.run", setup)

    def discover(**kwargs):
        assert kwargs["changed_files"] == ["Subject.cs"]
        return {"project_type": "dotnet", "build_command": ["dotnet", "build"]}

    monkeypatch.setattr(tool, "_discover_verification_commands", discover)
    monkeypatch.setattr(tool, "_run_command_with_timeout", lambda *args, **kwargs: {
        "status": "fail", "exit_code": 1, "stdout_tail": "NU1301 SSL HandshakeFailure",
    })
    result = tool.execute(str(tmp_path), "base", {})
    assert result["failure_category"] == "dependency_tls"
    assert result["build"]["failure_category"] == "dependency_tls"
    assert result["selection_files"] == ["Subject.cs"]
    assert result["test"]["status"] == "not-run"


def test_build_recovery_integration_records_every_command_and_duration(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(tool, "_load_verification_config", lambda: {"build_recovery_policy": "known"})
    monkeypatch.setattr(tool, "_discover_verification_commands", lambda **kwargs: {
        "project_type": "dotnet", "build_command": ["dotnet", "build", "Tests.csproj"],
    })
    initial = {"status": "fail", "duration_seconds": 2.0, "stdout": "error MSB4019"}
    final = {"status": "pass", "duration_seconds": 4.0, "recovery_command": ["recovered"]}
    monkeypatch.setattr(tool, "_run_command_with_timeout", lambda *args, **kwargs: initial)

    def recover(**kwargs):
        assert kwargs["failed"] is initial
        assert kwargs["policy"] == "known"
        assert 0 < kwargs["timeout_seconds"] <= 20
        return final, [
            {"action": "run_candidate", "command": ["fallback1"],
             "result": {"status": "fail", "duration_seconds": 3.0}},
            {"action": "run_candidate", "command": ["recovered"],
             "result": {"status": "pass", "duration_seconds": 4.0}},
        ]

    monkeypatch.setattr("src.mcp.tools.verify_testability_gate_tool.recover_build", recover)
    result = tool.execute(str(tmp_path), "HEAD", {}, timeout_seconds=20)
    assert result["build"]["status"] == "pass"
    assert result["build"]["command"] == ["recovered"]
    assert result["build"]["duration_seconds"] == 9.0
    assert [stage["command"] for stage in result["build"]["stages"]] == [
        ["dotnet", "build", "Tests.csproj"], ["fallback1"], ["recovered"],
    ]


@pytest.mark.parametrize("failed,extra_error,expected", [(0, "", "warning"), (1, "", "fail"), (0, "\nerror CS1002: broken", "fail")])
@pytest.mark.parametrize("coverage_policy", ["warning", "fail"])
def test_custom_trx_metrics_survive_failures_and_only_coverage_becomes_warning(
    monkeypatch, tmp_path, failed, extra_error, expected, coverage_policy,
):
    tool = VerifyTestabilityGateTool(
        _dummy_registry(),
        verification_config=SweMcpConfig(
            verification={"coverage_failure_policy": coverage_policy}
        ).verification,
    )
    if coverage_policy == "fail" and expected == "warning":
        expected = "fail"
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(tool, "_preserve_artifact", lambda path, logs: str(path))
    monkeypatch.setattr(tool, "_discover_verification_commands", lambda **kwargs: {
        "project_type": "dotnet", "build_command": ["build"],
        "test_command": ["test", "tests.csproj", "--results-directory", str(kwargs["repo_path"] / "results")],
    })

    def run(command, cwd, timeout_seconds):
        output = ""
        if command[0] == "test":
            directory = cwd / "results"
            directory.mkdir()
            (directory / "verification.trx").write_text(
                f'<TestRun><Counters total="2" executed="2" passed="{2 - failed}" failed="{failed}" /></TestRun>',
                encoding="utf-8",
            )
            (cwd / "coverage.cobertura.xml").write_text('<coverage line-rate="0.9996" />', encoding="utf-8")
            output = "coverlet.msbuild.targets(72,5): error : The minimum line coverage is below the specified 100" + extra_error
        return {
            "status": "pass" if command[0] == "build" else "fail",
            "exit_code": 0 if command[0] == "build" else 1,
            "stdout": output, "stderr": "", "stdout_tail": output,
            "stderr_tail": "", "timed_out": False, "duration_seconds": 0.1,
        }

    monkeypatch.setattr(tool, "_run_command_with_timeout", run)
    result = tool.execute(str(tmp_path), "HEAD", {})
    assert result["testability_gate"]["test_status"] == expected
    assert result["test"]["exit_code"] == 1
    assert result["junit"]["totals"]["failures"] == failed
    assert result["test_pass_rate"]["rate"] == (2 - failed) / 2
    assert result["coverage"]["line_percent"] == pytest.approx(99.96)
    assert bool(result["warnings"]) is (failed == 0 and not extra_error)


@pytest.mark.parametrize("first,last,expected", [
    ("pass", "pass", "pass"),
    ("fail", "pass", "fail"),
    ("fail", "coverage", "fail"),
    ("coverage", "coverage", "warning"),
])
def test_all_selected_suites_run_and_preserve_distinct_native_results(
    monkeypatch, tmp_path, first, last, expected,
):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    commands = []

    def discover(**kwargs):
        root = kwargs["repo_path"]
        tests = [
            ["test", mode, "--results-directory", str(root / f"suite-{index}")]
            for index, mode in enumerate((first, last))
        ]
        return {"build_command": ["build"], "test_command": tests[0], "test_commands": tests}

    monkeypatch.setattr(tool, "_discover_verification_commands", discover)

    def run(command, cwd, timeout_seconds):
        commands.append(command)
        mode = command[1] if command[0] == "test" else "pass"
        if command[0] == "test":
            directory = Path(command[-1])
            directory.mkdir()
            (directory / "results.trx").write_text(
                '<TestRun><Counters total="2" executed="2" passed="2" failed="0" /></TestRun>',
                encoding="utf-8",
            )
        return {
            "status": "pass" if mode == "pass" else "fail",
            "exit_code": 0 if mode == "pass" else 1,
            "stdout": (
                "coverlet.msbuild.targets(72,5): error : The minimum line coverage is below the specified 100"
                if mode == "coverage" else ""
            ),
            "duration_seconds": 0.1,
        }

    def preserve(path, logs):
        destination = tmp_path / f"{path.parent.name}-{path.name}"
        shutil.copyfile(path, destination)
        return str(destination)

    monkeypatch.setattr(tool, "_run_command_with_timeout", run)
    monkeypatch.setattr(tool, "_preserve_artifact", preserve)
    result = tool.execute(str(tmp_path), "base", {})
    assert len(commands) == 3
    assert result["test"]["status"] == expected
    assert len(result["test"]["stages"]) == 2
    assert result["junit"]["totals"]["tests"] == 4
    assert len(result["junit"]["paths"]) == 2
    assert all(Path(path).is_file() for path in result["junit"]["paths"])


def test_test_budget_cannot_publish_partial_suite_execution_as_a_pass(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(tool, "_discover_verification_commands", lambda **kwargs: {
        "build_command": ["build"], "test_command": ["test", "one"],
        "test_commands": [["test", "one"], ["test", "two"]],
    })
    clock = [0.0]
    monkeypatch.setattr("src.mcp.tools.verify_testability_gate_tool.time.monotonic", lambda: clock[0])

    def run(command, **kwargs):
        if command[0] == "test":
            clock[0] += 11
        return {"status": "pass", "exit_code": 0, "duration_seconds": 0.1}

    monkeypatch.setattr(tool, "_run_command_with_timeout", run)
    result = tool.execute(str(tmp_path), "base", {}, timeout_seconds=10)
    assert result["test"]["status"] == "timeout"
    assert result["test"]["stages"][-1]["not_started"] is True
    assert result["failure_category"] == "timeout"


def test_discovery_only_exports_portable_plan_without_executing_build_or_tests(monkeypatch, tmp_path):
    from src.experiments.verification_plan import discover_plan
    from src.models.swe_config import VerificationConfig

    def setup(command, **kwargs):
        assert command[0] == "git"
        if "add" in command:
            root = Path(command[-2])
            (root / "Core.csproj").write_text("<Project/>", encoding="utf-8")
            (root / "Contract.csproj").write_text(
                '<Project><PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup>'
                '<ItemGroup><ProjectReference Include="Core.csproj"/></ItemGroup></Project>',
                encoding="utf-8",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("src.mcp.tools.verify_testability_gate_tool.subprocess.run", setup)

    def forbidden(*args, **kwargs):
        raise AssertionError("Inspection must not execute build/test commands.")

    monkeypatch.setattr(VerifyTestabilityGateTool, "_run_command_with_timeout", forbidden)
    plan = discover_plan(tmp_path, "a" * 40, VerificationConfig(
        project_type="dotnet", discovery={"projects": ["Core.csproj"]},
    ))
    assert plan["status"] == "resolved"
    assert plan["verification"] == "not_run"
    assert plan["discovery"]["working_directory"] == "{repo_path}"
    assert plan["discovery"]["evidence"]["test_projects"] == ["Contract.csproj"]
    assert plan["discovery"]["test_command"][2] == "Contract.csproj"


def test_declared_selection_never_hides_new_candidate_files(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(
        _dummy_registry(), verification_config={"selection_files": ["Pinned.cs"]},
    )

    def setup(command, **kwargs):
        if "add" in command:
            (Path(command[-2]) / "Pinned.cs").write_text("class Pinned {}", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def discover(**kwargs):
        assert kwargs["changed_files"] == ["Pinned.cs", "New.cs"]
        return {"build_command": ["build"]}

    monkeypatch.setattr("src.mcp.tools.verify_testability_gate_tool.subprocess.run", setup)
    monkeypatch.setattr(tool, "_discover_verification_commands", discover)
    result = tool.execute(
        str(tmp_path), "base", {"New.cs": "class New {}"}, discovery_only=True,
    )
    assert result["discovery_only"] is True
    assert result["build"]["status"] == result["test"]["status"] == "not-run"


def test_plan_cli_persists_unresolved_discovery_without_success_fallback(monkeypatch, tmp_path, caplog):
    import json

    from src.experiments import verification_plan

    def unresolved(*args):
        raise ValueError("Multiple verification ecosystems detected.")

    monkeypatch.setattr(verification_plan, "discover_plan", unresolved)
    destination = tmp_path / "plan.json"
    assert verification_plan.main([
        "--repo-path", str(tmp_path), "--base-ref", "a" * 40,
        "--output", str(destination),
    ]) == 2
    data = json.loads(destination.read_text())
    assert data["status"] == "unresolved"
    assert data["verification"] == "not_run"
    assert "Multiple verification ecosystems" in caplog.text


def test_same_trx_through_different_directory_spellings_is_counted_once(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    artifacts = tmp_path / ".experiment_artifacts"
    artifacts.mkdir()
    (artifacts / "verification.trx").write_text(
        '<TestRun><Counters total="2" executed="2" passed="1" failed="1" /></TestRun>'
    )
    directories = VerifyTestabilityGateTool._result_directories(
        ["dotnet", "test", "--results-directory", str(artifacts)], child / ".."
    )
    totals = [
        VerifyTestabilityGateTool._parse_trx_totals(path)
        for directory in directories for path in directory.glob("*.trx")
    ]
    assert sum(row["tests"] for row in totals) == 2
    assert sum(row["failures"] for row in totals) == 1


def test_parse_junit_totals_for_testsuite(tmp_path: Path) -> None:
    suite_file = tmp_path / "suite.xml"
    suite_file.write_text(
        '<testsuite tests="5" failures="1" errors="1" skipped="1" />',
        encoding="utf-8",
    )

    totals = VerifyTestabilityGateTool._parse_junit_totals(suite_file)
    assert totals == {
        "tests": 5,
        "failures": 1,
        "errors": 1,
        "skipped": 1,
        "passed": 2,
    }


@pytest.mark.parametrize("counters", [
    'total="2" executed="2" passed="-1" failed="3"',
    'total="2" executed="2" passed="1" failed="0"',
    'total="2" executed="2" passed="2" inProgress="1"',
    'total="unknown" executed="2" passed="2"',
])
def test_invalid_trx_evidence_remains_unavailable_and_logged(tmp_path, caplog, counters):
    path = tmp_path / "invalid.trx"
    path.write_text(f"<TestRun><Counters {counters} /></TestRun>", encoding="utf-8")
    assert VerifyTestabilityGateTool._parse_trx_totals(path) is None
    assert "Cannot use TRX test metrics" in caplog.text


@pytest.mark.parametrize("prerequisite_status", ["pass", "fail", "timeout"])
def test_prerequisite_failure_stops_full_build_and_tests(
    monkeypatch,
    tmp_path,
    prerequisite_status,
):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        tool,
        "_discover_verification_commands",
        lambda **kwargs: {
            "project_type": "unknown",
            "pre_build_commands": [["prepare"]],
            "build_command": ["build"],
            "test_command": ["test"],
        },
    )
    calls = []

    def run(command, cwd, timeout_seconds):
        calls.append((command, timeout_seconds))
        status = prerequisite_status if command == ["prepare"] else "pass"
        return {
            "status": status,
            "exit_code": 0 if status == "pass" else 1,
            "duration_seconds": 2.0,
            "stdout_tail": "" if status == "pass" else "prepare failed",
            "stderr_tail": "",
            "timed_out": status == "timeout",
        }

    monkeypatch.setattr(tool, "_run_command_with_timeout", run)
    result = tool.execute(str(tmp_path), "HEAD", {}, timeout_seconds=20)
    build = result["build"]
    if prerequisite_status == "pass":
        assert [command for command, _ in calls] == [["prepare"], ["build"], ["test"]]
        assert build["completed_stages"] == 2
        assert build["stage"] == "full"
        assert build["duration_seconds"] == 4.0
        assert result["test"]["status"] == "pass"
    else:
        assert [command for command, _ in calls] == [["prepare"]]
        assert build["status"] == prerequisite_status
        assert build["completed_stages"] == 0
        assert build["stage"] == "prerequisite"
        assert build["command"] == ["prepare"]
        assert result["test"]["status"] == "not-run"
    assert all(0 < seconds <= 20 for _, seconds in calls)
    assert len(build["stages"]) == (2 if prerequisite_status == "pass" else 1)


def test_capture_preserves_errors_outside_console_tail_and_generated_source(tmp_path):
    source = tmp_path / "obj" / "Generated.g.cs"
    source.parent.mkdir()
    source.write_text(
        "public class Generated {\n void Run() { Missing(); }\n}\n", encoding="utf-8"
    )
    output = (
        f"{source}(2,15): error CS0103: The name 'Missing' does not exist [App.csproj]\n"
        + "\n".join(f"informational line {index}" for index in range(50))
    )
    assert "CS0103" not in VerifyTestabilityGateTool._tail_text(output)
    diagnostics = VerifyTestabilityGateTool._capture_build_diagnostics(
        {"stdout": output, "stdout_tail": VerifyTestabilityGateTool._tail_text(output)},
        tmp_path,
        "dotnet",
        ["App.cs"],
    )
    assert len(diagnostics) == 1
    assert diagnostics[0]["relative_file"] == "obj/Generated.g.cs"
    assert "Missing();" in diagnostics[0]["source_excerpt"]
    assert "Run" in {item["name"] for item in diagnostics[0]["generated_declarations"]}
    assert diagnostics[0]["generated_declarations_truncated"] is False


def test_focused_compilation_keeps_all_overlays_but_skips_tests(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    commands = []

    def discover(**kwargs):
        assert kwargs["changed_files"] == ["src/A.cs"]
        assert (kwargs["repo_path"] / "src" / "A.cs").read_text() == "class A {}"
        assert (kwargs["repo_path"] / "src" / "B.cs").read_text() == "class B {}"
        return {
            "project_type": "dotnet",
            "pre_build_commands": [["prepare"]],
            "build_command": ["build"],
            "test_command": ["test"],
        }

    def run(command, **kwargs):
        commands.append(command)
        return {
            "status": "pass",
            "exit_code": 0,
            "duration_seconds": 0.1,
            "stdout_tail": "",
            "stderr_tail": "",
            "timed_out": False,
        }

    monkeypatch.setattr(tool, "_discover_verification_commands", discover)
    monkeypatch.setattr(tool, "_run_command_with_timeout", run)
    result = tool.execute(
        str(tmp_path),
        "HEAD",
        {"src/A.cs": "class A {}", "src/B.cs": "class B {}"},
        focus_files=["src/A.cs"],
        compile_only=True,
    )
    assert commands == [["prepare"], ["build"]]
    assert result["verification_scope"] == "focused"
    assert result["test"]["status"] == "not-run"
    assert result["compile_only"] is True
    assert "full verification is still required" in result["testability_gate"]["reason"]


@pytest.mark.parametrize("focus", [[], ["outside.cs"]])
def test_focused_verification_rejects_empty_or_unknown_targets(tmp_path, focus):
    with pytest.raises(ValueError, match="nonempty files"):
        VerifyTestabilityGateTool(_dummy_registry()).execute(
            str(tmp_path),
            "HEAD",
            {"known.cs": "class Known {}"},
            focus_files=focus,
        )


def test_capture_never_reads_source_outside_verification_worktree(tmp_path):
    source = tmp_path / "outside.cs"
    source.write_text("not part of this verification", encoding="utf-8")
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    diagnostics = VerifyTestabilityGateTool._capture_build_diagnostics(
        {"stdout": f"{source}(1,1): error CS0103: missing [App.csproj]"},
        worktree,
        "dotnet",
        ["App.cs"],
    )
    assert len(diagnostics) == 1
    assert "source_excerpt" not in diagnostics[0]


def test_staged_verification_runs_real_python_compilation(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        if command[0] == "git":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run", run
    )
    monkeypatch.setattr(
        tool,
        "_discover_verification_commands",
        lambda **kwargs: {
            "project_type": "python",
            "pre_build_commands": [
                [sys.executable, "-m", "py_compile", "src/generated.py"]
            ],
            "build_command": [sys.executable, "-c", "print('full-build')"],
            "test_command": None,
        },
    )
    failed = tool.execute(
        str(tmp_path),
        "HEAD",
        {"src/generated.py": "def broken(:\n    pass\n"},
        20,
    )
    assert failed["build"]["status"] == "fail"
    assert failed["build"]["stage"] == "prerequisite"
    assert len(failed["build"]["stages"]) == 1
    assert failed["build"]["diagnostics"][0]["relative_file"] == "src/generated.py"
    assert "def broken(" in failed["build"]["diagnostics"][0]["source_excerpt"]
    passed = tool.execute(
        str(tmp_path),
        "HEAD",
        {"src/generated.py": "def fixed():\n    return 1\n"},
        20,
    )
    assert passed["build"]["status"] == "pass"
    assert passed["build"]["completed_stages"] == 2
    assert "full-build" in passed["build"]["stdout_tail"]


def test_build_stages_share_one_timeout_budget(monkeypatch, tmp_path):
    tool = VerifyTestabilityGateTool(_dummy_registry())
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        tool,
        "_discover_verification_commands",
        lambda **kwargs: {
            "project_type": "unknown",
            "pre_build_commands": [["prepare"]],
            "build_command": ["build"],
            "test_command": None,
        },
    )
    times = iter([10.0, 12.0, 17.0])
    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.time.monotonic",
        lambda: next(times),
    )
    budgets = []

    def run(command, cwd, timeout_seconds):
        budgets.append(timeout_seconds)
        return {"status": "pass", "duration_seconds": 1.0}

    monkeypatch.setattr(tool, "_run_command_with_timeout", run)
    tool.execute(str(tmp_path), "HEAD", {}, timeout_seconds=10)
    assert budgets == [8.0, 3.0]


def test_parse_junit_totals_for_testsuites(tmp_path: Path) -> None:
    suites_file = tmp_path / "suites.xml"
    suites_file.write_text(
        """
        <testsuites>
          <testsuite tests="3" failures="1" errors="0" skipped="1" />
          <testsuite tests="2" failures="0" errors="1" skipped="0" />
        </testsuites>
        """,
        encoding="utf-8",
    )
    totals = VerifyTestabilityGateTool._parse_junit_totals(suites_file)
    assert totals == {
        "tests": 5,
        "failures": 1,
        "errors": 1,
        "skipped": 1,
        "passed": 2,
    }


def test_parse_junit_totals_handles_missing_invalid_or_unknown_root(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.xml"
    assert VerifyTestabilityGateTool._parse_junit_totals(missing) is None

    invalid = tmp_path / "invalid.xml"
    invalid.write_text("<testsuite>", encoding="utf-8")
    assert VerifyTestabilityGateTool._parse_junit_totals(invalid) is None

    unknown = tmp_path / "unknown.xml"
    unknown.write_text("<root />", encoding="utf-8")
    assert VerifyTestabilityGateTool._parse_junit_totals(unknown) is None


def test_run_command_with_timeout_covers_pass_fail_and_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _Completed:
        def __init__(self, returncode: int, stdout: str, stderr: str) -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    calls = {"count": 0}

    def _fake_run(*_args, **_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return _Completed(0, "ok\n", "")
        if calls["count"] == 2:
            return _Completed(3, "", "failed\n")
        raise subprocess.TimeoutExpired(
            cmd=["x"], timeout=1, output="a\n", stderr="b\n"
        )

    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        _fake_run,
    )

    passed = VerifyTestabilityGateTool._run_command_with_timeout(["x"], tmp_path, 1)
    failed = VerifyTestabilityGateTool._run_command_with_timeout(["y"], tmp_path, 1)
    timed_out = VerifyTestabilityGateTool._run_command_with_timeout(["z"], tmp_path, 1)

    assert passed["status"] == "pass"
    assert passed["exit_code"] == 0
    assert failed["status"] == "fail"
    assert failed["exit_code"] == 3
    assert timed_out["status"] == "timeout"
    assert timed_out["timed_out"] is True
    assert timed_out["stdout_tail"] == "a"
    assert timed_out["stderr_tail"] == "b"


def test_discover_verification_commands_for_python_and_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    py_repo = tmp_path / "py_repo"
    (py_repo / "src").mkdir(parents=True)
    (py_repo / "tests").mkdir()
    (py_repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")

    monkeypatch.setattr(
        "src.service.code_sanitization.python_strategy.shutil.which", lambda _: None
    )

    junit = py_repo / ".experiment_artifacts" / "junit.xml"
    cov = py_repo / ".experiment_artifacts" / "coverage.xml"
    discovered = VerifyTestabilityGateTool._discover_verification_commands(
        py_repo, junit, cov
    )
    assert discovered["project_type"] == "python"
    assert discovered["build_command"] == [
        sys.executable,
        "-m",
        "compileall",
        "-q",
        "src",
    ]
    assert isinstance(discovered["test_command"], list)

    unknown_repo = tmp_path / "unknown_repo"
    unknown_repo.mkdir()
    unknown = VerifyTestabilityGateTool._discover_verification_commands(
        unknown_repo, junit, cov
    )
    assert unknown["project_type"] == "unknown"
    assert unknown["build_command"] is None
    assert unknown["test_command"] is None


def test_discover_verification_commands_for_dotnet_changed_project(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "dotnet_repo"
    changed_project = repo / "src" / "Core"
    test_project = repo / "src" / "Core.Tests"
    changed_project.mkdir(parents=True)
    test_project.mkdir(parents=True)
    (repo / "Product.slnx").write_text("<Solution />", encoding="utf-8")
    (changed_project / "Core.csproj").write_text("<Project />", encoding="utf-8")
    (changed_project / "Changed.cs").write_text("class Changed {}", encoding="utf-8")
    (test_project / "Core.Tests.csproj").write_text(
        "<Project />",
        encoding="utf-8",
    )

    artifacts = repo / ".experiment_artifacts"
    discovered = VerifyTestabilityGateTool._discover_verification_commands(
        repo,
        artifacts / "junit.xml",
        artifacts / "coverage.xml",
        changed_files=["src/Core/Changed.cs"],
    )

    assert discovered["project_type"] == "dotnet"
    assert discovered["build_command"][:2] == ["dotnet", "build"]
    assert "gate-targets.proj" in discovered["build_command"][2]
    assert discovered["test_command"][:2] == ["dotnet", "test"]
    assert discovered["test_command"][2] == str(
        (test_project / "Core.Tests.csproj").relative_to(repo)
    )


def test_execute_returns_reason_when_worktree_add_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool = VerifyTestabilityGateTool(_dummy_registry())

    class _Completed:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        lambda *_args, **_kwargs: _Completed(1, stderr="cannot add worktree"),
    )

    result = tool.execute(
        repo_path=str(tmp_path),
        base_ref="HEAD",
        generated_code_by_file={},
        timeout_seconds=10,
    )

    assert result["testability_gate"]["build_status"] == "not-run"
    assert result["testability_gate"]["test_status"] == "not-run"
    assert "Could not create temporary worktree" in result["testability_gate"]["reason"]


def test_execute_success_path_populates_gate_and_metrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool = VerifyTestabilityGateTool(_dummy_registry())
    real_run = subprocess.run

    class _Completed:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def _patched_run(command, *args, **kwargs):
        if command[:4] == ["git", "-C", str(tmp_path.resolve()), "worktree"]:
            return _Completed(0)
        return real_run(command, *args, **kwargs)

    def _discover(
        *,
        repo_path: Path,
        junit_xml_path: Path,
        coverage_xml_path: Path,
        changed_files: list[str] | None = None,
        verification_config: object = None,
    ):
        del repo_path
        del changed_files
        del verification_config
        build = [sys.executable, "-c", "print('build-ok')"]
        test_script = (
            "from pathlib import Path;"
            f'Path(r\'{junit_xml_path}\').write_text(\'<testsuite tests="4" failures="1" errors="0" skipped="1" />\', encoding=\'utf-8\');'
            f"Path(r'{coverage_xml_path}').write_text('<coverage/>', encoding='utf-8');"
            "print('test-ok')"
        )
        test = [sys.executable, "-c", test_script]
        return {"project_type": "python", "build_command": build, "test_command": test}

    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        _patched_run,
    )
    monkeypatch.setattr(
        VerifyTestabilityGateTool,
        "_discover_verification_commands",
        staticmethod(_discover),
    )

    result = tool.execute(
        repo_path=str(tmp_path),
        base_ref="HEAD",
        generated_code_by_file={"src/generated.py": "print('hello')\n"},
        timeout_seconds=20,
    )

    assert result["build"]["status"] == "pass"
    assert result["test"]["status"] == "pass"
    assert result["coverage"]["available"] is True
    assert result["junit"]["available"] is True
    assert result["test_pass_rate_source"] == "junit_xml"
    assert result["test_pass_rate"]["total"] == 4
    assert result["test_pass_rate"]["passed"] == 2
    assert result["testability_gate"]["reason"].startswith("Build and tests passed")


def test_execute_reason_when_tests_fail_and_when_no_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool = VerifyTestabilityGateTool(_dummy_registry())
    real_run = subprocess.run

    class _Completed:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def _patched_run(command, *args, **kwargs):
        if command[:4] == ["git", "-C", str(tmp_path.resolve()), "worktree"]:
            return _Completed(0)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(
        "src.mcp.tools.verify_testability_gate_tool.subprocess.run",
        _patched_run,
    )

    def _discover_with_failing_tests(
        *,
        repo_path: Path,
        junit_xml_path: Path,
        coverage_xml_path: Path,
        changed_files: list[str] | None = None,
        verification_config: object = None,
    ):
        del repo_path
        del changed_files
        del verification_config
        del junit_xml_path, coverage_xml_path
        build = [sys.executable, "-c", "print('build-ok')"]
        test = [sys.executable, "-c", "import sys; sys.exit(2)"]
        return {"project_type": "python", "build_command": build, "test_command": test}

    monkeypatch.setattr(
        VerifyTestabilityGateTool,
        "_discover_verification_commands",
        staticmethod(_discover_with_failing_tests),
    )
    failing = tool.execute(
        repo_path=str(tmp_path),
        base_ref="HEAD",
        generated_code_by_file={},
        timeout_seconds=20,
    )
    assert failing["testability_gate"]["test_status"] == "fail"
    assert "Tests failed or timed out" in failing["testability_gate"]["reason"]

    monkeypatch.setattr(
        VerifyTestabilityGateTool,
        "_discover_verification_commands",
        staticmethod(
            lambda *,
            repo_path,
            junit_xml_path,
            coverage_xml_path,
            changed_files=None,
            verification_config=None: {
                "project_type": "unknown",
                "build_command": None,
                "test_command": None,
            }
        ),
    )
    no_cmd = tool.execute(
        repo_path=str(tmp_path),
        base_ref="HEAD",
        generated_code_by_file={},
        timeout_seconds=20,
    )
    assert no_cmd["testability_gate"]["build_status"] == "not-run"
    assert no_cmd["testability_gate"]["test_status"] == "not-run"
    assert (
        no_cmd["testability_gate"]["reason"]
        == "No build/test command discovered for this repository."
    )


def test_parse_trx_totals_from_real_dotnet_results(tmp_path: Path) -> None:
    trx_path = tmp_path / "junit.trx"
    trx_path.write_text(
        '<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010">'
        '<ResultSummary outcome="Completed">'
        '<Counters total="1894" executed="1860" passed="1860" failed="0" error="0"'
        ' timeout="0" aborted="0" />'
        "</ResultSummary></TestRun>",
        encoding="utf-8",
    )

    totals = VerifyTestabilityGateTool._parse_trx_totals(trx_path)

    assert totals == {
        "tests": 1894,
        "failures": 0,
        "errors": 0,
        "skipped": 34,
        "passed": 1860,
    }


def test_parse_trx_totals_returns_none_for_missing_file(tmp_path: Path) -> None:
    assert VerifyTestabilityGateTool._parse_trx_totals(tmp_path / "absent.trx") is None


def test_preserve_artifact_copies_file_out_of_the_disposable_worktree(
    tmp_path: Path,
) -> None:
    worktree_artifact = tmp_path / "worktree" / "junit.trx"
    worktree_artifact.parent.mkdir(parents=True)
    worktree_artifact.write_text("<TestRun />", encoding="utf-8")

    log_lines: list[str] = []
    preserved = VerifyTestabilityGateTool._preserve_artifact(
        worktree_artifact, log_lines
    )

    shutil.rmtree(worktree_artifact.parent)

    assert Path(preserved) != worktree_artifact
    assert Path(preserved).exists()
    assert Path(preserved).read_text(encoding="utf-8") == "<TestRun />"
    assert log_lines == []
    shutil.rmtree(Path(preserved).parent)


def test_preserve_artifact_falls_back_to_the_original_path_on_failure(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "absent.trx"

    log_lines: list[str] = []
    preserved = VerifyTestabilityGateTool._preserve_artifact(missing, log_lines)

    assert preserved == str(missing)
    assert log_lines and "absent.trx" in log_lines[0]
