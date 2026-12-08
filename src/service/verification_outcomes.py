from __future__ import annotations

import re
from typing import Any


def verification_failure_category(result: dict[str, Any]) -> str | None:
    if result.get("status") in {"pass", "not-run"}:
        return None
    if result.get("timed_out"):
        return "timeout"
    output = "\n".join(str(result.get(key) or "") for key in
                       ("stdout", "stderr", "stdout_tail", "stderr_tail"))
    if re.search(r"\bNU1301\b", output, re.I):
        return "dependency_tls" if re.search(
            r"SSL|TLS|HandshakeFailure|certificate", output, re.I
        ) else "dependency_restore"
    if re.search(r"\bNU(?:1101|1102|1103|130[0-9])\b", output):
        return "dependency_restore"
    if re.search(r"MSB4019|MSB4236|NETSDK1045|compatible .NET SDK was not found", output):
        return "toolchain"
    if re.search(r"\berror\s+(?:CS|BC|FS)\d+\b", output):
        return "compilation"
    return "command_failure"


def coverage_only_failure(
    return_code: int,
    test_counters: list[dict[str, str]],
    output: str,
) -> bool:
    """Require complete passing test evidence and exclusively coverage errors."""
    if return_code != 1 or not test_counters:
        return False
    for counters in test_counters:
        total = int(counters.get("total", "0"))
        if (
            total <= 0
            or int(counters.get("executed", "0")) != total
            or int(counters.get("passed", "0")) != total
            or any(
                int(counters.get(key, "0"))
                for key in (
                    "failed", "error", "timeout", "aborted", "notExecuted",
                    "notRunnable", "inconclusive", "passedButRunAborted",
                )
            )
        ):
            return False
    error_pattern = re.compile(
        r"^(?P<origin>.*?)\berror\s*(?:[A-Z]+\d+)?\s*:\s*(?P<message>.*)$", re.I
    )
    errors = [
        match for line in output.splitlines()
        if (match := error_pattern.search(line))
    ]
    threshold_pattern = re.compile(
        r"^(?:The minimum (?:line|branch|method) coverage is below\b"
        r"|Coverage failure: total of \d+(?:\.\d+)? is less than fail-under=)",
        re.I,
    )
    coverage_origins = {
        error["origin"] for error in errors
        if threshold_pattern.search(error["message"])
    }
    if not coverage_origins:
        return False
    for error in errors:
        if threshold_pattern.search(error["message"]):
            continue
        if (
            error["origin"] not in coverage_origins
            or not re.search(
                r"coverlet\.msbuild\.targets\(\d+,\s*\d+\):\s*$",
                error["origin"], re.I,
            )
        ):
            return False
        message = re.sub(r"(?:^|\s+)\[[^\r\n]*\]\s*$", "", error["message"]).strip()
        if message and not re.fullmatch(
            r"at Coverlet\.MSbuild\.Tasks\.CoverageResultTask\.Execute\(\) in .+:line \d+",
            message,
        ):
            return False
    return True
