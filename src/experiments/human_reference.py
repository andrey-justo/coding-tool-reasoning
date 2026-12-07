from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import logging
import math
import re
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any

from src.evaluation.metrics.complexity import (
    LegacyComplexityMetricsStrategy as ComplexityMetricsStrategy,
)
from src.evaluation.metrics.readability import (
    LegacyReadabilityMetricsStrategy as ReadabilityMetricsStrategy,
)
from src.evaluation.metrics.source_metrics import (
    BuseWeimerModel,
    measure_complexity,
    measure_readability,
)
from src.evaluation.metrics.source_scopes import (
    SourceScopePolicy,
    load_scope_policy,
    measure_source_files,
    production_sources,
)
from src.models.structural_metrics import MeasurementSnapshot
from src.service.source_text import decode_source

_COMPLEXITY = ComplexityMetricsStrategy()
_READABILITY = ReadabilityMetricsStrategy()
logger = logging.getLogger(__name__)
_FIELDS = {
    "cyclomatic_complexity": ("complexity", "cyclomatic_complexity"),
    "cognitive_complexity": ("complexity", "cognitive_complexity"),
    "readability_proxy": ("readability", "buse_weimer_proxy"),
}


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "--no-pager", "--literal-pathspecs", "-C", str(repo), *args],
        stderr=subprocess.PIPE,
    )


def _commit(repo: Path, ref: str) -> str:
    return (
        _git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        .decode()
        .strip()
    )


def _ancestor(repo: Path, before: str, after: str) -> None:
    result = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", before, after],
        capture_output=True,
    )
    if result.returncode == 1:
        raise ValueError(f"{before} is not an ancestor of {after}.")
    result.check_returncode()


def preflight_reference(
    repo: Path, baseline: str, human_ref: str, human_base: str
) -> dict[str, Any]:
    from src.experiments.issue_mcp_experiment import _base_ref_worktree

    baseline, human, parent = (
        _commit(repo, ref) for ref in (baseline, human_ref, human_base)
    )
    if human == baseline or parent == human:
        raise ValueError("Reference must contain a nonempty change distinct from baseline.")
    _ancestor(repo, baseline, human)
    _ancestor(repo, parent, human)
    patch = _git(
        repo, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
        "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/",
        parent, human,
    )
    if not patch:
        raise ValueError("Reference patch is empty.")
    with _base_ref_worktree(repo, baseline, []) as workspace:
        if workspace is None:
            raise RuntimeError("Cannot materialize baseline for reference preflight.")
        check = subprocess.run(
            ["git", "-c", "core.autocrlf=false", "apply", "--check",
             "--whitespace=nowarn", "-"],
            cwd=workspace, input=patch, capture_output=True, timeout=120,
        )
    if check.returncode not in (0, 1):
        check.check_returncode()
    diagnostics = check.stderr.decode("utf-8", errors="replace")
    if check.returncode:
        logger.warning("Full reference patch is ineligible: %s", diagnostics)
    return {
        "status": "eligible" if check.returncode == 0 else "ineligible",
        "base_commit": baseline, "human_commit": human, "patch_base": parent,
        "full_patch_sha256": _hash(patch), "diagnostics": diagnostics,
        "verification": "not_run", "independent_quality_ground_truth": False,
    }


def _paths(subject: dict[str, Any]) -> list[str]:
    paths = subject.get("target_files") or [subject.get("target_file")]
    if (
        not isinstance(paths, list)
        or not paths
        or any(not isinstance(name, str) or not name for name in paths)
    ):
        raise ValueError("The report must have a nonempty target-file scope.")
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate target paths would bias concatenated metrics.")
    for name in paths:
        path = PurePosixPath(name)
        if (
            "\\" in name
            or ":" in name
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != name
            or name == "."
            or any(character in name for character in "\r\n\0")
        ):
            raise ValueError(f"Noncanonical repository-relative target path: {name!r}")
    return paths


