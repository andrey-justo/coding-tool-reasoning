from __future__ import annotations

from collections import Counter

from src.evaluation.metrics.structural import canonical_hash
from src.models.dependency_metrics import (
    BoundaryPolicy,
    DependencyGraph,
    DependencyLink,
    DependencyMetricComparison,
    DependencyMetricInput,
    DependencyMetricSnapshot,
    ModuleConnectivity,
)

_METRICS = (
    "unit_count",
    "dependency_count",
    "affected_pairs",
    "mean_affected_units",
    "max_affected_units",
    "affected_pair_fraction",
    "cross_module_dependencies",
    "cyclic_modules",
    "extra_disconnected_groups",
    "boundary_violations",
)


def _components(adjacency: dict[str, set[str]]) -> tuple[list[list[str]], list[int]]:
    reverse = {node: set() for node in adjacency}
    for node, targets in adjacency.items():
        for target in targets:
            reverse[target].add(node)
    seen, finish = set(), []
    for root in sorted(adjacency):
        if root in seen:
            continue
        stack = [(root, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                finish.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend(
                    (target, False)
                    for target in sorted(adjacency[node], reverse=True)
                    if target not in seen
                )
    components, seen = [], set()
    for root in reversed(finish):
        if root in seen:
            continue
        members, stack = [], [root]
        seen.add(root)
        while stack:
            node = stack.pop()
            members.append(node)
            for target in reverse[node] - seen:
                seen.add(target)
                stack.append(target)
        components.append(sorted(members))
    return components, [len(component) for component in components]


def _exposure(adjacency: dict[str, set[str]]) -> dict[str, int]:
    components, sizes = _components(adjacency)
    owner = {node: index for index, group in enumerate(components) for node in group}
    # Components are topologically ordered; changes propagate back to dependents.
    visibility = [0] * len(components)
    offsets, offset = [], 0
    for size in sizes:
        offsets.append(offset)
        offset += size
    for index, group in enumerate(components):
        visibility[index] |= ((1 << sizes[index]) - 1) << offsets[index]
        for node in group:
            for dependency in adjacency[node]:
                target = owner[dependency]
                if target != index:
                    visibility[target] |= visibility[index]
    return {node: visibility[owner[node]].bit_count() - 1 for node in adjacency}


def _connectivity(
    graph: DependencyGraph,
    adjacency: dict[str, set[str]],
) -> dict[str, ModuleConnectivity]:
    undirected = {node: set() for node in adjacency}
    modules = {unit.unit_id: unit.module_id for unit in graph.units}
    for node, targets in adjacency.items():
        for target in targets:
            if modules[node] == modules[target]:
                undirected[node].add(target)
                undirected[target].add(node)
    for resource in graph.shared_resources or []:
        by_module: dict[str | None, list[str]] = {}
        for user in resource.users:
            by_module.setdefault(modules[user], []).append(user)
        for members in by_module.values():
            for user in members[1:]:
                undirected[members[0]].add(user)
                undirected[user].add(members[0])
    remaining = set(adjacency)
    counts: dict[str, int] = {}
    for root in sorted(adjacency):
        if root not in remaining:
            continue
        module = modules[root]
        if module is None:
            raise ValueError("Module connectivity requires complete membership.")
        counts[module] = counts.get(module, 0) + 1
        stack = [root]
        remaining.remove(root)
        while stack:
            node = stack.pop()
            for neighbor in undirected[node] & remaining:
                remaining.remove(neighbor)
                stack.append(neighbor)
    sizes = Counter(modules.values())
    return {
        module: ModuleConnectivity(
            unit_count=sizes[module],
            component_count=count,
            extra_disconnected_groups=count - 1,
        )
        for module, count in sorted(counts.items())
    }


def measure_dependency_graph(
    graph: DependencyGraph,
    policy: BoundaryPolicy | None = None,
) -> DependencyMetricSnapshot:
    metrics: dict[str, int | float | None] = dict.fromkeys(_METRICS)
    unavailable: dict[str, str] = {}
    result = DependencyMetricSnapshot(
        graph_sha256=canonical_hash(graph.model_dump(mode="json")),
        metrics=metrics,
        unavailable=unavailable,
        affected_units=None,
        module_connectivity=None,
        module_cycles=None,
        boundary_violations=None,
    )
    if graph.coverage != "complete":
        reason = "; ".join(gap.reason for gap in graph.gaps)
        result.unavailable = dict.fromkeys(_METRICS, reason)
        return result
    adjacency = {unit.unit_id: set() for unit in graph.units}
    for link in graph.dependencies:
        adjacency[link.source].add(link.target)
    exposure = _exposure(adjacency)
    count = len(adjacency)
    pairs = sum(exposure.values())
    result.affected_units = exposure
    result.metrics.update(
        {
            "unit_count": count,
            "dependency_count": sum(
                len(targets - {node}) for node, targets in adjacency.items()
            ),
            "affected_pairs": pairs,
            "mean_affected_units": pairs / count if count else None,
            "max_affected_units": max(exposure.values()) if count else None,
            "affected_pair_fraction": pairs / (count * (count - 1))
            if count > 1
            else None,
        }
    )
    for name in ("mean_affected_units", "max_affected_units", "affected_pair_fraction"):
        if result.metrics[name] is None:
            result.unavailable[name] = "Insufficient units for this statistic."
    modules = {unit.unit_id: unit.module_id for unit in graph.units}
    if any(module is None for module in modules.values()):
        for name in (
            "cross_module_dependencies",
            "cyclic_modules",
            "extra_disconnected_groups",
            "boundary_violations",
        ):
            result.unavailable[name] = "Module membership is incomplete."
        return result
    module_adjacency = {
        module: set() for module in modules.values() if module is not None
    }
    cross = []
    for link in graph.dependencies:
        source, target = modules[link.source], modules[link.target]
        if source != target:
            if source is None or target is None:
                raise ValueError(
                    "Cross-module dependencies require complete membership."
                )
            module_adjacency[source].add(target)
            cross.append(link)
    cycle_graph = adjacency if graph.unit_kind == "module" else module_adjacency
    components, _ = _components(cycle_graph)
    result.module_cycles = sorted(
        group
        for group in components
        if len(group) > 1 or group[0] in cycle_graph[group[0]]
    )
    result.metrics["cyclic_modules"] = sum(len(group) for group in result.module_cycles)
    result.metrics["cross_module_dependencies"] = len(cross)
    if graph.unit_kind == "module":
        result.unavailable["extra_disconnected_groups"] = (
            "Module graphs do not contain finer-grained cohesion evidence."
        )
    elif graph.shared_resources is None:
        result.unavailable["extra_disconnected_groups"] = (
            "Shared-resource evidence was not supplied."
        )
    else:
        result.module_connectivity = _connectivity(graph, adjacency)
        result.metrics["extra_disconnected_groups"] = sum(
            item.extra_disconnected_groups
            for item in result.module_connectivity.values()
        )
    if policy is None:
        result.unavailable["boundary_violations"] = (
            "No independently specified allowed-dependency policy."
        )
    else:
        allowed = {(link.source, link.target) for link in policy.allowed_dependencies}
        result.boundary_violations = sorted(
            (
                link
                for link in cross
                if (modules[link.source], modules[link.target]) not in allowed
            ),
            key=lambda link: (link.source, link.target),
        )
        result.metrics["boundary_violations"] = len(result.boundary_violations)
    return result


def compare_dependency_metrics(
    inputs: DependencyMetricInput,
) -> DependencyMetricComparison:
    for field in (
        "version",
        "language",
        "instrument",
        "instrument_version",
        "configuration_sha256",
        "identity_strategy",
        "module_definition_sha256",
        "dependency_basis",
        "unit_kind",
        "source_role",
        "measurement_extent",
    ):
        if getattr(inputs.before, field) != getattr(inputs.after, field):
            raise ValueError(f"Incomparable dependency graphs: {field} changed.")
    a_files = {file.path: file for file in inputs.before.files}
    b_files = {file.path: file for file in inputs.after.files}
    for path in a_files.keys() & b_files.keys():
        if (
            a_files[path].sha256 == b_files[path].sha256
            and a_files[path].loc != b_files[path].loc
        ):
            raise ValueError(
                "Unchanged source files cannot have different recorded LOC."
            )
    if (
        inputs.before.coverage == inputs.after.coverage == "complete"
        and a_files == b_files
    ):
        a_units = {unit.unit_id: unit for unit in inputs.before.units}
        b_units = {unit.unit_id: unit for unit in inputs.after.units}
        a_links = {(link.source, link.target) for link in inputs.before.dependencies}
        b_links = {(link.source, link.target) for link in inputs.after.dependencies}
        a_resources, b_resources = (
            inputs.before.shared_resources,
            inputs.after.shared_resources,
        )
        resources_changed = (
            a_resources is not None
            and b_resources is not None
            and {resource.resource_id: set(resource.users) for resource in a_resources}
            != {resource.resource_id: set(resource.users) for resource in b_resources}
        )
        if a_units != b_units or a_links != b_links or resources_changed:
            raise ValueError(
                "Unchanged source inventory produced different dependency evidence."
            )
    before = measure_dependency_graph(inputs.before, inputs.boundary_policy)
    after = measure_dependency_graph(inputs.after, inputs.boundary_policy)
    retained = added = removed = None
    exposure_changes = None
    retained_before = retained_after = None
    if before.affected_units is not None and after.affected_units is not None:
        a, b = set(before.affected_units), set(after.affected_units)
        retained, added, removed = sorted(a & b), sorted(b - a), sorted(a - b)
        exposure_changes = {
            node: after.affected_units[node] - before.affected_units[node]
            for node in retained
        }
        retained_before = sum(before.affected_units[node] for node in retained)
        retained_after = sum(after.affected_units[node] for node in retained)
    introduced = resolved = None
    if before.boundary_violations is not None and after.boundary_violations is not None:
        a = {(link.source, link.target) for link in before.boundary_violations}
        b = {(link.source, link.target) for link in after.boundary_violations}
        introduced = [
            DependencyLink(source=source, target=target)
            for source, target in sorted(b - a)
        ]
        resolved = [
            DependencyLink(source=source, target=target)
            for source, target in sorted(a - b)
        ]
    return DependencyMetricComparison(
        unit_kind=inputs.before.unit_kind,
        dependency_basis=inputs.before.dependency_basis,
        source_role=inputs.before.source_role,
        measurement_extent=inputs.before.measurement_extent,
        before=before,
        after=after,
        delta={
            name: None
            if before.metrics[name] is None or after.metrics[name] is None
            else after.metrics[name] - before.metrics[name]
            for name in _METRICS
        },
        retained_units=retained,
        added_units=added,
        removed_units=removed,
        retained_affected_pairs_before=retained_before,
        retained_affected_pairs_after=retained_after,
        retained_exposure_changes=exposure_changes,
        introduced_boundary_violations=introduced,
        resolved_boundary_violations=resolved,
        evidence=inputs,
    )
