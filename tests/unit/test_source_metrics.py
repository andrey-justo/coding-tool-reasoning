import hashlib
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.evaluation.experiment_metrics import ExperimentMetricsEvaluator
from src.evaluation.metrics.csharp_source_parser import CSharpSourceParser
from src.evaluation.metrics.source_metrics import (
    BuseWeimerModel,
    measure_complexity,
    measure_readability,
    source_view,
)
from src.evaluation.metrics.source_scopes import (
    SourceScopePolicy,
    measure_source_files,
    production_sources,
    scope_deltas,
)


def test_scopes_preserve_callable_weighting_without_rescoring():
    policy = SourceScopePolicy(
        policy_id="java", rules={"src/": "production", "tests/": "test"}
    )
    sources = {
        "src/A.java": "class A { int f() { return 1; } }",
        "tests/A.java": "class T { int a() { return 1; } int b() { return 2; } }",
    }
    model = Mock(spec=BuseWeimerModel)
    model.csharp_parser = None
    model.jar_sha256 = "registered"
    model.source_url = "registered-source"
    model.predict.side_effect = [[.2, .6, .8], [.1, .5, .7]]
    measured = measure_source_files(sources, model, policy)
    scoped = measured["source_scopes"]["scopes"]
    assert scoped["production"]["complexity"]["cyclomatic_complexity"] == 1
    assert scoped["test"]["complexity"]["cyclomatic_complexity"] == 2
    assert scoped["production"]["readability"]["buse_weimer"] == .2
    assert scoped["test"]["readability"]["buse_weimer"] == pytest.approx(.7)
    assert scoped["all_sources"]["readability"]["buse_weimer"] == pytest.approx(1.6 / 3)
    assert scoped["auxiliary"]["complexity"]["cyclomatic_complexity"] is None
    assert model.predict.call_count == 2


def test_scoped_evaluator_retains_production_when_tests_fail_to_parse(caplog):
    evaluator = ExperimentMetricsEvaluator(source_scope_policy=SourceScopePolicy(
        policy_id="java", rules={"src/": "production", "tests/": "test"}
    ))
    result = evaluator.evaluate_all(
        generated_code="not source", reference_code=None, requirements=[], artifacts="",
        source_files={
            "src/A.java": "class A { int f() { return 1; } }",
            "tests/B.java": "class B { void broken(",
        },
        compute_semantic_similarity=False,
    )
    assert result["complexity"]["cyclomatic_complexity"] is None
    scopes = result["source_scopes"]["scopes"]
    assert scopes["production"]["complexity"]["cyclomatic_complexity"] == 1
    assert scopes["test"]["complexity"]["cyclomatic_complexity"] is None
    assert "test complexity unavailable" in caplog.text


def test_scope_policy_uses_explicit_roles_and_blocks_incomplete_classification(caplog):
    policy = SourceScopePolicy(policy_id="dotnet", rules={
        "src/": "production",
        "src/Polly.Tests/": "test",
        "src/Polly.Testing/": "production",
        "src/Akka.TestKit/": "production",
    })
    assert policy.classify("src/Polly.Testing/Helper.cs") == "production"
    assert policy.classify("src/Akka.TestKit/Helper.cs") == "production"
    assert policy.classify("src/Polly.Tests/Test.cs") == "test"
    sources = {
        "src/A.java": "class A { int f() { return 1; } }",
        "unknown/B.java": "class B { int f() { return 1; } }",
    }
    result = measure_source_files(sources, None, policy)["source_scopes"]
    assert not result["classification_complete"]
    assert result["scopes"]["all_sources"]["complexity"]["cyclomatic_complexity"] == 2
    assert result["scopes"]["production"]["complexity"]["cyclomatic_complexity"] is None
    assert "unclassified" in caplog.text
    with pytest.raises(ValueError, match="unclassified"):
        production_sources(sources, policy)
    with pytest.raises(ValueError, match="No production sources"):
        production_sources({"src/Polly.Tests/Test.cs": "class Test {}"}, policy)
    result["policy"]["rules"]["unknown/"] = "test"
    with pytest.raises(ValueError, match="fingerprint"):
        scope_deltas(result, result)


