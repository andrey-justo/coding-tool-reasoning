from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import tokenize
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.evaluation.metrics.source_metrics import (
    BuseWeimerModel,
    measure_complexity,
    measure_readability,
)

logger = logging.getLogger(__name__)
SourceRole = Literal["production", "test", "auxiliary", "unclassified"]
ROLES: tuple[SourceRole, ...] = ("production", "test", "auxiliary", "unclassified")
SOURCE_ERRORS = (
    ValueError, SyntaxError, tokenize.TokenError, OSError, subprocess.SubprocessError,
)


class SourceScopePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal["source-scopes-v1"] = "source-scopes-v1"
    policy_id: str = Field(min_length=1)
    rules: dict[str, SourceRole] = Field(min_length=1)

    @field_validator("rules")
    @classmethod
    def canonical_paths(cls, rules: dict[str, SourceRole]) -> dict[str, SourceRole]:
        for value in rules:
            path = PurePosixPath(value.removesuffix("/"))
            if (
                not value or "\\" in value or ":" in value or path.is_absolute()
                or ".." in path.parts or path.as_posix() != value.removesuffix("/")
                or path.as_posix() == "."
            ):
                raise ValueError(f"Scope rule must be a canonical repository-relative file or directory: {value}")
        return rules

    def classify(self, filename: str) -> SourceRole:
        self.canonical_paths({filename: "unclassified"})
        matches = [
            path for path in self.rules
            if filename == path or path.endswith("/") and filename.startswith(path)
        ]
        return self.rules[max(matches, key=len)] if matches else "unclassified"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(
            json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


def load_scope_policy(path: Path | None) -> SourceScopePolicy | None:
    return SourceScopePolicy.model_validate_json(path.read_bytes()) if path else None


def source_roles(sources: dict[str, str], policy: SourceScopePolicy) -> dict[str, SourceRole]:
    return {path: policy.classify(path) for path in sorted(sources)}


def production_sources(
    sources: dict[str, str], policy: SourceScopePolicy
) -> dict[str, str]:
    roles = source_roles(sources, policy)
    unknown = [path for path, role in roles.items() if role == "unclassified"]
    if unknown:
        raise ValueError(f"Source-scope policy leaves unclassified files: {', '.join(unknown)}")
    production = {path: source for path, source in sources.items() if roles[path] == "production"}
    if not production:
        raise ValueError("No production sources in the measured scope; this is not a zero M-1 burden.")
    return production


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable", "reason": reason,
        "complexity": {
            "status": "unavailable", "reason": reason,
            "cyclomatic_complexity": None, "cognitive_complexity": None,
        },
        "readability": {
            "status": "unavailable", "reason": reason,
            "buse_weimer": None, "without_comments_debug": None,
        },
    }


def measure_source_scopes(
    sources: dict[str, str],
    policy: SourceScopePolicy,
    *,
    complexity: dict[str, Any],
    readability: dict[str, Any],
    model: BuseWeimerModel | None,
) -> dict[str, Any]:
    roles = source_roles(sources, policy)
    unknown = [path for path, role in roles.items() if role == "unclassified"]
    if unknown:
        logger.warning("Source-scope policy %s leaves unclassified files: %s", policy.policy_id, unknown)
    scopes: dict[str, Any] = {
        "all_sources": {"complexity": complexity, "readability": readability},
    }
    for role in ROLES:
        selected = {path: text for path, text in sources.items() if roles[path] == role}
        if not selected:
            scopes[role] = _unavailable(f"No {role} sources in the selected measurement extent.")
            continue
        if unknown and role != "unclassified":
            scopes[role] = _unavailable("Incomplete source classification; register rules for all unclassified files.")
            continue
        try:
            if "files" in complexity:
                files = [file for file in complexity["files"] if file["path"] in selected]
                measured_complexity = {
                    **complexity, "files": files,
                    **{
                        name: sum(function[name] for file in files for function in file["functions"])
                        for name in ("cyclomatic_complexity", "cognitive_complexity")
                    },
                }
            else:
                measured_complexity = measure_complexity(
                    selected, csharp_parser=model.csharp_parser if model else None
                )
        except SOURCE_ERRORS as error:
            reason = f"{role} complexity unavailable: {type(error).__name__}: {error}"
            logger.error(reason)
            measured_complexity = _unavailable(reason)["complexity"]
        try:
            if "units" in readability:
                units = [unit for unit in readability["units"] if unit["path"] in selected]
                measured_readability = {
                    **readability, "units": units,
                    "status": "measured" if units else "no_callable_units",
                    "source_parsers": {
                        path: parser for path, parser in readability.get("source_parsers", {}).items()
                        if path in selected
                    },
                    **{
                        metric: sum(unit[key] for unit in units) / len(units) if units else None
                        for metric, key in (
                            ("buse_weimer", "with_comments"),
                            ("without_comments_debug", "without_comments_debug"),
                        )
                    },
                }
                measured_readability["instrument"] = {
                    **readability["instrument"],
                    "application": "Java-domain" if all(
                        Path(path).suffix == ".java" for path in selected
                    ) else "exploratory cross-language transfer",
                }
            else:
                measured_readability = measure_readability(selected, model)
        except SOURCE_ERRORS as error:
            reason = f"{role} readability unavailable: {type(error).__name__}: {error}"
            logger.error(reason)
            measured_readability = _unavailable(reason)["readability"]
        measured_readability.pop("llm_evaluation", None)
        scopes[role] = {
            "complexity": measured_complexity, "readability": measured_readability,
        }
    return {
        "version": "source-scopes-v1", "policy": policy.model_dump(),
        "policy_sha256": policy.sha256, "source_roles": roles,
        "classification_complete": not unknown, "unclassified": unknown,
        "measurement_extent": "selected_files",
        "primary_scope": "production", "scopes": scopes,
        "source_inventory": {
            path: {
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "text_lines": len(text.splitlines()),
            }
            for path, text in sorted(sources.items())
        },
    }


