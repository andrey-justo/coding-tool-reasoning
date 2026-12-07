"""Build an offline dashboard and descriptive findings from saved evidence."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from src.models.structural_metrics import MeasurementSnapshot, StructuralComparison
from src.evaluation.metrics.source_scopes import scope_changes, scope_deltas

METRICS = (
    "cognitive_complexity",
    "cyclomatic_complexity",
    "readability_proxy",
    "buse_weimer",
)
DIMENSIONS = (
    "language",
    "task_family",
    "growth_group",
    "verification",
    "candidate_change_scope",
    "snapshot_status",
    "protocol",
    "issue",
)
UNKNOWN = "unknown"


class Case(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    case_id: str
    execution_id: str | None = None
    report_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    issue: str
    repository: str
    language: str = UNKNOWN
    task_family: str = UNKNOWN
    growth_group: str = UNKNOWN
    verification: str = "unknown/unknown"
    candidate_change_scope: str = UNKNOWN
    snapshot_status: str = "not_captured"
    protocol: str = UNKNOWN
    deltas: dict[str, float | None] = Field(default_factory=dict)
    m1_before: float | None = None
    m1_after: float | None = None
    unchanged_production_pair: bool | None = None
    corpus_slot: str | None = None
    latest_attempt_status: str | None = None
    latest_attempt_id: str | None = None
    report_origin: Literal["latest_attempt", "previous_completed", "historical_fallback"] | None = None
    report_is_latest_attempt: bool = True
    report_path: str | None = None
    metric_replay: str | None = None
    reported_scope: str = "unspecified"
    measurement_extent: str = "unspecified"
    source_scope_policy_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    scope_deltas: dict[str, dict[str, float | None]] = Field(default_factory=dict)
    scope_changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    m1_scope: str = "reported"

    @field_validator("issue")
    @classmethod
    def http_issue(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"https", "http"} or not parsed.netloc:
            raise ValueError("Issue links must be absolute HTTP(S) URLs.")
        return value.rstrip("/")

    @property
    def source_pair(self) -> bool:
        return self.snapshot_status in {
            "verified", "captured_hash_validated", "archived_final_overlay_hash_validated",
        }

    @property
    def strict_pass(self) -> bool:
        return (
            self.report_origin in (None, "latest_attempt")
            and self.report_is_latest_attempt
            and self.verification == "pass/pass"
        )


class NativeStage(BaseModel):
    status: str
    rule_counts: dict[str, StrictInt] | None = None
    sloc: StrictInt | None = Field(default=None, ge=0)

    @field_validator("rule_counts")
    @classmethod
    def nonnegative_counts(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        if value is not None and any(count < 0 for count in value.values()):
            raise ValueError("Native finding counts cannot be negative.")
        return value

    @property
    def collected(self) -> bool:
        return self.status in {"collected_not_construct_qualified", "collected"}


class NativePair(BaseModel):
    issue: str
    execution_id: str
    stages: dict[str, NativeStage]
    source_role: Literal["production", "test", "auxiliary", "unclassified", "all_sources", "unspecified"] = "unspecified"
    measurement_extent: Literal["selected_files", "whole_project", "unspecified"] = "unspecified"
    measurement_kind: Literal["native_rule_counts", "operational_burden_counts"] = "native_rule_counts"

    @property
    def complete(self) -> bool:
        if set(self.stages) != {"before", "after"}:
            return False
        before, after = self.stages["before"], self.stages["after"]
        return (
            before.collected
            and after.collected
            and before.rule_counts is not None
            and after.rule_counts is not None
            and before.rule_counts.keys() == after.rule_counts.keys()
        )


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def direction(value: float | None) -> str:
    if value is None:
        return "missing"
    if math.isclose(value, 0, rel_tol=0, abs_tol=1e-12):
        return "unchanged"
    return "increased" if value > 0 else "decreased"


def number(value: Any) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"Expected a finite metric number or null, got {value!r}.")
    return float(value)


def _language(paths: list[str]) -> str:
    extensions = {Path(path).suffix.lower() for path in paths}
    names = {
        ".cs": "csharp",
        ".java": "java",
        ".py": "python",
        ".js": "javascript",
        ".ts": "typescript",
    }
    values = {names.get(extension, UNKNOWN) for extension in extensions}
    return next(iter(values)) if len(values) == 1 else "mixed" if values else UNKNOWN


def _raw_case(data: dict[str, Any], fingerprint: str) -> Case:
    issue, subject, metrics = data["issue"], data["subject"], data["metrics"]
    paths = subject.get("target_files") or [subject["target_file"]]
    deltas = {}
    for metric, group, key in (
        ("cognitive_complexity", "complexity", "cognitive_complexity"),
        ("cyclomatic_complexity", "complexity", "cyclomatic_complexity"),
        ("readability_proxy", "readability", "buse_weimer_proxy"),
        ("buse_weimer", "readability", "buse_weimer"),
    ):
        before, after = [
            number(metrics[stage].get(group, {}).get(key))
            for stage in ("original", "modified")
        ]
        deltas[metric] = None if before is None or after is None else after - before
    gate = data.get("testability_gate") or {}
    row = Case(
        case_id=fingerprint,
        report_sha256=fingerprint,
        execution_id=data.get("run", {}).get("execution_id"),
        issue=issue["url"],
        repository=f'{issue["owner"]}/{issue["repo"]}',
        language=_language(paths),
        protocol=metrics["original"].get("complexity", {}).get("protocol", UNKNOWN),
        deltas=deltas,
        measurement_extent="selected_files",
        verification=f'{gate.get("build_status", UNKNOWN)}/{gate.get("test_status", UNKNOWN)}',
    )
    scoped = [metrics[stage].get("source_scopes") for stage in ("original", "modified")]
    if any(scoped):
        if not all(scoped):
            raise ValueError("Source-scope metadata must cover both before and after.")
        row.scope_deltas = scope_deltas(*scoped)
        row.scope_changes = scope_changes(*scoped)
        row.reported_scope = "all_sources"
        row.source_scope_policy_sha256 = scoped[0]["policy_sha256"]
        row.measurement_extent = scoped[0]["measurement_extent"]
        if row.measurement_extent != scoped[1]["measurement_extent"]:
            raise ValueError("Before/after measurement extents differ.")
    if data.get("measurement_snapshot") is not None:
        snapshot = MeasurementSnapshot.model_validate(data["measurement_snapshot"])
        if snapshot.base_commit != subject["base_ref"] or set(snapshot.before) != set(
            paths
        ):
            raise ValueError(
                "Captured snapshot differs from the declared baseline/scope."
            )
        row.snapshot_status = "captured_hash_validated"
        # Snapshot hashes are checked by the model, not independently against Git here.
        if all(
            status in {"git_source_string", "base_snapshot_file"}
            for status in snapshot.baseline_status.values()
        ):
            net = sum(
                len(source.source.splitlines()) for source in snapshot.after.values()
            ) - sum(
                len(source.source.splitlines()) for source in snapshot.before.values()
            )
            row.growth_group = (
                "growth" if net > 0 else "shrinkage" if net < 0 else "net_zero"
            )
    structural = (metrics.get("design_quality") or {}).get("structural") or {}
    row.m1_scope = structural.get("source_role", "reported")
    if structural.get("status") == "ok":
        comparison = StructuralComparison.model_validate(structural["comparison"])
        row.m1_before = comparison.before.v_struct
        row.m1_after = comparison.after.v_struct
        row.protocol = comparison.protocol_sha256
    return row


def load_evidence(
    folder: Path | list[Path],
    *,
    input_format: str = "auto",
    grouping: Path | None = None,
    native_pilot: Path | None = None,
    collector_diagnostics: Path | None = None,
) -> dict[str, Any]:
    folders = [folder] if isinstance(folder, Path) else folder
    if not folders:
        raise ValueError("Select at least one experiment directory.")
    folders = [item.resolve(strict=True) for item in folders]
    if not all(item.is_dir() for item in folders):
        raise ValueError("Experiment inputs must be directories.")
    folder = folders[0]
    sources: dict[str, str] = {}

    def read(path: Path) -> Any:
        content = path.read_bytes()
        sources[str(path.resolve())] = hashlib.sha256(content).hexdigest()
        try:
            return json.loads(content)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError(f"Invalid JSON evidence {path}: {error}") from error

    mode = (
        "matrix"
        if input_format == "auto" and (folder / "matrix.json").is_file()
        else input_format
    )
    mode = "reports" if mode == "auto" else mode
    if mode == "matrix" and len(folders) != 1:
        raise ValueError(
            "Matrix mode takes one folder; select multiple folders only for reports."
        )
    cases, duplicates, diagnostics, attempts = [], [], [], []
    matrix: dict[str, Any] = {}
    if mode == "matrix":
        matrix = read(folder / "matrix.json")
        for item in matrix["cases"]:
            row = Case(
                **{key: item[key] for key in Case.model_fields if key in item},
                case_id=item["report_sha256"],
                deltas={
                    key: number(value)
                    for key, value in item["proxy_directions_not_m1_components"].items()
                },
            )
            if (row.m1_before is None) != (row.m1_after is None):
                raise ValueError("A matrix M-1 pair is only partially populated.")
            if row.m1_before is not None:
                # The historical matrix schema does not record a comparable protocol identity.
                raise ValueError(
                    "Scored matrices need protocol-aware schema support; use the original reports."
                )
            cases.append(row)
        if len(cases) != matrix["counts"]["reports"]:
            raise ValueError("Matrix report count differs from its rows.")
        views = {item["execution_id"]: item for item in matrix.get("replay_views", [])}
        for row in cases:
            if row.execution_id in views:
                row.unchanged_production_pair = views[row.execution_id][
                    "unchanged_production_pair"
                ]
        attempts = matrix.get("recent_attempts_without_report", [])
        if grouping is None:
            references = [
                Path(path)
                for path in matrix.get("inputs", {})
                if Path(path).name == "grouping.json"
            ]
            if references:
                if references[0].is_file():
                    grouping = references[0]
                    if digest(grouping) != matrix["inputs"][str(grouping)]:
                        raise ValueError(
                            "The matrix's referenced grouping evidence changed."
                        )
                else:
                    diagnostics.append(
                        "Referenced grouping evidence is unavailable; using only fields retained in the matrix."
                    )
    else:
        seen: set[str] = set()
        for path in sorted(
            {path for directory in folders for path in directory.rglob("*.json")}
        ):
            data = read(path)
            replay_parent = None
            if isinstance(data, dict) and data.get("mode") == "metrics-only-replay-v1":
                replay = data
                source_metrics = replay.get("source_metrics", {})
                if not all(key in source_metrics for key in ("original", "modified")):
                    raise ValueError(f"Replay has no collected source stages: {path}")
                replay_parent = Path(replay["input_report"]).resolve(strict=True)
                parent = read(replay_parent)
                if sources[str(replay_parent)] != replay["input_report_sha256"]:
                    raise ValueError(f"Replay parent report fingerprint changed: {replay_parent}")
                data = {
                    **parent,
                    "measurement_snapshot": replay["measurement_snapshot"],
                    "metrics": {
                        **parent["metrics"],
                        "original": source_metrics["original"],
                        "modified": source_metrics["modified"],
                        "design_quality": {"structural": replay["structural"]},
                    },
                }
            if not isinstance(data, dict) or not isinstance(data.get("metrics"), dict):
                continue
            metrics = data["metrics"]
            if not all(
                isinstance(metrics.get(key), dict) for key in ("original", "modified")
            ):
                continue
            fingerprint = sources[str(path.resolve())]
            if fingerprint in seen:
                duplicates.append(str(path))
                continue
            seen.add(fingerprint)
            try:
                row = _raw_case(data, fingerprint)
                if replay_parent:
                    row.report_sha256 = replay["input_report_sha256"]
                    row.metric_replay = str(path.resolve())
                    row.report_path = str(replay_parent)
                cases.append(row)
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(
                    f"Invalid experiment report {path}: {error}"
                ) from error
        retained: dict[tuple[str, str], Case] = {}
        for row in cases:
            identity = row.report_sha256, row.measurement_extent
            previous = retained.get(identity)
            if previous and previous.metric_replay and row.metric_replay:
                raise ValueError("Multiple metric replays for the same report/extent; select one explicit replay version.")
            if previous is None or row.metric_replay:
                retained[identity] = row
            if previous:
                diagnostics.append(f"Retained one metrics-only view, not a new experiment: {row.report_sha256}.")
        cases = list(retained.values())
        if grouping is None:
            candidates = [
                path
                for path in (
                    folder / "grouping.json",
                    folder / "analysis" / "grouping.json",
                )
                if path.is_file()
            ]
            if len(candidates) > 1:
                raise ValueError(
                    "Multiple grouping files found; specify --grouping explicitly."
                )
            grouping = candidates[0] if candidates else None
    if not cases:
        raise ValueError(
            "No saved full experiment reports found in the selected input."
        )
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("The evidence matrix contains duplicate report fingerprints.")
    if grouping is not None:
        classifications = read(grouping)["reports"]
        classified = {item["sha256"]: item for item in classifications}
        if len(classified) != len(classifications):
            raise ValueError(
                "Grouping evidence contains duplicate report fingerprints."
            )
        for row in cases:
            item = classified.get(row.report_sha256)
            if item is not None:
                for field in ("task_family", "growth_group"):
                    if field in item:
                        setattr(row, field, item[field])
            else:
                diagnostics.append(
                    f"No matching hash in grouping evidence: {row.case_id}."
                )
    pilot = native_pilot or folder / "java-pmd-pilot" / "pilot.json"
    native_pairs = []
    if native_pilot is not None or pilot.is_file():
        executions = {row.execution_id: row for row in cases if row.execution_id}
        if len(executions) != sum(bool(row.execution_id) for row in cases):
            raise ValueError(
                "Native pilot matching requires unambiguous execution IDs."
            )
        for item in read(pilot)["cases"]:
            pair = NativePair.model_validate(item)
            if any(
                previous.execution_id == pair.execution_id for previous in native_pairs
            ):
                raise ValueError(f"Duplicate native pilot pair: {pair.execution_id}")
            matched = executions.get(pair.execution_id)
            if matched is None or matched.issue != pair.issue:
                raise ValueError(
                    f"Native pilot pair is outside the selected cohort: {pair.execution_id}"
                )
            native_pairs.append(pair)
            if not pair.complete:
                diagnostics.append(
                    f"Native pair unavailable/incomparable: {pair.execution_id}; "
                    "check stage statuses and rule inventories."
                )
    collector = None
    if collector_diagnostics is not None:
        raw = read(collector_diagnostics)
        selected = {row.report_sha256 for row in cases}
        matched = [item for item in raw["cases"] if item["report_sha256"] in selected]
        if not matched:
            raise ValueError(
                "Collector diagnostics do not match any selected report hashes."
            )
        if not all(
            item[stage]["same_sources_and_hashes"]
            for item in matched
            for stage in ("before", "after")
        ):
            raise ValueError("File-order diagnostics lack unchanged-source evidence.")
        collector = {
            "checked": len(matched),
            "order_sensitive": sum(
                any(item[stage]["order_changes_score"] for stage in ("before", "after"))
                for item in matched
            ),
        }
    return {
        "input_directory": "; ".join(str(item) for item in folders),
        "input_format": mode,
        "cases": [row.model_dump() for row in cases],
        "native_pairs": [pair.model_dump() for pair in native_pairs],
        "sources": sources,
        "duplicates_excluded": duplicates,
        "diagnostics": diagnostics,
        "attempts_without_report": attempts,
        "collector_diagnostic": collector,
    }


def group_rows(cases: list[Case]) -> list[dict[str, Any]]:
    result = []
    for stratum, selected in (
        ("all", cases),
        ("strict_pass", [case for case in cases if case.strict_pass]),
    ):
        for dimension in DIMENSIONS:
            buckets: dict[str, list[Case]] = defaultdict(list)
            for case in selected:
                buckets[getattr(case, dimension)].append(case)
            for label, rows in sorted(buckets.items()):
                for metric in METRICS:
                    counts = Counter(direction(row.deltas.get(metric)) for row in rows)
                    issues: dict[str, list[Case]] = defaultdict(list)
                    for row in rows:
                        issues[row.issue].append(row)
                    result.append(
                        {
                            "stratum": stratum,
                            "dimension": dimension,
                            "group": label,
                            "metric": metric,
                            "reports": len(rows),
                            "issues": len(issues),
                            "repositories": len({row.repository for row in rows}),
                            **{
                                name: counts[name]
                                for name in (
                                    "increased",
                                    "unchanged",
                                    "decreased",
                                    "missing",
                                )
                            },
                            **{
                                f"issue_balanced_{name}": sum(
                                    sum(
                                        direction(row.deltas.get(metric)) == name
                                        for row in cluster
                                    )
                                    / len(cluster)
                                    for cluster in issues.values()
                                )
                                / len(issues)
                                for name in (
                                    "increased",
                                    "unchanged",
                                    "decreased",
                                    "missing",
                                )
                            },
                        }
                    )
    return result


def summarize(evidence: dict[str, Any]) -> dict[str, Any]:
    cases = [Case.model_validate(row) for row in evidence["cases"]]
    extents = {row.measurement_extent for row in cases}
    if len(extents) > 1:
        raise ValueError("Do not pool selected-file, whole-project or unspecified measurement extents; build separate dashboards.")
    primary = "production" if any(row.scope_deltas for row in cases) else "reported"
    if primary == "production":
        cases = [
            row.model_copy(update={
                "deltas": row.scope_deltas.get("production", {}),
                "growth_group": row.scope_changes.get("production", {}).get("growth_group", UNKNOWN),
                "m1_before": row.m1_before if row.m1_scope == "production" else None,
                "m1_after": row.m1_after if row.m1_scope == "production" else None,
            })
            for row in cases
        ]
    strict = [row for row in cases if row.strict_pass]
    native = [NativePair.model_validate(pair) for pair in evidence["native_pairs"]]
    complete = [
        pair for pair in native
        if pair.complete and pair.source_role in {"unspecified", primary}
        and (pair.measurement_extent == "unspecified" or pair.measurement_extent in extents)
    ]
    counts = {
        "reports": len(cases),
        "issues": len({row.issue for row in cases}),
        "repositories": len({row.repository for row in cases}),
        "source_pairs": sum(row.source_pair for row in cases),
        "strict_passes": len(strict),
        "strict_pass_issues": len({row.issue for row in strict}),
        "recorded_m1_pairs": sum(
            row.m1_before is not None and row.m1_after is not None for row in cases
        ),
    }
    native_directions = Counter()
    for pair in complete:
        before, after = [
            pair.stages[stage].rule_counts for stage in ("before", "after")
        ]
        changes = [after[rule] - count for rule, count in before.items()]
        label = (
            "unchanged"
            if all(value == 0 for value in changes)
            else (
                ("more_burden" if pair.measurement_kind == "operational_burden_counts" else "more_findings")
                if all(value >= 0 for value in changes)
                else ("less_burden" if pair.measurement_kind == "operational_burden_counts" else "fewer_findings")
                if all(value <= 0 for value in changes)
                else "mixed"
            )
        )
        native_directions[label] += 1
    return {
        "measurement_scope": primary,
        "measurement_extent": next(iter(extents)) if extents else "unspecified",
        "counts": counts,
        "groups": group_rows(cases),
        "directions": {
            name: {
                metric: dict(Counter(direction(row.deltas.get(metric)) for row in rows))
                for metric in METRICS
            }
            for name, rows in (("all", cases), ("strict_pass", strict))
        },
        "native_complete_pairs": len(complete),
        "native_incomplete_pairs": len(native) - len(complete),
        "native_directions": dict(native_directions),
        "dimension_coverage": {
            dimension: sum(
                getattr(row, dimension)
                not in {UNKNOWN, "unavailable", "not_independently_classified"}
                and not getattr(row, dimension).startswith("unclassified")
                for row in cases
            )
            for dimension in DIMENSIONS
            if dimension != "issue"
        }
        | {
            "production_repository_module_sloc": 0,
            "issue_clarity_rubric": 0,
            "historical_active_maintainer_count": 0,
            "independent_quality_judgments": 0,
        },
        "collector_diagnostic": evidence["collector_diagnostic"],
        "diagnostics": evidence["diagnostics"],
        "limitations": [
            "Saved reports are not independent candidates: repeated issues, scopes, models and harness versions remain clustered.",
            "In a latest-status corpus, retained older report metrics keep their original verification; strict passes require a report from the latest attempt.",
            "Directions use an absolute 1e-12 zero tolerance; magnitudes and incompatible protocols are not pooled.",
            "Complexity/readability are unqualified proxies, not M-1 components or independent quality judgments.",
            "Trained Buse-Weimer scores are separate from the legacy readability proxy; transfer of this Java-trained model to C# is exploratory.",
            "Issue-balanced fractions average within-issue direction fractions, including missing values; they are descriptive, not independent replications.",
            "Task/growth classifications are retained from hashed evidence, not inferred from outcome signs or repository names.",
            "Candidate growth and verification are post-generation descriptors, not pretreatment causal explanations.",
            "Native rule counts do not establish construct coverage; incomplete pairs stay unavailable, never zero.",
            "Repository size, issue clarity, maintainer activity and independent quality have not been coded by this tool.",
            "Recorded M-1 availability does not establish independent construct validation or expert endorsement.",
            "Inspected evidence remains exploratory development evidence; no confidence intervals or causal effects are estimated.",
        ],
    }


def findings_markdown(evidence: dict[str, Any], summary: dict[str, Any]) -> str:
    c = summary["counts"]
    lines = [
        "# Evidence findings: descriptive, not causal",
        "",
        f"Measurement: **{summary['measurement_scope']} / {summary['measurement_extent']}**. "
        "Source role is not measurement extent; missing scoped measurements are not replaced with historical mixed values.",
        "",
        f"Scope: **{c['reports']} reports, {c['issues']} issues, {c['repositories']} repositories**. "
        f"Strict build/test passes: **{c['strict_passes']} reports across {c['strict_pass_issues']} issues**. "
        f"Retained source pairs: **{c['source_pairs']}**. Recorded usable M-1 pairs: **{c['recorded_m1_pairs']}**.",
        "",
        "## 1. Observed metric directions",
        "",
        "| Stratum | Proxy | Increased | Unchanged | Decreased | Missing |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for stratum, metrics in summary["directions"].items():
        for metric, counts in metrics.items():
            lines.append(
                f"| {stratum} | {metric} | "
                + " | ".join(
                    str(counts.get(name, 0))
                    for name in ("increased", "unchanged", "decreased", "missing")
                )
                + " |"
            )
    lines += [
        "",
        "A recorded test pass can coexist with higher complexity proxies. This does not prove complete requirement satisfaction, unjustified growth or structural regression. "
        "Readability and complexity are different indicators; their signs must not be collapsed into a quality verdict.",
        "",
        "## 2. Group patterns",
        "",
        "All candidate outcomes are retained below. Each issue also has its own stratum in groups.csv, and strict-pass counterparts are retained separately. "
        "The issue-balanced increase fraction gives each issue equal weight within a group, including its missing observations; it is not an inferential estimate.",
        "",
        "| Dimension / group | Proxy | Reports | Issues | Increased / same / decreased / missing | Issue-balanced increase |",
        "|---|---|---:|---:|---|---:|",
    ]
    for group in summary["groups"]:
        if group["stratum"] == "all" and group["dimension"] in {
            "language",
            "task_family",
            "growth_group",
            "verification",
        }:
            label = (group["dimension"] + " / " + group["group"]).replace("|", "\\|")
            directions = " / ".join(
                str(group[name])
                for name in ("increased", "unchanged", "decreased", "missing")
            )
            lines.append(
                f"| {label} | {group['metric']} | {group['reports']} | {group['issues']} | {directions} | {group['issue_balanced_increased']:.1%} |"
            )
    by_issue = Counter(row["issue"] for row in evidence["cases"])
    largest, n = by_issue.most_common(1)[0]
    lines += [
        "",
        f"The largest issue cluster contributes **{n}/{c['reports']} reports** ({largest}). Run-weighted patterns must therefore be checked against within-issue variation and issue-balanced descriptions.",
        "",
        "Task and growth strata are associations, not explanations by themselves. Growth describes net text lines, including comments/blanks, not production SLOC or churn. A growth group can contain necessary implementation, tests, comments or unjustified structure. "
        "Unknown/unclassified cells remain visible; no small/medium/large thresholds or favorable subgroups were invented.",
        "",
        "## 3. Native analyzer evidence and measurement artifacts",
        "",
        f"Complete native before/after pairs: **{summary['native_complete_pairs']}**; incomplete: **{summary['native_incomplete_pairs']}**. "
        f"Native count/burden vector directions: {json.dumps(summary['native_directions'], sort_keys=True)}.",
        "",
        "These are rule counts, not qualified M-1 component scores. Stable counts can coexist with changed SLOC/density, and zero findings under a narrow rule do not show absence of SOLID problems or smells.",
    ]
    diagnostic = summary["collector_diagnostic"]
    if diagnostic is not None:
        lines += [
            "",
            f"Matched unchanged-source file-order diagnostics changed cognitive scores in **{diagnostic['order_sensitive']}/{diagnostic['checked']} cases**. "
            "This directly supports a collector/scope artifact in that checked subset, not a maintenance-quality change or universal failure of M-1.",
        ]
    else:
        lines += [
            "",
            "No matched file-order diagnostic was supplied; collector robustness is not established by this dashboard.",
        ]
    lines += ["", "## 4. What remains unsupported", ""]
    lines += [
        f"- {key}: {value}/{c['reports']} records available/coded."
        for key, value in summary["dimension_coverage"].items()
    ]
    lines += [
        "",
        "There is no supported causal claim that language, issue clarity, repository size or maintainer activity explains the observed directions. "
        "Independent assessment is still needed to distinguish justified growth, real regression and construct mismatch. "
        "The bounded P2 direction is instrument validity and interpretation limits, not the claim that AI maintenance always worsens M-1.",
        "",
        "## Limitations",
        "",
        *[f"- {item}" for item in summary["limitations"]],
        "",
        "## Evidence provenance",
        "",
        *[
            f"- `{path}`: SHA-256 `{fingerprint}`"
            for path, fingerprint in evidence["sources"].items()
        ],
        "",
    ]
    return "\n".join(lines)


def build_dashboard(
    folder: Path | list[Path], output: Path, **options: Any
) -> dict[str, Any]:
    from src.report.evidence_dashboard import frontend_provenance, render_dashboard

    if output.exists():
        raise ValueError(
            "Choose a new output directory; existing evidence is never overwritten."
        )
    folders = [folder] if isinstance(folder, Path) else folder
    if any(output.resolve().is_relative_to(item.resolve()) for item in folders):
        raise ValueError(
            "Output must be outside the input folder to prevent recursive self-ingestion."
        )
    evidence = load_evidence(folder, **options)
    summary = summarize(evidence)
    page, charts = render_dashboard(evidence, summary)
    output.mkdir(parents=True, exist_ok=False)
    artifacts = {
        "dashboard.html": page,
        "findings.md": findings_markdown(evidence, summary),
        **charts,
    }
    for name, content in artifacts.items():
        (output / name).write_text(content, encoding="utf-8", newline="\n")
    for name, payload in (("evidence.json", evidence), ("findings.json", summary)):
        (output / name).write_text(
            json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
    with (output / "groups.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summary["groups"][0]))
        writer.writeheader()
        writer.writerows(summary["groups"])
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "inputs": evidence["sources"],
        "input_format": evidence["input_format"],
        "generator_sha256": digest(Path(__file__)),
        "renderer_sha256": digest(
            Path(__file__).parents[1] / "report" / "evidence_dashboard.py"
        ),
        "frontend": frontend_provenance(),
        "outputs": {path.name: digest(path) for path in output.iterdir()},
        "diagnostics": evidence["diagnostics"],
        "duplicates_excluded": evidence["duplicates_excluded"],
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiments-dir", required=True, type=Path, nargs="+")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument(
        "--input-format", choices=("auto", "reports", "matrix"), default="auto"
    )
    parser.add_argument(
        "--grouping",
        type=Path,
        help="Existing grouping JSON; matches reports by SHA-256, never by issue name alone.",
    )
    parser.add_argument(
        "--native-pilot",
        type=Path,
        help="Optional native raw-count pilot JSON for this exact cohort.",
    )
    parser.add_argument(
        "--collector-diagnostics",
        type=Path,
        help="Optional unchanged-source file-order diagnostic JSON.",
    )
    args = parser.parse_args(argv)
    try:
        summary = build_dashboard(
            args.experiments_dir,
            args.output_dir,
            input_format=args.input_format,
            grouping=args.grouping,
            native_pilot=args.native_pilot,
            collector_diagnostics=args.collector_diagnostics,
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Evidence dashboard failed: {error}\n")
    print(
        json.dumps(
            {"output": str(args.output_dir.resolve()), **summary["counts"]}, indent=2
        )
    )
    for diagnostic in summary.get("diagnostics", []):
        print(f"Warning: {diagnostic}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