@pytest.mark.parametrize("change", ["overlay", "add", "delete", "unrecorded"])
def test_whole_project_replay_uses_pinned_git_tree_and_records_presence(tmp_path, monkeypatch, change):
    from src.experiments import metric_replay
    from src.experiments.metric_replay import replay_measurements

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()

    repo = tmp_path / "repo"
    repo.mkdir()
    git("init")
    git("config", "core.autocrlf", "false")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    a = "class A { int f(int x) { return x; } }"
    b = "class B { int f() { return 1; } }"
    t = "class T { int f() { return 1; } }"
    (repo / "src" / "A.java").write_text(a)
    (repo / "tests" / "T.java").write_text(t)
    if change != "add":
        (repo / "src" / "B.java").write_text(b)
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-m", "baseline\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>")
    base = git("rev-parse", "HEAD")
    modified = a.replace("return x;", "if (x > 0) return x; return 0;")
    before, after = {"src/A.java": a}, {"src/A.java": modified}
    (repo / "src" / "A.java").write_text(modified)
    after_commit = None
    if change in {"add", "delete"}:
        before["src/B.java"] = "" if change == "add" else b
        after["src/B.java"] = b if change == "add" else ""
        if change == "add":
            (repo / "src" / "B.java").write_text(b)
        else:
            (repo / "src" / "B.java").unlink()
    if change != "overlay":
        if change == "unrecorded":
            (repo / "src" / "B.java").write_text(b + " class Extra {}")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-m", "candidate\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>")
        after_commit = git("rev-parse", "HEAD")
    (repo / "tests" / "T.java").write_text("dirty invalid working tree (")
    dirty = git("status", "--porcelain")
    report = {
        "issue": {"url": "https://example.test/issue"},
        "subject": {"repo_path": str(repo), "base_ref": base, "target_files": list(before)},
        "measurement_snapshot": {
            "base_commit": base,
            **{
                stage: {
                    path: {"source": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
                    for path, text in sources.items()
                }
                for stage, sources in (("before", before), ("after", after))
            },
            "baseline_status": {path: "verified_git_source" for path in before},
        },
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    policy = tmp_path / "scopes.json"
    policy.write_text(json.dumps({
        "policy_id": "java", "rules": {"src/": "production", "tests/": "test"},
    }))
    result = replay_measurements(
        report_path, source_scope_config=policy, whole_project=True, after_commit=after_commit,
    )
    assert git("status", "--porcelain") == dirty
    if change == "unrecorded":
        assert result["source_metrics"]["status"] == "unavailable"
        assert "outside the captured" in result["source_metrics"]["reason"]
        return
    source = result["source_metrics"]
    assert source["status"] == "ok"
    assert source["scope_deltas"]["test"]["cyclomatic_complexity"] == 0
    assert source["scope_deltas"]["production"]["cyclomatic_complexity"] == {
        "overlay": 1, "add": 2, "delete": 0,
    }[change]
    assert source["original"]["source_scopes"]["measurement_extent"] == "whole_project"
    assert source["original"]["source_scopes"]["source_inventory"]["tests/T.java"]["text_lines"] == 1
    if change == "delete":
        assert "src/B.java" not in source["modified"]["source_scopes"]["source_inventory"]
        ambiguous = replay_measurements(report_path, source_scope_config=policy, whole_project=True)
        assert ambiguous["source_metrics"]["status"] == "unavailable"
        assert "deleted versus empty" in ambiguous["source_metrics"]["reason"]
    if change == "overlay":
        config = tmp_path / "structural.json"
        config.write_text("{}")
        monkeypatch.setattr(
            metric_replay.StructuralAnalysisConfig, "model_validate_json", Mock(return_value=Mock())
        )
        native = Mock(return_value={"status": "ok"})
        monkeypatch.setattr(metric_replay, "_evaluate_structural_block", native)
        scoped_native = replay_measurements(
            report_path, config, source_scope_config=policy, whole_project=True,
        )
        assert set(native.call_args.args[3]) == {"src/A.java", "src/B.java"}
        assert set(native.call_args.args[4]) == {"src/A.java", "src/B.java"}
        assert scoped_native["structural"]["source_role"] == "production"


@pytest.fixture
def compiler_parser():
    directory = Path(__file__).resolve().parents[2] / "out" / "tools" / "source-metric-parser"
    assembly = directory / "SourceMetricParser.dll"
    if not assembly.is_file():
        pytest.skip("Optional pinned Roslyn adapter has not been built.")
    return CSharpSourceParser(
        assembly, hashlib.sha256(assembly.read_bytes()).hexdigest(),
        hashlib.sha256((directory / "Microsoft.CodeAnalysis.CSharp.dll").read_bytes()).hexdigest(),
        "14.0", ("NET",),
    )


def test_compiler_profile_handles_conditional_modifiers_comments_and_modern_assignment(compiler_parser):
    source = (
        "class C { int Value; internal\n#if !NET\nunsafe\n#endif\n"
        "int Read(int x) { /* caf\u00e9 if && */ if (x > 0) return x; return 0; }\n"
        "void Set(C other) { other?.Value = 3; } }"
    )
    view = source_view("C.cs", source, csharp_parser=compiler_parser)
    assert len(view.snippets) == 2
    assert "other?.Value = 3" in view.snippets[1]
    assert "caf" not in view.without_comments
    assert len(view.without_comments.encode()) == len(source.encode())
    assert "unsafe" not in view.analysis_source
    assert "unsafe" in view.source
    scores = measure_complexity({"C.cs": source}, csharp_parser=compiler_parser)
    read = next(f for f in scores["files"][0]["functions"] if "Read" in f["name"])
    assert read["cyclomatic_complexity"] == 2
    assert read["cognitive_complexity"] == 1


def test_compiler_profile_rejects_real_syntax_errors_and_changed_binaries(compiler_parser, tmp_path):
    with pytest.raises(ValueError, match="C# parser rejected"):
        source_view("Broken.cs", "class C { void M(", csharp_parser=compiler_parser)
    fake = tmp_path / "SourceMetricParser.dll"
    fake.write_bytes(b"modified")
    parser = CSharpSourceParser(
        fake, compiler_parser.assembly_sha256, compiler_parser.roslyn_sha256, "14.0", ()
    )
    with pytest.raises(ValueError, match="SHA-256"):
        parser.parse("C.cs", "class C {}")


def test_compiler_profile_matches_tree_sitter_on_existing_callable_and_comment_scope(compiler_parser):
    source = (
        "class C { int F(int x) { /* note */ int Local() { return 1; }"
        " if (x > 0) return Local(); return 0; } int P { get { return 3; } } }"
    )
    original = source_view("C.cs", source)
    native = source_view("C.cs", source, csharp_parser=compiler_parser)
    assert native.snippets == original.snippets
    assert native.snippets_without_comments == original.snippets_without_comments


@pytest.mark.parametrize(
    "filename,source",
    [
        (
            "A.java",
            'class A { int f(int x) { String s = "if while && {"; if (x > 0) return x; return 0; } }',
        ),
        (
            "A.cs",
            'class A { int f(int x) { string s = "if while && {"; if (x > 0) return x; return 0; } }',
        ),
    ],
)
def test_complexity_excludes_comments_and_comment_suppression_directives(
    filename, source
):
    baseline = measure_complexity({filename: source})
    with_comments = measure_complexity(
        {
            filename: "// Generated code\n// #lizard forgives\n"
            + source.replace("return x;", "/* if else while && { */ return x;")
        }
    )
    for key, expected in [("cyclomatic_complexity", 2), ("cognitive_complexity", 1)]:
        assert baseline[key] == with_comments[key] == expected


def test_complexity_aggregates_functions_without_cross_file_state():
    first = "class A { int f(int x) { if (x > 0) return x; return 0; } }"
    second = (
        "class B { int g(int x) { if (x > 0) { if (x < 9) return x; } return 0; } }"
    )
    forward = measure_complexity({"A.java": first, "B.java": second})
    reverse = measure_complexity({"B.java": second, "A.java": first})
    assert forward == reverse
    assert forward["cyclomatic_complexity"] == 5
    assert forward["cognitive_complexity"] == 4


def test_comment_masking_preserves_strings_utf8_bytes_and_line_breaks():
    source = 'class A {\n int f() { /* caf\u00e9 */ String s = "// if"; return 1; }\n}'
    view = source_view("A.java", source)
    assert len(view.without_comments.encode("utf-8")) == len(source.encode("utf-8"))
    assert view.without_comments.count("\n") == source.count("\n")
    assert '"// if"' in view.without_comments
    assert "caf" not in view.without_comments
    assert len(view.snippets) == len(view.snippets_without_comments) == 1


@pytest.mark.parametrize(
    "filename,source",
    [
        ("A.java", "### FILE: A.java\nclass A {}"),
        ("A.java", "class A { int f("),
        ("A.cs", "class A { int f("),
        ("a.py", "def f("),
        ("a.txt", "unregistered language"),
    ],
)
def test_unqualified_metric_inputs_fail_explicitly(filename, source):
    with pytest.raises((ValueError, SyntaxError)):
        measure_complexity({filename: source})


def test_readability_keeps_both_comment_views_without_inventing_missing_scores(caplog):
    unavailable = measure_readability({"A.java": "class A {}"}, None)
    assert unavailable["buse_weimer"] is None
    assert unavailable["without_comments_debug"] is None
    assert "no heuristic substitution" in caplog.text
    model = Mock(spec=BuseWeimerModel)
    model.jar_sha256 = "registered"
    model.source_url = "registered-source"
    model.predict.side_effect = [[0.8], [0.3]]
    result = measure_readability(
        {"A.java": "class A { int f() { /* explain */ return 1; } }"}, model
    )
    assert result["buse_weimer"] == 0.8
    assert result["without_comments_debug"] == 0.3
    assert result["instrument"]["m1_component"] is False
    assert "explain" in model.predict.call_args_list[0].args[0][0]
    assert "explain" not in model.predict.call_args_list[1].args[0][0]


@pytest.mark.parametrize(
    "output", ["NaN\n", "Infinity\n", "1.1\n", "0.5\n0.6\n", "", "unexpected\n"]
)
def test_model_adapter_rejects_invalid_or_mismatched_results(monkeypatch, output):
    monkeypatch.setattr(
        subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], 0, output, "")),
    )
    model = BuseWeimerModel(Path("java.exe"), Path("model.jar"), "registered", "source")
    with pytest.raises(ValueError):
        model.predict(["int f() { return 1; }"])


