from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path
from typing import Any

from src.mcp.tools.verify_testability_gate_tool import VerifyTestabilityGateTool
from src.models.swe_config import SweMcpConfig, VerificationConfig
from src.service.evidence_io import write_json_atomic

logger = logging.getLogger(__name__)


def discover_plan(
    repo_path: Path, base_commit: str, config: VerificationConfig,
) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{40}", base_commit):
        raise ValueError("Discovery requires a pinned 40-character baseline commit.")
    result = VerifyTestabilityGateTool(
        object(), verification_config=config,
    ).execute(str(repo_path), base_commit, {}, discovery_only=True)
    discovery = result["discovery"]
    if discovery is None:
        raise RuntimeError(result["testability_gate"]["reason"])
    snapshot = discovery.get("snapshot_root", "")

    def portable(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: portable(item) for key, item in value.items()}
        if isinstance(value, list):
            return [portable(item) for item in value]
        if isinstance(value, str) and snapshot:
            return value.replace(snapshot, "{repo_path}").replace(
                Path(snapshot).as_posix(), "{repo_path}"
            )
        return value

    return {
        "status": "resolved" if discovery.get("build_command") and discovery.get("test_command") else "unresolved",
        "base_commit": base_commit,
        "repository": str(repo_path.resolve()),
        "discovery": portable(discovery),
        "verification": "not_run",
        "environment_validation": "not_run; project metadata is not an evaluated MSBuild/SDK compatibility proof",
        "execution_policy": "Rediscover in the pinned verification worktree; exported commands use placeholders, and generated_files must be materialized.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect a pinned baseline's build/test plan without executing build/test commands.")
    parser.add_argument("--repo-path", type=Path, required=True)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--runtime-config", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("--output must not already exist.")
    config = (
        SweMcpConfig.load(str(args.repo_path), config_path=str(args.runtime_config)).verification
        if args.runtime_config else VerificationConfig()
    )
    try:
        result = discover_plan(args.repo_path, args.base_ref, config)
    except (ValueError, RuntimeError) as error:
        logger.error("Verification discovery failed: %s", error)
        result = {
            "status": "unresolved", "base_commit": args.base_ref,
            "repository": str(args.repo_path.resolve()), "verification": "not_run",
            "error": f"{type(error).__name__}: {error}",
        }
    write_json_atomic(args.output, result)
    return 0 if result["status"] == "resolved" else 2


if __name__ == "__main__":
    raise SystemExit(main())
