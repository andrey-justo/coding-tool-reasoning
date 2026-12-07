from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict

from src.errors.TextLLMException import TextLLMException
from src.service.source_text import decode_source
from src.service.utility_llm_service import UtilityLlmService

logger = logging.getLogger(__name__)
_DOCUMENTS = (
    "README.md", "docs/BuildFromSource.md",
    "docs/workflow/requirements/windows-requirements.md",
    "docs/workflow/testing/coreclr/windows-test-instructions.md",
    "eng/build.ps1", "eng/common/build.ps1", "global.json", "Directory.Build.props",
)


class BuildRecoveryDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["read_file", "run_candidate", "stop"]
    target: str
    rationale: str


def _known_candidates(repo: Path, command: list[str], output: str) -> dict[str, list[str]]:
    if len(command) < 3 or command[:2] != ["dotnet", "build"]:
        return {}
    candidates: dict[str, list[str]] = {}
    target = next((token for token in command[2:] if token.endswith((".csproj", ".proj", ".sln", ".slnx"))), None)
    if target is None:
        return candidates
    project = (repo / target).resolve()
    if not project.is_relative_to(repo.resolve()):
        return candidates
    script = repo / "eng" / "build.ps1"
    if (
        "MSB4019" in output and script.is_file()
        and script.resolve().is_relative_to(repo.resolve()) and not script.is_symlink()
        and all(token in {target, "--nologo"} for token in command[2:])
    ):
        text = decode_source(script.read_bytes(), label=str(script)).text
        flags = ("Projects", "Restore", "BuildManaged", "NoBuildNative", "NoBuildNodeJS", "NoBuildJava", "NoBuildInstallers")
        if all(re.search(rf"\${flag}\b", text, re.I) for flag in flags):
            candidates["repository-managed-build"] = [
                "powershell", "-NoProfile", "-File", str(script),
                "-Projects", str(project), "-Restore", "-BuildManaged",
                "-NoBuildNative", "-NoBuildNodeJS", "-NoBuildJava", "-NoBuildInstallers",
            ]
    wrapper = repo / "eng" / "common" / "dotnet.cmd"
    if wrapper.is_file() and wrapper.resolve().is_relative_to(repo.resolve()) and not wrapper.is_symlink():
        candidates["repository-pinned-sdk"] = ["cmd.exe", "/c", str(wrapper), *command[1:]]
    return candidates


def recover_build(
    *,
    repo: Path,
    command: list[str],
    failed: dict[str, Any],
    timeout_seconds: float,
    policy: str,
    run: Callable[..., dict[str, Any]],
    llm_factory: Callable[[], Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    output = "\n".join(str(failed.get(key) or "") for key in ("stdout", "stderr", "stdout_tail", "stderr_tail"))
    if (
        policy == "disabled" or failed.get("status") != "fail"
        or re.search(r"\bNU1301\b", output, re.I)
        or not re.search(r"MSB4019|MSB4236|NETSDK1045|NU1510|compatible \.NET SDK was not found", output, re.I)
    ):
        return failed, []
    started = time.monotonic()
    try:
        candidates = _known_candidates(repo, command, output)
    except (OSError, ValueError) as error:
        logger.error("Build recovery candidate discovery failed: %s", error)
        return failed, [{"action": "candidate_discovery_error", "error": str(error)}]
    attempted: set[str] = set()
    observations: list[dict[str, Any]] = []
    result = failed

    def attempt(identifier: str) -> None:
        nonlocal result
        remaining = timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            logger.warning("Build recovery command budget exhausted.")
            return
        attempted.add(identifier)
        tokens = candidates[identifier]
        logger.warning("Trying build recovery %s: %s", identifier, tokens)
        result = run(tokens, cwd=repo, timeout_seconds=remaining)
        result["recovery_command"] = tokens
        observed = {
            key: result.get(key)
            for key in ("status", "exit_code", "duration_seconds", "timed_out")
        }
        for key in ("stdout_tail", "stderr_tail"):
            observed[key] = str(result.get(key) or "")[-3000:]
        observations.append({"action": "run_candidate", "target": identifier, "command": tokens, "result": observed})

    if candidates:
        attempt(next(iter(candidates)))
    if result.get("status") == "pass":
        return result, observations
    if policy == "known":
        for identifier in candidates:
            if identifier in attempted:
                continue
            attempt(identifier)
            if result.get("status") == "pass":
                break
        return result, observations
    if policy != "bounded_llm":
        raise ValueError(f"Unknown build recovery policy: {policy}")

    service = None
    documents: dict[str, str] = {}
    allowed = [
        name for name in _DOCUMENTS
        if (repo / name).is_file()
        and (repo / name).resolve().is_relative_to(repo.resolve())
        and not (repo / name).is_symlink()
    ]
    for _ in range(2):
        if time.monotonic() - started >= timeout_seconds:
            break
        try:
            if service is None:
                service = UtilityLlmService(llm_factory() if llm_factory else None)
            decision = service.complete("build_recovery", BuildRecoveryDecision, {
                "failed_command": command,
                "failure_output": output[-12000:],
                "candidate_commands": {key: value for key, value in candidates.items() if key not in attempted},
                "readable_documents": allowed,
                "documents": documents,
                "observations": observations,
            }, deadline=started + timeout_seconds)
        except (OSError, ValueError, RuntimeError, TextLLMException) as error:
            logger.error("Build recovery investigation failed: %s", error)
            observations.append({"action": "investigation_error", "error": str(error)})
            break
        observation = decision.model_dump()
        observations.append(observation)
        if decision.action == "stop":
            break
        if decision.action == "read_file":
            if decision.target not in allowed or decision.target in documents:
                observation["error"] = "Read denied: choose an unread allowlisted build document."
                logger.warning(observation["error"])
                continue
            path = repo / decision.target
            try:
                with path.open("rb") as stream:
                    data = stream.read(12001)
                if len(data) > 12000:
                    observation["error"] = "Build document exceeds the 12000-byte read budget."
                    logger.warning(observation["error"])
                    continue
                documents[decision.target] = decode_source(data, label=str(path)).text
            except (OSError, ValueError) as error:
                observation["error"] = str(error)
                logger.warning("Build evidence could not be decoded: %s", error)
        elif decision.target in candidates and decision.target not in attempted:
            attempt(decision.target)
            if result.get("status") == "pass":
                break
        else:
            observation["error"] = "Command denied: choose an untried candidate ID."
            logger.warning(observation["error"])
    return result, observations