def test_model_uses_bw_entry_point_and_batch_protocol(monkeypatch):
    run = Mock(
        return_value=subprocess.CompletedProcess(
            [], 0, "*** Readability Metric 0.2010.12 ***\n0.25\n0.75\n", ""
        )
    )
    monkeypatch.setattr(subprocess, "run", run)
    model = BuseWeimerModel(Path("java.exe"), Path("model.jar"), "registered", "source")
    assert model.predict(["first", "second"]) == [0.25, 0.75]
    assert run.call_args.args[0][-1] == "raykernel.apps.readability.eval.Main"
    assert run.call_args.kwargs["input"] == "first\n###\nsecond\n###\n"
    with pytest.raises(ValueError, match="delimiter"):
        model.predict(["int x;\n###\n"])


def test_registered_model_hash_is_checked(tmp_path):
    jar = tmp_path / "model.jar"
    jar.write_bytes(b"registered")
    java = tmp_path / "java.exe"
    java.touch()
    config = tmp_path / "model.json"
    payload = {
        "java": java.name,
        "jar": jar.name,
        "jar_sha256": hashlib.sha256(jar.read_bytes()).hexdigest(),
        "source_url": "source",
    }
    config.write_text(json.dumps(payload), encoding="utf-8")
    assert BuseWeimerModel.from_config(config).jar == jar
    jar.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        BuseWeimerModel.from_config(config)


