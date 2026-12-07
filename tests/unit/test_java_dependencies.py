import hashlib
import os
import shutil
import uuid
from pathlib import Path

import pytest

from src.evaluation.metrics.dependencies import (
    compare_dependency_metrics,
    measure_dependency_graph,
)
from src.evaluation.metrics.java_dependencies import (
    collect_java_dependencies,
    compile_java_dependency_parser,
    java_dependency_graph,
    merge_java_dependency_evidence,
)
from src.evaluation.metrics.structural import canonical_hash
from src.models.dependency_metrics import DependencyMetricInput

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def compiler():
    candidates = [
        Path(os.environ.get("JAVA_HOME", "__missing_jdk")),
        ROOT / r"out\tools\java17\jdk-17.0.21.1+2",
    ]
    executable = shutil.which("javac")
    if executable:
        candidates.append(Path(executable).resolve().parent.parent)
    jdk = next((path for path in candidates if (path / "bin" / ("javac.exe" if os.name == "nt" else "javac")).exists()), None)
    if jdk is None:
        pytest.skip("A native JDK is required for compiler-binding tests")
    folder = ROOT / "out" / "tests" / "java-dependencies" / uuid.uuid4().hex
    classes = folder / "classes"
    compile_java_dependency_parser(jdk, classes)
    yield jdk, classes, folder
    shutil.rmtree(folder)


def analyze(compiler, sources, *, context=None, retained_context=None):
    jdk, classes, folder = compiler
    run = folder / uuid.uuid4().hex
    paths = {}
    all_sources = sources | (context or {})
    for name, text in all_sources.items():
        path = run.joinpath("source", *name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        paths[name] = path
    return collect_java_dependencies(
        jdk=jdk, parser_classes=classes, output=run / "evidence",
        sources=paths, modules=dict.fromkeys(all_sources, "test-module"),
        retained=set(sources), compiler_options=["-source", "8", "-target", "8"] if (jdk / "lib" / "tools.jar").exists() else ["--release", "8"],
        context={"sources_sha256": canonical_hash(all_sources)},
        retained_context=retained_context,
    )


def graph(native, sources, kind="callable"):
    return java_dependency_graph(
        native, sources=sources, modules=dict.fromkeys(sources, "test-module"),
        unit_kind=kind, configuration_sha256="a" * 64, module_definition_sha256="b" * 64,
    )


def test_exact_overloads_constructors_and_method_references(compiler):
    sources = {
        "p/A.java": """package p; public class A {
          public A(int x) {} public A(String x) {}
          public static void f(int x) {} public static void f(String x) {}
        }""",
        "p/B.java": """package p; import java.util.function.Consumer;
        class B { void run() { A.f(1); new A("x"); Consumer<String> r = A::f; } }""",
    }
    native = analyze(compiler, sources)
    assert native["coverage"] == "complete", native["diagnostics"]
    edges = native["dependencies"]
    targets = {edge["target"].split("|")[-1] for edge in edges if "#run()" in edge["source"]}
    assert targets == {"p.A#f(int)", "p.A#f(java.lang.String)", "p.A#<init>(java.lang.String)"}
    assert not any("#<init>(int)" in edge["target"] for edge in edges)
    assert {unit["unit_id"].split("|")[-1] for unit in native["units"]} == targets | {"p.A#<init>(int)", "p.B#run()"}


def test_field_shadowing_and_cross_file_type_field_references(compiler):
    sources = {
        "p/A.java": "package p; class A { static int value; static int other; void one(){value++;} void two(int value){value++;} void three(){this.value++;} }",
        "p/B.java": "package p; class B { A field; void use(){ A.value++; A.other++; } }",
    }
    native = analyze(compiler, sources)
    assert native["coverage"] == "complete", native["diagnostics"]
    value = next(resource for resource in native["shared_resources"] if "#value:" in resource["resource_id"])
    assert {user.split("|")[-1] for user in value["users"]} == {"p.A#one()", "p.A#three()", "p.B#use()"}
    assert native["file_dependencies"] == [{"source": "p/B.java", "target": "p/A.java"}]
    file_value = next(resource for resource in native["file_resources"] if "#value:" in resource["resource_id"])
    assert file_value["users"] == ["p/A.java", "p/B.java"]
    assert measure_dependency_graph(graph(native, sources, "file")).metrics["dependency_count"] == 1


def test_identity_ignores_lines_but_source_movement_is_not_retention(compiler):
    before = {"p/A.java": "package p; class A { void run() {} }"}
    whitespace = {"p/A.java": "\n\n" + before["p/A.java"]}
    moved = {"moved/A.java": before["p/A.java"]}
    a, b, c = [graph(analyze(compiler, source), source) for source in [before, whitespace, moved]]
    assert a.units == b.units
    same = compare_dependency_metrics(DependencyMetricInput(before=a, after=b))
    assert len(same.retained_units) == 1
    movement = compare_dependency_metrics(DependencyMetricInput(before=a, after=c))
    assert movement.retained_units == []
    assert len(movement.added_units) == len(movement.removed_units) == 1
    assert movement.added_units[0].startswith("test-module|moved/A.java|")


def test_compiler_error_is_explicit_and_all_numeric_metrics_unavailable(compiler):
    sources = {"p/A.java": "package p; class A { void good() {} void bad(){good(); Missing.nope();} }"}
    native = analyze(compiler, sources)
    assert native["coverage"] == "unavailable"
    assert any(diagnostic["kind"] == "ERROR" for diagnostic in native["diagnostics"])
    assert native["gaps"]
    for kind in ["callable", "file"]:
        projected = graph(native, sources, kind)
        assert projected.coverage == "unavailable"
        assert projected.dependencies == [] and projected.shared_resources is None
        measured = measure_dependency_graph(projected)
        assert all(value is None for value in measured.metrics.values())
        assert len(measured.unavailable) == len(measured.metrics)


def test_compiler_context_sources_are_not_measured_units(compiler):
    sources = {"p/A.java": "package p; class A { void run(){ Generated.f(); } }"}
    context = {"generated/Generated.java": "package p; class Generated { static void f(){} }"}
    native = analyze(compiler, sources, context=context)
    assert native["coverage"] == "complete"
    assert [unit["path"] for unit in native["units"]] == ["p/A.java"]
    assert native["analyzed_files"] == ["p/A.java"]
    assert native["dependencies"] == native["file_dependencies"] == []
    assert hashlib.sha256(sources["p/A.java"].encode()).hexdigest() == graph(native, sources).files[0].sha256


def test_independent_compiler_contexts_keep_cross_module_source_targets(compiler):
    a = {"p/A.java": "package p; class A { static int value; static void f() {} }"}
    b = {"p/B.java": "package p; class B { void run(){ A.f(); A.value++; } }"}
    first = analyze(compiler, a)
    second = analyze(compiler, b, context=a, retained_context=set(a))
    merged = merge_java_dependency_evidence([first, second])
    projected = graph(merged, a | b)
    assert projected.coverage == "complete"
    assert {unit.path for unit in projected.units} == {"p/A.java", "p/B.java"}
    assert len(projected.dependencies) == 1
    assert projected.dependencies[0].source.endswith("p.B#run()")
    assert projected.dependencies[0].target.endswith("p.A#f()")
    assert graph(merged, a | b, "file").dependencies[0].target == "p/A.java"
