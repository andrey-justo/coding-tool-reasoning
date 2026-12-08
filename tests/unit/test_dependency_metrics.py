from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError

from src.evaluation.metrics.dependencies import (
    compare_dependency_metrics,
    measure_dependency_graph,
)
from src.experiments.dependency_metrics import analyze_graph_file
from src.models.dependency_metrics import (
    BoundaryPolicy,
    DependencyGraph,
    DependencyMetricInput,
)


def graph(
    units=("entry", "worker", "state"),
    links=(("entry", "worker"), ("worker", "state")),
    *,
    language="c",
    kind="function",
    modules=None,
    resources=(),
    coverage="complete",
    gaps=(),
):
    paths = (
        list(units)
        if kind == "file"
        else ["fixture.c" if language == "c" else "Fixture.cs"]
    )
    text = "// explicit graph fixture: " + repr((units, links, modules, resources))
    return DependencyGraph.model_validate(
        {
            "language": language,
            "instrument": "explicit-test-graph",
            "instrument_version": "1",
            "configuration_sha256": "1" * 64,
            "identity_strategy": "fixture-stable-unit-id",
            "module_definition_sha256": "2" * 64,
            "dependency_basis": "semantic",
            "unit_kind": "file" if kind == "file" else "callable",
            "source_role": "production",
            "measurement_extent": "whole_project",
            "files": [
                {
                    "path": path,
                    "sha256": hashlib.sha256(text.encode()).hexdigest(),
                    "loc": 1,
                }
                for path in paths
            ],
            "analyzed_files": paths,
            "units": [
                {
                    "unit_id": unit,
                    "kind": kind,
                    "path": unit if kind == "file" else paths[0],
                    "module_id": modules.get(unit) if modules is not None else "module",
                }
                for unit in units
            ],
            "dependencies": [
                {"source": source, "target": target} for source, target in links
            ],
            "coverage": coverage,
            "gaps": list(gaps),
            "shared_resources": None if resources is None else list(resources),
        }
    )


@pytest.mark.parametrize(
    ("language", "kind"), [("c", "function"), ("csharp", "method")]
)
def test_change_exposure_counts_dependents_not_dependencies(language, kind):
    measured = measure_dependency_graph(graph(language=language, kind=kind))
    assert measured.affected_units == {"entry": 0, "worker": 1, "state": 2}
    assert measured.metrics["affected_pairs"] == 3
    assert measured.metrics["affected_pair_fraction"] == 0.5
    assert measured.metrics["extra_disconnected_groups"] == 0


def test_file_graphs_do_not_require_classes_or_methods():
    measured = measure_dependency_graph(
        graph(
            ("main.c", "store.c", "state.h"),
            (("main.c", "store.c"), ("store.c", "state.h")),
            kind="file",
        )
    )
    assert measured.affected_units == {"main.c": 0, "store.c": 1, "state.h": 2}


def test_cycles_and_self_calls_do_not_count_self_as_affected():
    measured = measure_dependency_graph(
        graph(
            links=(("entry", "worker"), ("worker", "entry"), ("state", "state")),
            modules={
                "entry": "api",
                "worker": "implementation",
                "state": "implementation",
            },
        )
    )
    assert measured.affected_units == {"entry": 1, "worker": 1, "state": 0}
    assert measured.metrics["dependency_count"] == 2
    assert measured.module_cycles == [["api", "implementation"]]
    assert measured.metrics["cyclic_modules"] == 2


def test_module_self_dependency_is_a_cycle_but_not_finer_grained_cohesion():
    source = graph(("module",), (("module", "module"),)).model_dump(mode="json")
    source["unit_kind"] = "module"
    source["units"][0]["kind"] = "module"
    measured = measure_dependency_graph(DependencyGraph.model_validate(source))
    assert measured.module_cycles == [["module"]]
    assert measured.metrics["cyclic_modules"] == 1
    assert measured.metrics["affected_pairs"] == 0
    assert measured.metrics["extra_disconnected_groups"] is None