def measure_source_files(
    sources: dict[str, str], model: BuseWeimerModel | None,
    policy: SourceScopePolicy | None = None,
) -> dict[str, Any]:
    result = {}
    for group in ("complexity", "readability"):
        try:
            result[group] = (
                measure_complexity(sources, csharp_parser=model.csharp_parser if model else None)
                if group == "complexity" else measure_readability(sources, model)
            )
        except SOURCE_ERRORS as error:
            reason = f"Source {group} unavailable: {type(error).__name__}: {error}"
            logger.error(reason)
            result[group] = _unavailable(reason)[group]
    if policy:
        result["source_scopes"] = measure_source_scopes(
            sources, policy, complexity=result["complexity"],
            readability=result["readability"], model=model,
        )
    return result


def scope_deltas(
    original: dict[str, Any], modified: dict[str, Any]
) -> dict[str, dict[str, float | None]]:
    if original["policy_sha256"] != modified["policy_sha256"]:
        raise ValueError("Before/after source-scope policies differ.")
    for data in (original, modified):
        policy = SourceScopePolicy.model_validate(data["policy"])
        if policy.sha256 != data["policy_sha256"]:
            raise ValueError("Source-scope policy fingerprint mismatch.")
        expected = {
            path: policy.classify(path) for path in data["source_inventory"]
        }
        if expected != data["source_roles"] or data["classification_complete"] != (
            "unclassified" not in expected.values()
        ):
            raise ValueError("Source-role inventory differs from its declared policy.")
    result = {}
    for scope in ("all_sources", *ROLES):
        values = {}
        for group, metric in (
            ("complexity", "cyclomatic_complexity"),
            ("complexity", "cognitive_complexity"),
            ("readability", "buse_weimer"),
        ):
            a = original["scopes"][scope][group].get(metric)
            b = modified["scopes"][scope][group].get(metric)
            values[metric] = None if a is None or b is None else b - a
        result[scope] = values
    return result


def scope_changes(
    original: dict[str, Any], modified: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    scope_deltas(original, modified)
    result = {}
    for scope in ("all_sources", *ROLES):
        if scope not in {"all_sources", "unclassified"} and not all(
            data["classification_complete"] for data in (original, modified)
        ):
            result[scope] = {"growth_group": "unknown", "unchanged": None}
            continue
        stages = []
        for data in (original, modified):
            stages.append({
                path: item for path, item in data["source_inventory"].items()
                if scope == "all_sources" or data["source_roles"][path] == scope
            })
        before, after = stages
        net = sum(item["text_lines"] for item in after.values()) - sum(
            item["text_lines"] for item in before.values()
        )
        result[scope] = {
            "growth_group": (
                "growth" if net > 0 else "shrinkage" if net < 0 else "net_zero"
            ) if before or after else "unknown",
            "unchanged": before == after if before or after else None,
        }
    return result
