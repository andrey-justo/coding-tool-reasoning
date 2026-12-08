from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from src.models.structural_metrics import AnalyzedFile, MetricModel, NonEmpty


class DependencyUnit(MetricModel):
    unit_id: NonEmpty
    kind: Literal["function", "method", "callable", "file", "module"]
    path: NonEmpty
    module_id: NonEmpty | None = None


class DependencyLink(MetricModel):
    source: NonEmpty
    target: NonEmpty


class DependencyGap(MetricModel):
    reason: NonEmpty
    source: NonEmpty | None = None
    path: NonEmpty | None = None
    target: NonEmpty | None = None


class SharedResource(MetricModel):
    resource_id: NonEmpty
    users: list[NonEmpty] = Field(min_length=1)


class DependencyGraph(MetricModel):
    version: Literal["dependency-graph-v1"] = "dependency-graph-v1"
    language: NonEmpty
    instrument: NonEmpty
    instrument_version: NonEmpty
    configuration_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    identity_strategy: NonEmpty
    module_definition_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    dependency_basis: Literal["semantic", "declared"]
    unit_kind: Literal["callable", "file", "module"]
    source_role: Literal["production", "test", "auxiliary", "all_sources"]
    measurement_extent: Literal["selected_files", "whole_project"]
    files: list[AnalyzedFile]
    analyzed_files: list[NonEmpty]
    units: list[DependencyUnit]
    dependencies: list[DependencyLink]
    coverage: Literal["complete", "incomplete", "unavailable"]
    gaps: list[DependencyGap] = Field(default_factory=list)
    shared_resources: list[SharedResource] | None = None

    @model_validator(mode="after")
    def consistent_inventory(self) -> DependencyGraph:
        files = [file.path for file in self.files]
        ids = [unit.unit_id for unit in self.units]
        paths, identities = set(files), set(ids)
        if len(files) != len(paths) or len(ids) != len(identities):
            raise ValueError("Graph source paths and unit identities must be unique.")
        if len(self.analyzed_files) != len(set(self.analyzed_files)):
            raise ValueError("Analyzed graph paths must be unique.")
        if not set(self.analyzed_files) <= paths:
            raise ValueError(
                "Analyzed graph paths must belong to the source inventory."
            )
        if self.coverage == "complete" and (
            self.gaps or set(self.analyzed_files) != paths
        ):
            raise ValueError(
                "Complete graph coverage requires every file and no unresolved gaps."
            )
        if self.coverage != "complete" and not self.gaps:
            raise ValueError(
                "Incomplete graph coverage requires an explicit explanation."
            )
        kinds = (
            {"function", "method", "callable"}
            if self.unit_kind == "callable"
            else {self.unit_kind}
        )
        if any(unit.kind not in kinds or unit.path not in paths for unit in self.units):
            raise ValueError(
                "Graph units must match the declared granularity and source inventory."
            )
        if (
            self.unit_kind == "file"
            and self.coverage == "complete"
            and (len(self.units) != len(files) or {u.path for u in self.units} != paths)
        ):
            raise ValueError(
                "Complete file graphs require exactly one unit per source file."
            )
        links = [(link.source, link.target) for link in self.dependencies]
        if len(links) != len(set(links)):
            raise ValueError(
                "Count unique dependency relationships, not duplicate call sites."
            )
        if any(
            source not in identities or target not in identities
            for source, target in links
        ):
            raise ValueError(
                "Dependency endpoints must be retained units; unresolved targets are gaps."
            )
        for gap in self.gaps:
            if gap.source is not None and gap.source not in identities:
                raise ValueError("A dependency gap refers to an unknown source unit.")
            if gap.path is not None and gap.path not in paths:
                raise ValueError("A dependency gap refers to an unknown source file.")
        resources = self.shared_resources or []
        if len({resource.resource_id for resource in resources}) != len(resources):
            raise ValueError("Shared resource identities must be unique.")
        for resource in resources:
            if (
                len(resource.users) != len(set(resource.users))
                or not set(resource.users) <= identities
            ):
                raise ValueError("Shared resource users must be unique retained units.")
        return self


class BoundaryPolicy(MetricModel):
    policy_id: NonEmpty
    rationale: NonEmpty
    allowed_dependencies: list[DependencyLink]

    @model_validator(mode="after")
    def unique_rules(self) -> BoundaryPolicy:
        keys = [(link.source, link.target) for link in self.allowed_dependencies]
        if len(keys) != len(set(keys)):
            raise ValueError("Allowed module dependency rules must be unique.")
        return self


class DependencyMetricInput(MetricModel):
    before: DependencyGraph
    after: DependencyGraph
    boundary_policy: BoundaryPolicy | None = None


class ModuleConnectivity(MetricModel):
    unit_count: int
    component_count: int
    extra_disconnected_groups: int


class DependencyMetricSnapshot(MetricModel):
    graph_sha256: str
    metrics: dict[str, int | float | None]
    unavailable: dict[str, str]
    affected_units: dict[str, int] | None
    module_connectivity: dict[str, ModuleConnectivity] | None
    module_cycles: list[list[str]] | None
    boundary_violations: list[DependencyLink] | None


class DependencyMetricComparison(MetricModel):
    version: Literal["dependency-metrics-v1"] = "dependency-metrics-v1"
    unit_kind: Literal["callable", "file", "module"]
    dependency_basis: Literal["semantic", "declared"]
    source_role: str
    measurement_extent: str
    before: DependencyMetricSnapshot
    after: DependencyMetricSnapshot
    delta: dict[str, int | float | None]
    retained_units: list[str] | None
    added_units: list[str] | None
    removed_units: list[str] | None
    retained_affected_pairs_before: int | None
    retained_affected_pairs_after: int | None
    retained_exposure_changes: dict[str, int] | None
    introduced_boundary_violations: list[DependencyLink] | None
    resolved_boundary_violations: list[DependencyLink] | None
    evidence: DependencyMetricInput
    m1_status: Literal["unqualified_candidate_dimensions"] = (
        "unqualified_candidate_dimensions"
    )