def test_large_chain_is_not_limited_by_python_recursion():
    units = tuple(f"unit{i}" for i in range(1100))
    measured = measure_dependency_graph(graph(units, tuple(zip(units[:-1], units[1:]))))
    assert measured.affected_units[units[-1]] == 1099
    assert measured.metrics["affected_pairs"] == 1100 * 1099 // 2


def test_exposure_unions_shared_dependents_across_cycles_and_branches():
    measured = measure_dependency_graph(
        graph(
            ("a", "b", "c", "d", "e", "f", "g"),
            (
                ("a", "c"),
                ("b", "c"),
                ("c", "d"),
                ("d", "e"),
                ("e", "d"),
                ("c", "f"),
                ("f", "g"),
            ),
        )
    )
    assert measured.affected_units == {
        "a": 0,
        "b": 0,
        "c": 2,
        "d": 4,
        "e": 4,
        "f": 3,
        "g": 4,
    }
    assert measured.metrics["affected_pairs"] == 17


def test_shared_data_provides_procedural_cohesion_without_inventing_call_dependencies():
    measured = measure_dependency_graph(
        graph(
            links=(),
            resources=({"resource_id": "global-state", "users": ["entry", "worker"]},),
        )
    )
    assert measured.metrics["affected_pairs"] == 0
    assert measured.module_connectivity["module"].component_count == 2
    assert measured.metrics["extra_disconnected_groups"] == 1
    missing = measure_dependency_graph(graph(links=(), resources=None))
    assert missing.metrics["extra_disconnected_groups"] is None
    assert "Shared-resource" in missing.unavailable["extra_disconnected_groups"]


def test_boundary_rules_are_optional_and_directional():
    modules = {"entry": "api", "worker": "domain", "state": "storage"}
    before = graph(links=(("entry", "state"),), modules=modules)
    after = graph(modules=modules)
    policy = BoundaryPolicy.model_validate(
        {
            "policy_id": "fixture-layer-contract",
            "rationale": "Explicit allowed dependency directions.",
            "allowed_dependencies": [
                {"source": "api", "target": "domain"},
                {"source": "domain", "target": "storage"},
            ],
        }
    )
    comparison = compare_dependency_metrics(
        DependencyMetricInput(before=before, after=after, boundary_policy=policy)
    )
    assert comparison.before.metrics["boundary_violations"] == 1
    assert comparison.after.metrics["boundary_violations"] == 0
    assert [
        (link.source, link.target) for link in comparison.resolved_boundary_violations
    ] == [("entry", "state")]
    without_rules = compare_dependency_metrics(
        DependencyMetricInput(before=before, after=after)
    )
    assert without_rules.delta["boundary_violations"] is None
    assert without_rules.resolved_boundary_violations is None


def test_equal_violation_counts_do_not_hide_lifecycle_changes():
    modules = {"entry": "api", "worker": "worker", "state": "state"}
    policy = BoundaryPolicy(
        policy_id="forbid-crossings",
        rationale="Fixture policy.",
        allowed_dependencies=[],
    )
    comparison = compare_dependency_metrics(
        DependencyMetricInput(
            before=graph(links=(("entry", "worker"),), modules=modules),
            after=graph(links=(("entry", "state"),), modules=modules),
            boundary_policy=policy,
        )
    )
    assert comparison.delta["boundary_violations"] == 0
    assert comparison.introduced_boundary_violations[0].target == "state"
    assert comparison.resolved_boundary_violations[0].target == "worker"


def test_growth_cannot_disguise_unchanged_absolute_or_retained_exposure():
    comparison = compare_dependency_metrics(
        DependencyMetricInput(
            before=graph(("entry", "worker"), (("entry", "worker"),)),
            after=graph(("entry", "worker", "new1", "new2"), (("entry", "worker"),)),
        )
    )
    assert comparison.delta["affected_pair_fraction"] < 0
    assert comparison.delta["affected_pairs"] == 0
    assert (
        comparison.retained_affected_pairs_before
        == comparison.retained_affected_pairs_after
        == 1
    )
    assert comparison.retained_exposure_changes == {"entry": 0, "worker": 0}
    assert comparison.added_units == ["new1", "new2"]


