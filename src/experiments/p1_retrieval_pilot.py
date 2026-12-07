"""Bounded, local-only P1 retrieval instrumentation; not an accuracy study."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import multiprocessing
import random
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version
from multiprocessing.connection import Connection
from pathlib import Path, PurePosixPath
from typing import Callable, Literal

import yaml
from pydantic import Field, model_validator

from src.models.localizer.models import LocalizationStrategy
from src.models.study_campaign import StudyModel, SubjectBinding
from src.service.localizer.constants import _CODE_EXTENSIONS, _EXCLUDED_DIRS
from src.service.localizer.orchestrator import RepositoryIssueLocalizer
from src.service.localizer.strategies.ast_matching import AstMatchingStrategy
from src.service.localizer.strategies.filename import FilenameMatchingStrategy
from src.service.localizer.strategies.graph_memory import (
    GraphMemoryRelationshipStrategy,
)
from src.service.localizer.strategies.tfidf_content import TfIdfContentStrategy

logger = logging.getLogger(__name__)
StrategyName = Literal["filename", "tfidf", "ast", "graph_memory", "hybrid"]


class PilotConfig(StudyModel):
    schema_version: Literal[1]
    pilot_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    purpose: Literal["instrumentation_only"]
    source_task_config: str
    source_report: str
    issue_url: str
    repo_path: str
    base_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    query: str = Field(min_length=1)
    query_evidence: Literal["cached_title_only_pre_solution_status_unverified"]
    strategies: list[StrategyName] = Field(min_length=1)
    order_seed: int
    context_budgets_bytes: list[int] = Field(min_length=1)
    per_file_context_bytes: int = Field(gt=0)
    max_context_files: int = Field(gt=0)
    strategy_timeout_seconds: float = Field(gt=0, le=120)
    total_timeout_seconds: float = Field(gt=0, le=600)
    git_timeout_seconds: float = Field(gt=0, le=30)
    max_snapshot_bytes: int = Field(gt=0, le=67_108_864)
    max_candidate_files: int = Field(gt=0, le=5000)
    artifact_root: str
    planning_enabled: Literal[False]

    @model_validator(mode="after")
    def unique_positive_levels(self) -> PilotConfig:
        if len(set(self.strategies)) != len(self.strategies):
            raise ValueError("Strategies must be unique.")
        if any(budget <= 0 for budget in self.context_budgets_bytes):
            raise ValueError("Context budgets must be positive.")
        if len(set(self.context_budgets_bytes)) != len(self.context_budgets_bytes):
            raise ValueError("Context budgets must be unique.")
        return self


class RankedFile(StudyModel):
    path: str
    score: float
    relative_score: float
    selected: bool
    reasons: list[str]


class SnapshotEntry(StudyModel):
    path: str
    git_blob: str
    bytes: int
    sha256: str


class Observation(StudyModel):
    strategy: StrategyName
    invocation: Literal["first", "same_instance_repeat"]
    status: Literal["completed", "timed_out", "error", "not_started"]
    elapsed_seconds: float | None = None
    construction_seconds: float | None = None
    ranked_files: list[RankedFile] = Field(default_factory=list)
    error: str | None = None


def resolve_reference(config_path: Path, reference: str) -> Path:
    return (config_path.parent / reference.replace("\\", "/")).resolve()


def _git(
    repo: Path,
    timeout: float,
    deadline: float,
    *args: str,
    data: bytes | None = None,
) -> bytes:
    remaining = deadline - time.perf_counter()
    if remaining <= 0:
        raise TimeoutError("Total budget expired before a Git command.")
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=data,
        capture_output=True,
        check=True,
        timeout=min(timeout, remaining),
    ).stdout


def materialize_snapshot(
    config: PilotConfig, destination: Path, deadline: float
) -> list[SnapshotEntry]:
    repo = Path(config.repo_path)
    timeout = config.git_timeout_seconds
    _git(repo, timeout, deadline, "cat-file", "-e", f"{config.base_commit}^{{commit}}")
    tree = _git(
        repo,
        timeout,
        deadline,
        "ls-tree",
        "-rlz",
        config.base_commit,
    )
    entries: list[tuple[str, str, int]] = []
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, oid, size = metadata.split()
        path = raw_path.decode("utf-8")
        relative = PurePosixPath(path)
        if relative.suffix.lower() not in _CODE_EXTENSIONS:
            continue
        if set(relative.parts[:-1]) & _EXCLUDED_DIRS:
            continue
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError(f"Non-regular candidate source: {path}")
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or any(character in path for character in "\\:\r\n")
        ):
            raise ValueError(f"Unsafe candidate source path: {path}")
        entries.append((path, oid.decode("ascii"), int(size)))
    entries.sort()
    if not entries:
        raise ValueError("Pinned base has no eligible candidate files.")
    if len(entries) > config.max_candidate_files:
        raise ValueError("Candidate file count exceeds the approved snapshot cap.")
    if sum(size for _, _, size in entries) > config.max_snapshot_bytes:
        raise ValueError("Candidate bytes exceed the approved snapshot cap.")
    remaining = deadline - time.perf_counter()
    if remaining <= 0:
        raise TimeoutError("Total budget expired before reading source blobs.")
    blobs = io.BytesIO(
        _git(
            repo,
            min(config.git_timeout_seconds, remaining),
            deadline,
            "cat-file",
            "--batch",
            data="".join(f"{oid}\n" for _, oid, _ in entries).encode("ascii"),
        )
    )
    manifest: list[SnapshotEntry] = []
    for path, oid, expected_size in entries:
        if time.perf_counter() >= deadline:
            raise TimeoutError("Total budget expired during source materialization.")
        header = blobs.readline().split()
        if header != [oid.encode("ascii"), b"blob", str(expected_size).encode()]:
            raise ValueError(f"Unexpected Git blob header for {path}")
        content = blobs.read(expected_size)
        if len(content) != expected_size or blobs.read(1) != b"\n":
            raise ValueError(f"Truncated Git blob for {path}")
        digest = hashlib.sha1(
            b"blob " + str(expected_size).encode() + b"\0" + content
        ).hexdigest()
        if digest != oid:
            raise ValueError(f"Git blob fingerprint mismatch for {path}")
        target = destination.joinpath(*PurePosixPath(path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        manifest.append(
            SnapshotEntry(
                path=path,
                git_blob=oid,
                bytes=expected_size,
                sha256=hashlib.sha256(content).hexdigest(),
            )
        )
    return manifest


def make_localizer(name: StrategyName) -> RepositoryIssueLocalizer:
    factories: dict[str, Callable[[], LocalizationStrategy]] = {
        "filename": FilenameMatchingStrategy,
        "tfidf": TfIdfContentStrategy,
        "ast": AstMatchingStrategy,
        "graph_memory": lambda: GraphMemoryRelationshipStrategy(
            persist_semantic_index=False
        ),
    }
    names = list(factories) if name == "hybrid" else [name]
    selected = [factories[strategy]() for strategy in names]
    return RepositoryIssueLocalizer(strategies=selected)


def _strategy_worker(
    connection: Connection,
    name: StrategyName,
    snapshot: Path,
    query: str,
    candidates: list[str],
) -> None:
    started = time.perf_counter()
    localizer = make_localizer(name)
    construction = time.perf_counter() - started
    try:
        for invocation in ("first", "same_instance_repeat"):
            started = time.perf_counter()
            result = localizer.localize(snapshot, query, candidates)
            elapsed = time.perf_counter() - started
            ranked = [RankedFile.model_validate(row) for row in result.details]
            connection.send(
                {
                    "strategy": name,
                    "invocation": invocation,
                    "status": "completed",
                    "elapsed_seconds": elapsed,
                    "construction_seconds": construction
                    if invocation == "first"
                    else 0.0,
                    "ranked_files": [
                        row.model_dump() for row in ranked if row.score > 0
                    ],
                }
            )
            if invocation == "first" and connection.recv() != "repeat":
                raise ValueError("Worker received an invalid repeat instruction.")
    finally:
        connection.close()


def measure_strategy(
    name: StrategyName,
    snapshot: Path,
    query: str,
    candidates: list[str],
    timeout: float,
    deadline: float,
) -> list[Observation]:
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=True)
    process = context.Process(
        target=_strategy_worker, args=(sender, name, snapshot, query, candidates)
    )
    observations: list[Observation] = []
    try:
        if time.perf_counter() >= deadline:
            return [
                Observation(
                    strategy=name,
                    invocation=invocation,
                    status="not_started",
                    error="Total execution budget exhausted.",
                )
                for invocation in ("first", "same_instance_repeat")
            ]
        process.start()
        sender.close()
        for invocation in ("first", "same_instance_repeat"):
            remaining = deadline - time.perf_counter()
            if remaining <= 0 or not receiver.poll(min(timeout, remaining)):
                observations.append(
                    Observation(
                        strategy=name,
                        invocation=invocation,
                        status="timed_out",
                        error="Strategy or total execution budget exhausted.",
                    )
                )
                break
            try:
                observation = Observation.model_validate(receiver.recv())
            except EOFError:
                process.join(timeout=1)
                observations.append(
                    Observation(
                        strategy=name,
                        invocation=invocation,
                        status="error",
                        error=f"Worker exited without a result (exit code {process.exitcode}).",
                    )
                )
                break
            if observation.strategy != name or observation.invocation != invocation:
                raise ValueError(
                    "Worker result does not match the scheduled invocation."
                )
            observations.append(observation)
            if invocation == "first":
                receiver.send("repeat")
    finally:
        sender.close()
        if process.pid is not None:
            if (
                any(row.status == "timed_out" for row in observations)
                and process.is_alive()
            ):
                process.terminate()
            process.join(timeout=1)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
            process.close()
        receiver.close()
    if len(observations) == 1:
        observations.append(
            Observation(
                strategy=name,
                invocation="same_instance_repeat",
                status="not_started",
                error="First invocation did not complete.",
            )
        )
    for observation in observations:
        if observation.status != "completed":
            logger.error("%s/%s: %s", name, observation.invocation, observation.error)
    return observations


def pack_context(
    snapshot: Path,
    ranking: list[RankedFile],
    budget: int,
    per_file_bytes: int,
    max_files: int,
    deadline: float | None = None,
) -> dict[str, object]:
    context = bytearray()
    files: list[dict[str, object]] = []
    for hit in ranking[:max_files]:
        if deadline is not None and time.perf_counter() >= deadline:
            raise TimeoutError("Total budget expired during context packing.")
        header = f"\n### {hit.path}\n".encode("utf-8")
        available = min(per_file_bytes, budget - len(context) - len(header))
        if available <= 0:
            break
        raw = snapshot.joinpath(*PurePosixPath(hit.path).parts).read_bytes()
        raw.decode("utf-8")
        prefix = raw[:available]
        try:
            prefix.decode("utf-8")
        except UnicodeDecodeError as error:
            if error.reason != "unexpected end of data" or error.end != len(prefix):
                raise
            prefix = prefix[: error.start]
        if not prefix:
            break
        context.extend(header)
        context.extend(prefix)
        files.append(
            {
                "path": hit.path,
                "full_file_bytes": len(raw),
                "included_source_bytes": len(prefix),
                "truncated": len(prefix) < len(raw),
            }
        )
    return {
        "budget_bytes": budget,
        "code_context_bytes": len(context),
        "code_context_sha256": hashlib.sha256(context).hexdigest(),
        "files": files,
    }


def run_pilot(config_path: Path) -> Path:
    started = time.perf_counter()
    config_path = config_path.resolve()
    raw_config = config_path.read_bytes()
    config = PilotConfig.model_validate(yaml.safe_load(raw_config))
    deadline = started + config.total_timeout_seconds
    binding = SubjectBinding.model_validate(
        yaml.safe_load(
            resolve_reference(config_path, config.source_task_config).read_bytes()
        )
    )
    source_path = resolve_reference(config_path, config.source_report)
    source_raw = source_path.read_bytes()
    issue = json.loads(source_raw)["issue"]
    if issue["title"] != config.query or issue["url"] != config.issue_url:
        raise ValueError(
            "Configured query does not match the archived issue title/URL."
        )
    if binding.issue_url != config.issue_url:
        raise ValueError("Task binding does not match the pilot issue.")
    if binding.base_commit is not None and binding.base_commit != config.base_commit:
        raise ValueError("Qualified task base differs from the instrumentation base.")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = resolve_reference(config_path, config.artifact_root) / run_id
    output.mkdir(parents=True, exist_ok=False)
    (output / "config.yaml").write_bytes(raw_config)
    runner_raw = Path(__file__).read_bytes()
    (output / "runner-source.py").write_bytes(runner_raw)
    report: dict[str, object] = {
        "schema_version": 1,
        "pilot_id": config.pilot_id,
        "run_id": run_id,
        "purpose": config.purpose,
        "scientific_status": "unqualified",
        "accuracy_status": "blocked_no_independent_reference",
        "planning_status": "blocked_by_design_no_available_qualified_local_model",
        "model_calls": 0,
        "downloads": 0,
        "query": config.query,
        "query_evidence": config.query_evidence,
        "issue_url": config.issue_url,
        "base_commit": config.base_commit,
        "repo_path": config.repo_path,
        "source_task_binding": binding.model_dump(),
        "config_sha256": hashlib.sha256(raw_config).hexdigest(),
        "source_report_sha256": hashlib.sha256(source_raw).hexdigest(),
        "runner_sha256": hashlib.sha256(runner_raw).hexdigest(),
        "python_version": sys.version,
        "instrument_git_commit": _git(
            Path(__file__).resolve().parents[2],
            config.git_timeout_seconds,
            deadline,
            "rev-parse",
            "HEAD",
        )
        .decode("ascii")
        .strip(),
        "strategy_weights": RepositoryIssueLocalizer.DEFAULT_STRATEGY_WEIGHTS,
        "relative_score_threshold": RepositoryIssueLocalizer.DEFAULT_MIN_RELATIVE_SCORE,
        "execution_status": "running",
        "versions": {
            name: version(name)
            for name in ("pydantic", "PyYAML", "tree-sitter", "tree-sitter-c-sharp")
        },
    }
    measurements: list[dict[str, object]] = []
    report["measurements"] = measurements
    result_path = output / "results.json"
    try:
        with tempfile.TemporaryDirectory(prefix="trace-p1-") as temporary:
            snapshot = Path(temporary)
            snapshot_started = time.perf_counter()
            manifest = materialize_snapshot(config, snapshot, deadline)
            report["snapshot_seconds"] = time.perf_counter() - snapshot_started
            report["candidate_count"] = len(manifest)
            report["candidate_bytes"] = sum(entry.bytes for entry in manifest)
            manifest_raw = json.dumps(
                [entry.model_dump() for entry in manifest], indent=2
            ).encode("utf-8")
            (output / "snapshot-manifest.json").write_bytes(manifest_raw)
            report["snapshot_manifest_sha256"] = hashlib.sha256(
                manifest_raw
            ).hexdigest()
            candidates = [entry.path for entry in manifest]
            order = list(config.strategies)
            random.Random(config.order_seed).shuffle(order)
            report["strategy_order"] = order
            for name in order:
                observations = measure_strategy(
                    name,
                    snapshot,
                    config.query,
                    candidates,
                    config.strategy_timeout_seconds,
                    deadline,
                )
                rows = [observation.model_dump() for observation in observations]
                measurements.extend(rows)
                for observation, row in zip(observations, rows, strict=True):
                    if observation.status == "completed":
                        packing_started = time.perf_counter()
                        row["contexts"] = [
                            pack_context(
                                snapshot,
                                observation.ranked_files,
                                budget,
                                config.per_file_context_bytes,
                                config.max_context_files,
                                deadline=deadline,
                            )
                            for budget in config.context_budgets_bytes
                        ]
                        row["context_packing_seconds"] = (
                            time.perf_counter() - packing_started
                        )
                    logger.info(
                        "%s/%s: %s; localization seconds=%s",
                        name,
                        observation.invocation,
                        observation.status,
                        observation.elapsed_seconds,
                    )
        report["execution_status"] = (
            "completed_instrumentation_only"
            if all(row["status"] == "completed" for row in measurements)
            else "incomplete"
        )
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
        report["execution_status"] = "error"
        report["error"] = str(error)
        raise
    finally:
        if report["execution_status"] == "running":
            report["execution_status"] = "error"
            report["error"] = "Runner did not complete; inspect the console traceback."
        report["total_seconds"] = time.perf_counter() - started
        result_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        with (output / "timings.csv").open("w", newline="", encoding="utf-8") as handle:
            columns = [
                "strategy",
                "invocation",
                "status",
                "elapsed_seconds",
                "construction_seconds",
                "context_packing_seconds",
            ]
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(measurements)
    if report["execution_status"] != "completed_instrumentation_only":
        raise RuntimeError(f"Pilot incomplete; inspect {result_path}")
    return result_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    print(run_pilot(args.config))


if __name__ == "__main__":
    main()
