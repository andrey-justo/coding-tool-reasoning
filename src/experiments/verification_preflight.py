from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.experiments.repair_agent_loop import _full_verification_passed
from src.mcp.tools.verify_testability_gate_tool import VerifyTestabilityGateTool
from src.models.swe_config import SweMcpConfig, VerificationConfig
from src.service.evidence_io import write_json_atomic

logger = logging.getLogger(__name__)


def _fingerprint(repo: Path, base: str, config: VerificationConfig) -> str:
    info = subprocess.run(
        ["dotnet", "--info"], cwd=repo, capture_output=True, text=True,
        check=True, timeout=30,
    ).stdout.replace(str(repo), "{repo}")
    external_inputs = {}
    for override in config.language_overrides.values():
        for token in override.extra_build_args or []:
            if token.lower().startswith("-p:restoreconfigfile="):
                path = Path(token.split("=", 1)[1])
                external_inputs[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = {
        "baseline": base, "configuration": config.model_dump(), "dotnet": info,
        "external_inputs": external_inputs,
        "environment": {key: os.environ.get(key) for key in (
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NUGET_PACKAGES",
            "DOTNET_ROOT", "SSL_CERT_FILE", "SSL_CERT_DIR",
        )},
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def run_baseline_preflight(
    repo: Path, base: str, config: VerificationConfig, *, timeout_seconds: int = 2400
) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("Preflight requires a pinned baseline commit.")
    profile = config.model_copy(update={"build_recovery_policy": "disabled"})
    cache_path = None
    identity = None
    if profile.preflight_cache_dir and profile.preflight_failure_ttl_seconds:
        try:
            identity = _fingerprint(repo.resolve(), base, profile)
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("Cannot fingerprint dependency cache; running real preflight: %s", error)
        if identity is not None:
            cache_path = Path(profile.preflight_cache_dir) / f"{identity}.json"
            try:
                if cache_path.is_file():
                    saved = json.loads(cache_path.read_bytes())
                    age = time.time() - saved["created_at"]
                    if (
                        saved["fingerprint"] == identity
                        and 0 <= age < profile.preflight_failure_ttl_seconds
                        and saved["result"]["status"] == "blocked"
                        and saved["result"]["failure_category"] in {"dependency_tls", "dependency_restore"}
                    ):
                        logger.error("Blocked by shared dependency preflight %s", identity)
                        return {**saved["result"], "shared_preflight": True}
            except (OSError, ValueError, TypeError, KeyError) as error:
                logger.warning("Invalid dependency cache; running real preflight: %s", error)
    gate = VerifyTestabilityGateTool(
        SimpleNamespace(_llm_client_cls=None), verification_config=profile
    ).execute(str(repo), base, {}, timeout_seconds=timeout_seconds)
    totals = (gate.get("junit") or {}).get("totals") or {}
    passed = _full_verification_passed(
        gate, True, 1, int(totals.get("skipped") or 0)
    )
    result = {
        "status": "pass" if passed else "blocked",
        "base_commit": base, "gate": gate,
        "failure_category": (gate.get("failure_category") or "verification_unavailable")
        if not passed else None,
        "shared_preflight": False, "fingerprint": identity,
    }
    if not passed:
        logger.error("Baseline preflight blocked: %s", result["failure_category"])
        if cache_path and result["failure_category"] in {"dependency_tls", "dependency_restore"}:
            try:
                write_json_atomic(cache_path, {
                    "created_at": time.time(), "fingerprint": identity, "result": result,
                })
            except OSError as error:
                logger.warning("Cannot persist disposable dependency cache: %s", error)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Model-free baseline build/test preflight.")
    parser.add_argument("--repo-path", type=Path, required=True)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--runtime-config", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=2400)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("--output must not already exist.")
    config = SweMcpConfig.load(str(Path.cwd()), config_path=str(args.runtime_config))
    result = run_baseline_preflight(
        args.repo_path, args.base_ref, config.verification, timeout_seconds=args.timeout_seconds
    )
    write_json_atomic(args.output, result)
    return 0 if result["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