def test_removed_units_are_not_assigned_a_fake_zero_after_measurement():
    comparison = compare_dependency_metrics(
        DependencyMetricInput(
            before=graph(),
            after=graph(("entry", "worker"), (("entry", "worker"),)),
        )
    )
    assert comparison.removed_units == ["state"]
    assert "state" not in comparison.retained_exposure_changes


def test_missing_dependencies_make_measurements_and_lifecycles_unavailable():
    incomplete = graph(
        coverage="incomplete",
        gaps=(
            {
                "source": "worker",
                "target": "callback",
                "reason": "Unresolved function pointer",
            },
        ),
    )
    comparison = compare_dependency_metrics(
        DependencyMetricInput(before=graph(), after=incomplete)
    )
    assert all(value is None for value in comparison.after.metrics.values())
    assert all(value is None for value in comparison.delta.values())
    assert comparison.added_units is None
    assert comparison.retained_exposure_changes is None
    assert "function pointer" in comparison.after.unavailable["affected_pairs"]


def test_unchanged_source_rejects_collector_drift_but_not_input_order():
    baseline = graph()
    source = baseline.model_dump(mode="json")
    source["dependencies"] = [{"source": "entry", "target": "state"}]
    with pytest.raises(ValueError, match="Unchanged source inventory"):
        compare_dependency_metrics(
            DependencyMetricInput(
                before=baseline,
                after=DependencyGraph.model_validate(source),
            )
        )
    source = baseline.model_dump(mode="json")
    source["units"].reverse()
    source["dependencies"].reverse()
    comparison = compare_dependency_metrics(
        DependencyMetricInput(
            before=baseline,
            after=DependencyGraph.model_validate(source),
        )
    )
    assert comparison.delta["affected_pairs"] == 0


def test_missing_module_membership_does_not_hide_available_dependency_exposure():
    measured = measure_dependency_graph(
        graph(modules={"entry": "api", "worker": "api"})
    )
    assert measured.metrics["affected_pairs"] == 3
    assert measured.metrics["cyclic_modules"] is None
    assert measured.metrics["extra_disconnected_groups"] is None
    assert measured.metrics["boundary_violations"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"unit_kind": "module"},
        {"dependency_basis": "declared"},
        {"configuration_sha256": "3" * 64},
        {"module_definition_sha256": "3" * 64},
        {"source_role": "test"},
        {"language": "java"},
    ],
)
def test_incompatible_graph_contexts_are_rejected(change):
    after = graph().model_dump(mode="json")
    if change.get("unit_kind") == "module":
        for unit in after["units"]:
            unit["kind"] = "module"
    after.update(change)
    with pytest.raises(ValueError, match="Incomparable dependency graphs"):
        compare_dependency_metrics(
            DependencyMetricInput(
                before=graph(), after=DependencyGraph.model_validate(after)
            )
        )


@pytest.mark.parametrize(
    "change",
    [
        {"dependencies": [{"source": "entry", "target": "not-retained"}]},
        {"dependencies": [{"source": "entry", "target": "worker"}] * 2},
        {"gaps": [{"reason": "Unresolved target"}]},
        {"analyzed_files": []},
    ],
)
def test_inconsistent_graph_evidence_cannot_be_scored(change):
    source = graph().model_dump(mode="json")
    source.update(change)
    with pytest.raises(ValidationError):
        DependencyGraph.model_validate(source)


def test_empty_graph_is_observed_zero_but_has_no_density():
    measured = measure_dependency_graph(graph((), ()))
    assert measured.metrics["affected_pairs"] == 0
    assert measured.metrics["affected_pair_fraction"] is None
    assert measured.metrics["mean_affected_units"] is None


def test_cli_preserves_missingness_and_refuses_output_overwrite(tmp_path):
    source = tmp_path / "input.json"
    output = tmp_path / "output.json"
    inputs = DependencyMetricInput(before=graph(), after=graph())
    source.write_text(inputs.model_dump_json(), encoding="utf-8")
    result = analyze_graph_file(source, output)
    saved = json.loads(output.read_bytes())
    assert saved == result
    assert saved["comparison"]["delta"]["boundary_violations"] is None
    assert saved["comparison"]["unit_kind"] == "callable"
    assert saved["input_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        analyze_graph_file(source, output)