def test_evaluator_separates_prompt_markers_from_source_metrics(caplog):
    evaluator = ExperimentMetricsEvaluator()
    result = evaluator.evaluate_all(
        generated_code="### FILE: A.java\nclass A {}",
        reference_code=None,
        requirements=[],
        artifacts="",
        source_files={"A.java": "class A { int f() { return 1; } }"},
        compute_semantic_similarity=False,
    )
    assert result["complexity"]["cyclomatic_complexity"] == 1
    assert result["readability"]["buse_weimer"] is None
    assert "buse_weimer_proxy" not in result["readability"]
    invalid = evaluator.evaluate_all(
        generated_code="broken",
        reference_code=None,
        requirements=[],
        artifacts="",
        source_files={"A.java": "class A { int f("},
        compute_semantic_similarity=False,
    )
    assert invalid["complexity"]["status"] == "unavailable"
    assert invalid["complexity"]["cyclomatic_complexity"] is None
    assert "Source complexity unavailable" in caplog.text


@pytest.mark.parametrize("damage", [None, "source_hash", "baseline"])
def test_source_replay_requires_real_snapshots_and_preserves_input(
    tmp_path, monkeypatch, damage
):
    from src.experiments import metric_replay

    before = "class A { int f(int x) { return x; } }"
    after = "class A { int f(int x) { if (x > 0) return x; return 0; } }"

    def measured(source):
        return {"source": source, "sha256": hashlib.sha256(source.encode()).hexdigest()}

    report = {
        "issue": {"url": "https://example.test/issue"},
        "subject": {
            "repo_path": str(tmp_path),
            "base_ref": "a" * 40,
            "target_files": ["A.java"],
        },
        "measurement_snapshot": {
            "base_commit": "a" * 40,
            "before": {"A.java": measured(before)},
            "after": {"A.java": measured(after)},
            "baseline_status": {"A.java": "present"},
        },
    }
    if damage == "source_hash":
        report["measurement_snapshot"]["after"]["A.java"]["source"] += " "
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    original_bytes = report_path.read_bytes()
    model = Mock(spec=BuseWeimerModel)
    model.jar_sha256 = "registered"
    model.source_url = "registered-source"
    model.predict.return_value = [0.5]
    monkeypatch.setattr(BuseWeimerModel, "from_config", Mock(return_value=model))
    monkeypatch.setattr(
        metric_replay,
        "_run_git",
        lambda *_: "wrong baseline" if damage == "baseline" else before,
    )
    structural = Mock(side_effect=AssertionError("M-1 was not requested."))
    monkeypatch.setattr(metric_replay, "_evaluate_structural_block", structural)
    output = tmp_path / "replay.json"
    args = [
        "--report",
        str(report_path),
        "--readability-model-config",
        str(tmp_path / "config.json"),
        "--output",
        str(output),
    ]
    assert metric_replay.main(args) == (0 if damage is None else 2)
    saved = json.loads(output.read_text())
    assert report_path.read_bytes() == original_bytes
    structural.assert_not_called()
    if damage is None:
        assert saved["source_metrics"]["delta"]["cyclomatic_complexity"] == 1
        assert saved["source_metrics"]["delta"]["buse_weimer"] == 0
    else:
        assert saved["source_metrics"]["status"] == "unavailable"
        model.predict.assert_not_called()
    saved_bytes = output.read_bytes()
    with pytest.raises(SystemExit):
        metric_replay.main(args)
    assert output.read_bytes() == saved_bytes
