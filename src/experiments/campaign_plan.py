from __future__ import annotations

import hashlib
import random
import re
import subprocess
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import Field

from src.evaluation.metrics.structural import canonical_hash
from src.evaluation.structural_analysis import StructuralAnalysisConfig
from src.experiments.repository_prepare import validate_worktree
from src.models.study_campaign import (
    CampaignConfig,
    CampaignExecution,
    PlanningMode,
    StudyCampaign,
    StudyModel,
    StudyModelProfile,
    SubjectBinding,
)
from src.models.swe_config import SweMcpConfig

WORKSPACE = Path(__file__).resolve().parents[2]
_ISSUE = re.compile(r"https://github\.com/([^/]+)/([^/]+)/issues/([1-9][0-9]*)/?$")


class CampaignJob(StudyModel):
    id: str
    slot: str
    repetition: int
    variant: str
    condition: str
    worker: str
    planning_mode: PlanningMode | None = None
    task_config: str
    block_key: str
    subject_id: str | None
    issue_url: str | None
    repo_path: str | None
    source_repo_path: str | None = None
    repository_url: str
    repository_branch: str | None = None
    repository_key: str | None = None
    base_commit: str | None
    structural_config: str | None
    prompt: str | None
    issue_context_cutoff: str | None
    blockers: list[str] = Field(default_factory=list)
    runtime: SweMcpConfig


class CampaignPlan(StudyModel):
    campaign: StudyCampaign
    manifest_path: str
    artifact_root: str
    ledger_path: str
    inputs: dict[str, str]
    input_trees: dict[str, list[str]] = Field(default_factory=dict)
    jobs: list[CampaignJob]
    plan_sha256: str = ""


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve(root: Path, value: str) -> Path:
    return (root / value.replace("\\", "/")).resolve()


def _tree_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    )


def _pin_tree(inputs: dict[str, str], root: Path) -> list[str]:
    if not root.is_dir():
        raise ValueError(f"Required runtime data directory does not exist: {root}")
    paths = _tree_files(root)
    for path in paths:
        inputs[str(path.resolve())] = file_hash(path)
    return [str(path.resolve()) for path in paths]