def _blobs(repo: Path, commit: str, paths: list[str]) -> dict[str, bytes | None]:
    records = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths)
    modes = {}
    for entry in records.split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            modes[name.decode("utf-8")] = metadata.split()[0]
    blobs = {}
    for path in paths:
        if path not in modes:
            blobs[path] = None
        elif modes[path] not in {b"100644", b"100755"}:
            raise ValueError(f"Only regular source files can be measured: {path}")
        else:
            blobs[path] = _git(repo, "show", f"{commit}:{path}")
    return blobs


def _texts(blobs: dict[str, bytes | None]) -> dict[str, str]:
    return {
        path: "" if blob is None else decode_source(blob, label=path).text
        for path, blob in blobs.items()
    }


def _scores(code: str) -> dict[str, float]:
    return {
        **_COMPLEXITY.compute(code),
        "readability_proxy": _READABILITY.buse_weimer_readability_proxy(code),
    }


def _legacy_scores(
    sources: dict[str, str], *, strip_source_whitespace: bool = False
) -> dict[str, float]:
    return _scores(
        "\n\n".join(
            f"### FILE: {path}\n{code.strip() if strip_source_whitespace else code}"
            for path, code in sources.items()
        )
    )


def _archived_scores(report: dict[str, Any], stage: str) -> dict[str, float]:
    result = {}
    for metric, (group, key) in _FIELDS.items():
        value = report["metrics"][stage][group].get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError(f"Missing/nonfinite archived {stage} metric: {metric}")
        result[metric] = float(value)
    return result


def _check_scores(
    actual: dict[str, float], recorded: dict[str, float], label: str
) -> None:
    for name, value in actual.items():
        if not math.isclose(value, recorded[name], rel_tol=0, abs_tol=1e-12):
            raise ValueError(
                f"{label} {name} cannot be reproduced: {value} != {recorded[name]}. "
                "Do not compare different source scopes or collector versions."
            )


def _delta(before: dict[str, float], after: dict[str, float]) -> dict[str, float]:
    return {name: after[name] - value for name, value in before.items()}


def _direction(value: float) -> str:
    return (
        "unchanged"
        if math.isclose(value, 0, abs_tol=1e-12)
        else "increased"
        if value > 0
        else "decreased"
    )


