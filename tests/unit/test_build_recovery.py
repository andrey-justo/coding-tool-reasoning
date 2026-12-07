import json

import pytest

from src.service.build_recovery import recover_build


def _failure(output="error MSB4019: missing generated props"):
    return {"status": "fail", "exit_code": 1, "stdout": output}


def _scripts(root):
    script = root / "eng" / "build.ps1"
    script.parent.mkdir()
    script.write_text(
        "$Projects $Restore $BuildManaged $NoBuildNative $NoBuildNodeJS $NoBuildJava $NoBuildInstallers",
        encoding="utf-8",
    )
    wrapper = root / "eng" / "common" / "dotnet.cmd"
    wrapper.parent.mkdir()
    wrapper.write_text("@echo off", encoding="utf-8")


def test_known_repository_build_recovers_without_asking_model(tmp_path):
    _scripts(tmp_path)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert 0 < kwargs["timeout_seconds"] <= 20
        return {"status": "pass", "exit_code": 0}

    result, trace = recover_build(
        repo=tmp_path, command=["dotnet", "build", "Tests.csproj", "--nologo"],
        failed=_failure(), timeout_seconds=20, policy="bounded_llm", run=run,
        llm_factory=lambda: (_ for _ in ()).throw(AssertionError("Unnecessary model call")),
    )
    assert result["status"] == "pass"
    assert len(calls) == 1
    assert "-Projects" in calls[0] and "-NoBuildNative" in calls[0]
    assert trace[0]["target"] == "repository-managed-build"


def test_sdk_fallback_preserves_framework_and_does_not_weaken_warning_flags(tmp_path):
    _scripts(tmp_path)
    command = ["dotnet", "build", "Tests.csproj", "--framework", "net10.0", "-warnaserror"]
    result, trace = recover_build(
        repo=tmp_path, command=command, failed=_failure(), timeout_seconds=20,
        policy="known", run=lambda *args, **kwargs: {"status": "pass"},
    )
    assert result["status"] == "pass"
    assert trace[0]["command"][3:] == command[1:]
    assert trace[0]["target"] == "repository-pinned-sdk"


def test_llm_can_read_allowed_build_evidence_but_cannot_invent_commands(tmp_path):
    (tmp_path / "README.md").write_text("Build prerequisites are missing.", encoding="utf-8")
    prompts = []

    class Client:
        def chat(self, prompt, **kwargs):
            assert 0 < kwargs["request_timeout"] <= 20
            prompts.append(prompt)
            return json.dumps(
                {"action": "read_file", "target": "README.md", "rationale": "Inspect prerequisites."}
                if len(prompts) == 1 else
                {"action": "run_candidate", "target": "powershell Remove-Item", "rationale": "Not allowed."}
            )

    failed = _failure()
    result, trace = recover_build(
        repo=tmp_path, command=["dotnet", "build", "Tests.csproj"],
        failed=failed, timeout_seconds=20, policy="bounded_llm",
        run=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Unapproved execution")),
        llm_factory=Client,
    )
    assert result == failed
    assert len(prompts) == 2
    assert "Build prerequisites are missing." in prompts[1]
    assert "Command denied" in trace[-1]["error"]


def test_source_compilation_errors_do_not_trigger_environment_recovery(tmp_path):
    failed = _failure("error CS1002: ; expected")
    result, trace = recover_build(
        repo=tmp_path, command=["dotnet", "build", "Tests.csproj"], failed=failed,
        timeout_seconds=20, policy="bounded_llm",
        run=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Unexpected fallback")),
    )
    assert result == failed
    assert trace == []


def test_tls_failure_never_invokes_llm_even_with_an_sdk_diagnostic(tmp_path):
    failed = _failure("NU1301 SSL HandshakeFailure\nerror MSB4019")
    result, trace = recover_build(
        repo=tmp_path, command=["dotnet", "build"], failed=failed,
        timeout_seconds=20, policy="bounded_llm",
        run=lambda *args, **kwargs: pytest.fail("Do not repair TLS with source changes."),
        llm_factory=lambda: pytest.fail("Do not ask a model to bypass TLS."),
    )
    assert result is failed
    assert trace == []


def test_model_can_select_remaining_known_command_after_inspection(tmp_path):
    _scripts(tmp_path)
    (tmp_path / "README.md").write_text("Use the pinned SDK wrapper.", encoding="utf-8")
    commands = []
    budgets = []
    decisions = iter([
        {"action": "read_file", "target": "README.md", "rationale": "Inspect prerequisites."},
        {"action": "run_candidate", "target": "repository-pinned-sdk", "rationale": "Use repository SDK."},
    ])

    class Client:
        def chat(self, prompt, **kwargs):
            assert 0 < kwargs["request_timeout"] <= 20
            return json.dumps(next(decisions))

    def run(command, **kwargs):
        commands.append(command)
        budgets.append(kwargs["timeout_seconds"])
        return {"status": "fail" if len(commands) == 1 else "pass", "duration_seconds": 0.1}

    result, trace = recover_build(
        repo=tmp_path, command=["dotnet", "build", "Tests.csproj"],
        failed=_failure(), timeout_seconds=20, policy="bounded_llm",
        run=run, llm_factory=Client,
    )
    assert result["status"] == "pass"
    assert len(commands) == 2
    assert commands[-1][0] == "cmd.exe"
    assert budgets[1] <= budgets[0]
    assert trace[-1]["result"]["status"] == "pass"


def test_recovery_model_initialization_error_preserves_failed_build(tmp_path, caplog):
    failed = _failure()

    def unavailable():
        raise RuntimeError("Model configuration unavailable")

    result, trace = recover_build(
        repo=tmp_path, command=["dotnet", "build", "Tests.csproj"],
        failed=failed, timeout_seconds=20, policy="bounded_llm",
        run=lambda *args, **kwargs: pytest.fail("No known command was available"),
        llm_factory=unavailable,
    )
    assert result is failed
    assert trace[-1]["action"] == "investigation_error"
    assert "Model configuration unavailable" in caplog.text