def build_campaign_plan(
    manifest: Path, *, model_alias: str | None = None
) -> CampaignPlan:
    manifest = manifest.resolve()
    configuration = CampaignConfig.model_validate(
        yaml.safe_load(manifest.read_text(encoding="utf-8"))
    )
    root = _resolve(manifest.parent, configuration.config_root)
    inputs = {str(manifest): file_hash(manifest)}

    def pin(value: str) -> Path:
        path = _resolve(root, value)
        inputs[str(path)] = file_hash(path)
        return path

    models = yaml.safe_load(
        pin(str(WORKSPACE / "available_models.yaml")).read_text(encoding="utf-8")
    )
    alias = model_alias if model_alias is not None else configuration.model.alias
    matches = [item for item in models if item["model_name"] == alias]
    if len(matches) != 1:
        raise ValueError("Model alias must match exactly one available-model entry.")
    profile = StudyModelProfile.model_validate(
        configuration.model.model_dump()
        | {"alias": alias, "provider": matches[0]["provider"]}
    )
    execution = CampaignExecution.model_validate(
        yaml.safe_load(pin(configuration.execution_config).read_text(encoding="utf-8"))
    )
    campaign = StudyCampaign.model_validate(
        configuration.model_dump()
        | {"model": profile.model_dump(), "execution": execution.model_dump()}
    )
    artifact_root = _resolve(root, campaign.output_dir)
    trees = {str(WORKSPACE / "src"): _pin_tree(inputs, WORKSPACE / "src")}
    tasks = []
    task_paths = set()
    anchors = set()
    for reference in campaign.subjects_registry:
        path = pin(reference)
        binding = SubjectBinding.model_validate(
            yaml.safe_load(path.read_text(encoding="utf-8"))
        )
        anchor = (
            binding.repository_url.removesuffix(".git").casefold(),
            binding.issue_url.rstrip("/").casefold() if binding.issue_url else None,
        )
        if path in task_paths or anchor in anchors:
            raise ValueError(
                "Duplicate tasks require explicit repetitions, not multiple references."
            )
        task_paths.add(path)
        anchors.add(anchor)
        runtime = SweMcpConfig.model_validate(
            yaml.safe_load(pin(binding.runtime_profile).read_text(encoding="utf-8"))
        )
        if runtime.semantic_index.neo4j_password:
            raise ValueError(
                "Campaign profiles must use credential environment references, not inline passwords."
            )
        if execution.repair is not None:
            runtime.execution = execution.repair.model_copy(deep=True)
        if execution.verification is not None:
            runtime.verification = execution.verification.model_copy(deep=True)
        for directory in (
            runtime.knowledge_base.ground_data_dir or "knowledge/data",
            runtime.knowledge_base.linked_data_dir or "knowledge/linked_data",
            runtime.concern_assets.templates_root_dir or "knowledge/template",
            "templates/utils",
        ):
            tree = _resolve(WORKSPACE, directory)
            if str(tree) not in trees:
                trees[str(tree)] = _pin_tree(inputs, tree)
        tasks.append((path, binding, runtime))

    jobs = []
    preparation_record = artifact_root / "repository-preparation.json"
    if campaign.repositories and preparation_record.is_file():
        pin(str(preparation_record))
    for index, (task_path, binding, runtime) in enumerate(tasks, 1):
        slot = f"task{index:02d}"
        common = []
        issue_url = binding.issue_url
        issue = _ISSUE.fullmatch(issue_url or "")
        repository_url = binding.repository_url.removesuffix(".git")
        owner, name = repository_url.rsplit("/", 2)[-2:]
        if not issue:
            common.append("Missing valid issue URL.")
        elif (issue[1], issue[2]) != (owner, name):
            raise ValueError("Issue URL conflicts with the configured repository.")
        base = binding.base_commit
        if not base:
            common.append("Missing pinned 40-character base commit.")
        repo = _resolve(root, binding.repo_path) if binding.repo_path else None
        source_repo = None
        repository_branch = None
        if campaign.repositories:
            source_repo = repo or (
                _resolve(root, campaign.repositories.root) / owner / name
            )
            repo = None
            if base:
                identity = canonical_hash([repository_url + ".git", base.lower()])[:16]
                repository_branch = f"study/{campaign.campaign_id}/{identity}"
                repo = (
                    _resolve(root, campaign.repositories.worktree_root)
                    / campaign.campaign_id
                    / identity
                )
            if not preparation_record.is_file():
                common.append(
                    "Repository preparation record is missing; run study prepare-repositories."
                )
        repository_key = str(repo) if repo else None
        if repo is None or not repo.is_dir():
            common.append("Local repository path is missing or unavailable.")
        elif base:
            result = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "-e", f"{base}^{{commit}}"],
                capture_output=True,
                check=False,
            )
            if result.returncode:
                common.append("Pinned commit is unavailable in the local repository.")
            else:
                if repository_branch and campaign.repositories is not None:
                    try:
                        validate_worktree(
                            repo,
                            base,
                            repository_branch,
                            campaign.repositories.git_timeout_seconds,
                        )
                    except (OSError, RuntimeError, ValueError) as error:
                        common.append(f"Invalid prepared repository worktree: {error}")
                git_directory = subprocess.check_output(
                    ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                    text=True,
                ).strip()
                repository_key = str((repo / git_directory).resolve())
        structural = None
        if not binding.structural_config:
            common.append("Missing pre-registered structural analyzer configuration.")
        else:
            try:
                structural = pin(binding.structural_config)
                analysis = StructuralAnalysisConfig.model_validate_json(
                    structural.read_text(encoding="utf-8")
                )
                for analyzer in analysis.analyzers:
                    if analyzer.enabled and analyzer.kind == "report":
                        for report in (analyzer.before_report, analyzer.after_report):
                            pin(str(_resolve(structural.parent, report)))
            except (OSError, ValueError) as error:
                common.append(f"Invalid structural analyzer configuration: {error}")
        if binding.issue_context_cutoff:
            cutoff = datetime.fromisoformat(
                binding.issue_context_cutoff.replace("Z", "+00:00")
            )
            if cutoff.tzinfo is None or cutoff.utcoffset() is None:
                raise ValueError("Issue context cutoff must include a timezone.")
        elif campaign.mode == "confirmatory" or any(
            condition.planning_mode is not None for condition in execution.conditions
        ):
            common.append(
                "Confirmatory or planning-ablation blocks require a historical evidence cutoff."
            )
        for repetition in range(1, execution.repetitions + 1):
            for variant in execution.variants:
                block = f"{slot}.r{repetition:02d}.{variant}"
                conditions = list(execution.conditions)
                seed = canonical_hash([execution.order_seed, block])
                random.Random(int(seed, 16)).shuffle(conditions)
                block_jobs = []
                for condition in conditions:
                    resolved_runtime = runtime.model_copy(deep=True)
                    if condition.strictness is not None:
                        resolved_runtime.judging.strictness = condition.strictness
                    blockers = list(common)
                    if variant != "original":
                        blockers.append(
                            "Non-original prompt variants are not supported by this campaign planner."
                        )
                    if condition.worker != "mcp_supervised":
                        blockers.append(
                            "Prompt-only issue execution is not implemented; the reproducibility scaffold is not a valid worker."
                        )
                    if condition.planning_mode is not None:
                        blockers.append(
                            f"Planning-ablation mode '{condition.planning_mode}' is not implemented or qualified."
                        )
                    block_jobs.append(
                        CampaignJob(
                            id=f"{campaign.campaign_id}.{block}.{condition.id}",
                            slot=slot,
                            repetition=repetition,
                            variant=variant,
                            condition=condition.id,
                            worker=condition.worker,
                            planning_mode=condition.planning_mode,
                            task_config=str(task_path),
                            block_key=block,
                            subject_id=binding.subject_id,
                            issue_url=issue_url,
                            repo_path=str(repo) if repo else None,
                            source_repo_path=str(source_repo) if source_repo else None,
                            repository_url=repository_url + ".git",
                            repository_branch=repository_branch,
                            repository_key=repository_key,
                            base_commit=base,
                            structural_config=str(structural) if structural else None,
                            prompt=None,
                            issue_context_cutoff=binding.issue_context_cutoff,
                            blockers=blockers,
                            runtime=resolved_runtime,
                        )
                    )
                if execution.require_complete_blocks and any(
                    job.blockers for job in block_jobs
                ):
                    for job in block_jobs:
                        if not job.blockers:
                            job.blockers.append(
                                "A matched condition in this block is blocked."
                            )
                jobs.extend(block_jobs)
    plan = CampaignPlan(
        campaign=campaign,
        manifest_path=str(manifest),
        artifact_root=str(artifact_root),
        ledger_path=str(artifact_root / "ledger.sqlite"),
        inputs=inputs,
        input_trees=trees,
        jobs=jobs,
    )
    plan.plan_sha256 = canonical_hash(
        plan.model_dump(mode="json", exclude={"plan_sha256"})
    )
    return plan


def verify_plan_inputs(plan: CampaignPlan) -> None:
    expected = canonical_hash(plan.model_dump(mode="json", exclude={"plan_sha256"}))
    if expected != plan.plan_sha256:
        raise ValueError("Frozen plan content does not match its SHA-256.")
    for directory, files in plan.input_trees.items():
        if [str(path.resolve()) for path in _tree_files(Path(directory))] != files:
            raise ValueError(
                f"Frozen runtime directory membership changed: {directory}"
            )
    for filename, digest in plan.inputs.items():
        path = Path(filename)
        if not path.is_file() or file_hash(path) != digest:
            raise ValueError(f"Frozen campaign input changed or is missing: {filename}")