def _source_scores(
    sources: dict[str, str], model: BuseWeimerModel,
    scope_policy: SourceScopePolicy | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    parser = getattr(model, "csharp_parser", None)
    measurements = {
        "complexity": measure_complexity(
            sources, **({"csharp_parser": parser} if parser is not None else {})
        ),
        "readability": measure_readability(sources, model),
    } if scope_policy is None else measure_source_files(sources, model, scope_policy)
    if scope_policy:
        production_sources(sources, scope_policy)
    primary = measurements["source_scopes"]["scopes"]["production"] if scope_policy else measurements
    scores = {}
    for group, names in (
        ("complexity", ("cyclomatic_complexity", "cognitive_complexity")),
        ("readability", ("buse_weimer", "without_comments_debug")),
    ):
        for name in names:
            value = primary[group].get(name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"Reference measurement unavailable: {group}.{name}")
            scores[name] = float(value)
    return scores, measurements


def compare_human_reference(
    report_path: Path,
    *,
    human_ref: str | None = None,
    human_base: str | None = None,
    repo_path: Path | None = None,
    reference_url: str | None = None,
    strip_source_whitespace: bool = False,
    readability_model_config: Path | None = None,
    require_full_patch: bool = False,
    source_scope_config: Path | None = None,
) -> dict[str, Any]:
    if source_scope_config and not readability_model_config:
        raise ValueError("Scoped reference comparison requires --readability-model-config; legacy proxies cannot be repartitioned.")
    policy = load_scope_policy(source_scope_config)
    scope_options = {"scope_policy": policy} if policy else {}
    if readability_model_config and strip_source_whitespace:
        raise ValueError(
            "Source-functions-v2 does not use legacy whitespace stripping."
        )
    model = (
        BuseWeimerModel.from_config(readability_model_config)
        if readability_model_config
        else None
    )
    raw = report_path.read_bytes()
    report = json.loads(raw)
    subject = report["subject"]
    paths = _paths(subject)
    repo = repo_path if repo_path is not None else Path(subject["repo_path"])
    base = subject["base_ref"]
    if not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("The experiment baseline must be a pinned full commit SHA.")
    base = _commit(repo, base)
    recorded_reference = human_ref is None
    if human_ref is None:
        if not subject.get("linked_pr_number"):
            raise ValueError(
                "No linked human PR is recorded. Supply --human-ref for a verified "
                "historical fix; HEAD or the experiment baseline is not a human fix."
            )
        human_ref = subject["head_ref"]
        if not isinstance(human_ref, str) or not re.fullmatch(
            r"[a-f0-9]{40}", human_ref
        ):
            raise ValueError(
                "The recorded human PR head must be a pinned full commit SHA."
            )
    human = _commit(repo, human_ref)
    if human == base:
        raise ValueError("The human reference equals the experiment baseline.")
    if human_base is None:
        parents = (
            _git(repo, "rev-list", "--parents", "-n", "1", human).decode().split()[1:]
        )
        if len(parents) != 1:
            raise ValueError(
                "Supply --human-base explicitly for a merge or root commit."
            )
        patch_base = parents[0]
    else:
        patch_base = _commit(repo, human_base)
    if patch_base == human:
        raise ValueError("The human patch range is empty.")
    _ancestor(repo, patch_base, human)
    _ancestor(repo, base, human)
    applicability = None
    if require_full_patch:
        applicability = preflight_reference(repo, base, human, patch_base)
        if applicability["status"] != "eligible":
            raise ValueError(f"Full reference patch is ineligible: {applicability['diagnostics']}")
    before_blobs = _blobs(repo, base, paths)
    before = _texts(before_blobs)
    measurements = {}
    if model is not None:
        baseline, measurements["baseline"] = _source_scores(before, model, **scope_options)
        ai = None
    else:
        baseline = _legacy_scores(
            before, strip_source_whitespace=strip_source_whitespace
        )
        _check_scores(baseline, _archived_scores(report, "original"), "Baseline")
        ai = _archived_scores(report, "modified")
    ai_sources = None
    if report.get("measurement_snapshot") is not None:
        snapshot = MeasurementSnapshot.model_validate(report["measurement_snapshot"])
        if snapshot.base_commit != base or set(snapshot.before) != set(paths):
            raise ValueError("Captured AI sources do not match the baseline and scope.")
        if any("failed" in status for status in snapshot.baseline_status.values()):
            raise ValueError(
                "Captured baseline provenance contains failed source reads."
            )
        if any(snapshot.before[path].source != before[path] for path in paths):
            raise ValueError(
                "Captured before sources differ from the pinned Git baseline."
            )
        ai_sources = {path: snapshot.after[path].source for path in paths}
        if model is not None:
            ai, measurements["ai"] = _source_scores(ai_sources, model, **scope_options)
        else:
            _check_scores(
                _legacy_scores(
                    ai_sources, strip_source_whitespace=strip_source_whitespace
                ),
                ai,
                "Captured AI candidate",
            )
    if ai is None:
        raise ValueError("Source-functions-v2 requires captured final AI sources.")

    changed = [
        path.decode("utf-8")
        for path in _git(
            repo, "diff", "--name-only", "--no-renames", "-z", patch_base, human
        ).split(b"\0")
        if path
    ]
    # Replay only the fix, not intervening changes between the experiment and PR.
    patch = _git(
        repo,
        "diff",
        "--binary",
        "--full-index",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        patch_base,
        human,
        "--",
        *paths,
    )
    _texts(_blobs(repo, human, paths))
    with TemporaryDirectory(prefix="human-reference-") as directory:
        workspace = Path(directory)
        for path, blob in before_blobs.items():
            if blob is not None:
                target = workspace.joinpath(*PurePosixPath(path).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob)
        if patch:
            for check in (True, False):
                command = [
                    "git",
                    "-c",
                    "core.autocrlf=false",
                    "-c",
                    "core.eol=lf",
                    "apply",
                    "--whitespace=nowarn",
                ]
                if check:
                    command.append("--check")
                subprocess.run(
                    [*command, "-"],
                    input=patch,
                    cwd=workspace,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
        human_blobs = {
            path: target.read_bytes() if target.exists() else None
            for path in paths
            for target in [workspace.joinpath(*PurePosixPath(path).parts)]
        }
    human_sources = _texts(human_blobs)
    if model is not None:
        human_scores, measurements["human"] = _source_scores(human_sources, model, **scope_options)
    else:
        human_scores = _legacy_scores(
            human_sources, strip_source_whitespace=strip_source_whitespace
        )
    human_delta, ai_delta = _delta(baseline, human_scores), _delta(baseline, ai)
    if reference_url is None:
        prefix = report["issue"]["url"].split("/issues/")[0]
        reference_url = (
            f"{prefix}/pull/{subject['linked_pr_number']}"
            if recorded_reference
            else f"{prefix}/commit/{human}"
        )
    return {
        "reference_applicability": applicability,
        "mode": "human-reference-source-comparison-v2"
        if model is not None
        else "human-reference-proxy-comparison-v1",
        "status": "ok",
        "issue": report["issue"]["url"],
        "execution_id": report.get("run", {}).get("execution_id"),
        "input_report": str(report_path.resolve()),
        "input_report_sha256": _hash(raw),
        "collector_sha256": {
            Path(name).name: _hash(Path(name).read_bytes())
            for name in (
                __file__,
                inspect.getfile(ComplexityMetricsStrategy),
                inspect.getfile(ReadabilityMetricsStrategy),
                inspect.getfile(decode_source),
                *([inspect.getfile(measure_complexity)] if model is not None else []),
            )
        },
        "reference": {
            "url": reference_url,
            "experiment_base": base,
            "human_commit": human,
            "human_patch_base": patch_base,
            "scoped_patch_sha256": _hash(patch),
            "replayed_onto_experiment_base": True,
            "human_authorship_and_issue_resolution": "requires_independent_review",
            "human_verification": "not_run",
            "quality_ground_truth": False,
        },
        "scope": {
            "primary_source_role": "production" if policy else "reported",
            "measurement_extent": "selected_files",
            "source_scope_policy_sha256": policy.sha256 if policy else None,
            "target_files_in_original_order": paths,
            "human_changed_paths_in_scope": [path for path in changed if path in paths],
            "human_changed_paths_outside_scope": [
                path for path in changed if path not in paths
            ],
        },
        "protocol": "source-functions-v2"
        if model is not None
        else "legacy-concatenated-proxy-v1; identical file markers/order for all candidates",
        **(
            {
                "measurements": measurements,
                "m1_component": False,
                "reference_snapshot": MeasurementSnapshot.model_validate(
                    {
                        "base_commit": base,
                        "before": {
                            path: {
                                "source": text,
                                "sha256": _hash(text.encode("utf-8")),
                            }
                            for path, text in before.items()
                        },
                        "after": {
                            path: {
                                "source": text,
                                "sha256": _hash(text.encode("utf-8")),
                            }
                            for path, text in human_sources.items()
                        },
                        "baseline_status": {
                            path: "verified_git_source" for path in paths
                        },
                    }
                ).model_dump(mode="json"),
            }
            if model is not None
            else {}
        ),
        "strip_source_whitespace": strip_source_whitespace,
        "ai_source_status": "captured_and_reproduced"
        if ai_sources is not None
        else "reported_only_final_sources_not_captured",
        "ai_verification_as_reported": report.get("testability_gate"),
        "baseline": baseline,
        "human": human_scores,
        "ai": ai,
        "comparison": [
            {
                "metric": name,
                "human_delta": human_delta[name],
                "ai_delta": ai_delta[name],
                "ai_minus_human_delta": ai_delta[name] - human_delta[name],
                "same_numeric_direction": _direction(ai_delta[name])
                == _direction(human_delta[name]),
            }
            for name in (_FIELDS if model is None else baseline)
        ],
        "per_file_diagnostics": [
            {
                "path": path,
                "baseline_present": before_blobs[path] is not None,
                "human_present": human_blobs[path] is not None,
                "baseline_source_sha256": _hash(before[path].encode("utf-8")),
                "human_source_sha256": _hash(human_sources[path].encode("utf-8")),
                "ai_source_sha256": _hash(ai_sources[path].encode("utf-8"))
                if ai_sources is not None
                else None,
                **(
                    {}
                    if model is not None
                    else {
                        "baseline": _scores(before[path])
                        if before_blobs[path] is not None
                        else None,
                        "human": _scores(human_sources[path])
                        if human_blobs[path] is not None
                        else None,
                        "ai": _scores(ai_sources[path])
                        if ai_sources is not None
                        else None,
                    }
                ),
            }
            for path in paths
        ],
        "limitations": [
            "A historical human fix is a reference, not independently established quality ground truth.",
            *(
                [
                    "Authentic BW is Java-trained; application to other languages is exploratory.",
                    "Comment-masked BW is a debug ablation, not a separately validated model.",
                    "Per-file diagnostics record source hashes; scores use the declared aggregate scope.",
                ]
                if model is not None
                else [
                    "Legacy proxies deliberately retain lexical, formatting, marker and cross-file nesting artifacts.",
                    "Per-file diagnostics reset boundaries but are still heuristics, not qualified language analyzers.",
                ]
            ),
            "Only the experiment's fixed target files are measured; outside-scope human changes are listed, not scored.",
            "The exact scoped human patch must apply without manual conflict resolution; no checkout, model or analyzer is run.",
            "No build/test validation was performed for the replayed human patch. Do not copy the AI verification result.",
            "Repeated reports and identical human patches are not independent human examples.",
            "AI final sources absent from legacy reports cannot be independently remeasured.",
            "M-1 remains unavailable; no native rule mapping, normalization or independent quality labels are created.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare a historical human fix with archived AI proxies on the same baseline and scope."
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--human-ref",
        help="Local human fix commit; otherwise use the report's recorded linked PR head.",
    )
    parser.add_argument(
        "--human-base",
        help="Patch range base; default is the fix commit's sole parent.",
    )
    parser.add_argument("--repo-path", type=Path)
    parser.add_argument("--source-scope-config", type=Path, help="Use the same registered production/test source policy for AI and maintainer measurements.")
    parser.add_argument(
        "--readability-model-config",
        type=Path,
        help="Use corrected per-file source metrics and authentic BW; requires captured final AI sources.",
    )
    parser.add_argument(
        "--strip-source-whitespace",
        action="store_true",
        help="Explicit compatibility with historical Git-source .strip() transport; never selected automatically.",
    )
    parser.add_argument("--reference-url", help="Issue-linked human PR/fix provenance.")
    parser.add_argument("--require-full-patch", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error(
            "--output must not already exist; historical evidence is immutable."
        )
    try:
        result = compare_human_reference(
            args.report,
            human_ref=args.human_ref,
            human_base=args.human_base,
            repo_path=args.repo_path,
            reference_url=args.reference_url,
            strip_source_whitespace=args.strip_source_whitespace,
            readability_model_config=args.readability_model_config,
            require_full_patch=args.require_full_patch,
            source_scope_config=args.source_scope_config,
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        detail = (
            error.stderr.decode("utf-8", errors="replace")
            if isinstance(error, subprocess.CalledProcessError) and error.stderr
            else str(error)
        )
        parser.error(f"Human reference unavailable: {detail}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
    print(
        json.dumps(
            {"output": str(args.output.resolve()), "comparison": result["comparison"]},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
