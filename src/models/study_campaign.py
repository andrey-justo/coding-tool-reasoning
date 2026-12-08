from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.models.swe_config import ToolExecutionConfig, VerificationConfig

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")]
PlanningMode = Literal["none", "generic", "grounded"]
NonemptyPath = Annotated[str, Field(min_length=1)]


class StudyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ModelSelection(StudyModel):
    alias: str = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    seed: int | None = None


class StudyModelProfile(ModelSelection):
    provider: Literal["CopilotSDK", "AzureResponses", "LocalAI"]

    @model_validator(mode="after")
    def supported_controls(self) -> StudyModelProfile:
        if self.provider == "CopilotSDK" and (
            self.temperature is not None or self.seed is not None
        ):
            raise ValueError(
                "CopilotSDK does not support controlled temperature or seed."
            )
        return self


class SubjectBinding(StudyModel):
    subject_id: str | None = None
    repository_url: str = Field(
        pattern=r"^https://github\.com/[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$"
    )
    runtime_profile: NonemptyPath
    issue_url: str | None = None
    base_commit: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{40}$")
    repo_path: str | None = None
    structural_config: str | None = None
    issue_context_cutoff: str | None = None


class StudyCondition(StudyModel):
    id: Identifier
    worker: Literal["mcp_supervised", "baseline_prompt_only"]
    planning_mode: PlanningMode | None = None
    strictness: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def meaningful_strictness(self) -> StudyCondition:
        if self.worker == "baseline_prompt_only" and self.strictness is not None:
            raise ValueError("Supervisor strictness is not a baseline parameter.")
        if self.planning_mode is not None and self.worker != "mcp_supervised":
            raise ValueError("Planning ablation requires the MCP issue worker.")
        return self


class RepositoryPreparationConfig(StudyModel):
    root: NonemptyPath
    worktree_root: NonemptyPath
    git_timeout_seconds: int = Field(default=900, ge=1, le=7200)


class CampaignExecution(StudyModel):
    conditions: list[StudyCondition] = Field(min_length=1)
    repetitions: int = Field(default=1, ge=1)
    variants: list[Identifier] = Field(
        default_factory=lambda: ["original"], min_length=1
    )
    order_seed: int = 20261110
    max_parallel_trials: int = Field(default=1, ge=1, le=8)
    max_attempts_per_trial: int = Field(default=2, ge=1, le=10)
    trial_timeout_seconds: int = Field(default=7200, ge=1)
    verification_timeout_seconds: int = Field(default=2400, ge=1)
    require_complete_blocks: bool = True
    repair: ToolExecutionConfig | None = None
    verification: VerificationConfig | None = None
    repositories: RepositoryPreparationConfig | None = None

    @model_validator(mode="after")
    def distinct_conditions(self) -> CampaignExecution:
        ids = [condition.id for condition in self.conditions]
        if len(ids) != len(set(ids)):
            raise ValueError("Condition IDs must be unique.")
        modes = [condition.planning_mode for condition in self.conditions]
        if any(mode is not None for mode in modes) and (
            None in modes or len(modes) != len(set(modes))
        ):
            raise ValueError(
                "Planning ablation requires distinct explicit modes for every condition."
            )
        if len(self.variants) != len(set(self.variants)):
            raise ValueError("Prompt variant IDs must be unique.")
        return self


class CampaignConfig(StudyModel):
    schema_version: Literal[2] = 2
    campaign_id: Identifier
    mode: Literal["exploratory", "confirmatory"] = "exploratory"
    config_root: str = "."
    subjects_registry: list[NonemptyPath] = Field(min_length=1)
    execution_config: NonemptyPath
    output_dir: NonemptyPath
    model: ModelSelection


class StudyCampaign(CampaignConfig):
    """Resolved inputs frozen in the ledger, not the authored manifest schema."""

    model: StudyModelProfile
    execution: CampaignExecution

    @property
    def repositories(self) -> RepositoryPreparationConfig | None:
        return self.execution.repositories

    @model_validator(mode="after")
    def supported_confirmation(self) -> StudyCampaign:
        if self.mode == "confirmatory" and self.model.provider == "CopilotSDK":
            raise ValueError(
                "The current confirmatory protocol requires controls not supported by CopilotSDK."
            )
        if self.mode == "confirmatory" and (
            self.model.seed is None or self.model.temperature is None
        ):
            raise ValueError(
                "Confirmatory campaigns require explicitly registered sampling controls."
            )
        return self
