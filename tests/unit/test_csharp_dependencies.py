import hashlib
import subprocess
from pathlib import Path

import pytest

from src.evaluation.metrics.csharp_dependencies import CSharpDependencyParser


@pytest.fixture(scope="module")
def compiler():
    assembly = (
        Path("out")
        / "tools"
        / "csharp-dependency-parser"
        / "CSharpDependencyParser.dll"
    )
    if not assembly.exists():
        pytest.skip(
            "Build tools/CSharpDependencyParser to run native compiler integration tests."
        )
    packs = list(
        Path(r"C:\Program Files\dotnet\packs\Microsoft.NETCore.App.Ref").glob("10.*")
    )
    if not packs:
        pytest.skip("Native C# dependency fixtures require the .NET 10 reference pack.")
    refs = sorted((max(packs) / "ref" / "net10.0").glob("*.dll"))
    assert refs
    parser = CSharpDependencyParser(
        assembly,
        hashlib.sha256(assembly.read_bytes()).hexdigest(),
        hashlib.sha256(
            (assembly.parent / "Microsoft.CodeAnalysis.CSharp.dll").read_bytes()
        ).hexdigest(),
    )
    return parser, [str(path) for path in refs]


def collect(compiler, sources, projects=None):
    parser, references = compiler
    if projects is None:
        projects = [
            {
                "id": "p",
                "assembly_name": "Probe",
                "files": list(sources),
                "language_version": "12",
                "defines": [],
                "references": references,
                "project_references": [],
            }
        ]
    return parser.collect(
        {"sources": sources, "retained_files": list(sources), "projects": projects}
    )


def test_compiler_binds_overloads_and_ignores_shadowed_fields(compiler):
    payload = collect(
        compiler,
        {
            "a.cs": """
class A {
 int state;
 int Pick(int x) => x;
 string Pick(string x) => x;
 int Uses() => Pick(state);
 int Shadow(int state) => state;
}"""
        },
    )
    assert not payload["gaps"]
    ids = {
        unit["unit_id"].split("::")[-1]: unit["unit_id"] for unit in payload["units"]
    }
    assert {"source": ids["A.Uses()"], "target": ids["A.Pick(int)"]} in payload[
        "dependencies"
    ]
    assert {"source": ids["A.Uses()"], "target": ids["A.Pick(string)"]} not in payload[
        "dependencies"
    ]
    resource = next(
        r for r in payload["shared_resources"] if r["resource_id"].endswith("A.state")
    )
    assert resource["users"] == [ids["A.Uses()"]]


def test_compiler_preserves_cross_project_symbol_bindings(compiler):
    _, references = compiler
    projects = [
        {
            "id": "library",
            "assembly_name": "Library",
            "files": ["b.cs"],
            "language_version": "12",
            "defines": [],
            "references": references,
            "project_references": [],
        },
        {
            "id": "app",
            "assembly_name": "App",
            "files": ["a.cs"],
            "language_version": "12",
            "defines": [],
            "references": references,
            "project_references": ["library"],
        },
    ]
    payload = collect(
        compiler,
        {
            "a.cs": "class A { int Run() => B.Get(); }",
            "b.cs": "public class B { public static int Get() => 1; }",
        },
        projects,
    )
    assert not payload["gaps"]
    assert any(
        d["source"].startswith("app::a.cs") and d["target"].startswith("library::b.cs")
        for d in payload["dependencies"]
    )
    assert {"source": "a.cs", "target": "b.cs"} in payload["file_dependencies"]


def test_properties_resolve_only_the_accessors_used(compiler):
    payload = collect(
        compiler,
        {
            "a.cs": """
class A {
 int state;
 int P { get => state; set => state = value; }
 int Read() => P;
 void Write() { P = 1; }
}"""
        },
    )
    assert not payload["gaps"]
    links = [
        (d["source"].split("::")[-1], d["target"].split("::")[-1])
        for d in payload["dependencies"]
    ]
    assert ("A.Read()", "A.P.get") in links
    assert ("A.Read()", "A.P.set") not in links
    assert ("A.Write()", "A.P.set") in links
    assert ("A.Write()", "A.P.get") not in links


def test_compiler_errors_and_dynamic_targets_are_explicit(compiler):
    broken = collect(compiler, {"a.cs": "class A { Missing Run() => new Missing(); }"})
    assert broken["diagnostics"] and broken["gaps"]
    dynamic = collect(
        compiler, {"a.cs": "class A { void Run(dynamic x) { x.Invoke(); } }"}
    )
    assert any("Dynamic invocation" in gap["reason"] for gap in dynamic["gaps"])


def test_compiler_diagnostics_without_source_locations_are_preserved(
    compiler, tmp_path
):
    _, references = compiler
    payload = collect(
        compiler,
        {"a.cs": "public class A { public int Run() => 1; }"},
        [
            {
                "id": "p",
                "assembly_name": "Probe",
                "files": ["a.cs"],
                "language_version": "12",
                "defines": [],
                "references": references,
                "project_references": [],
                "key_file": str(tmp_path / "missing.snk"),
                "public_sign": False,
                "delay_sign": False,
            }
        ],
    )
    assert payload["gaps"]
    assert any(
        diagnostic["path"] is None and diagnostic["line"] is None
        for diagnostic in payload["diagnostics"]
    )


def test_namespaces_do_not_create_dependencies_on_every_file(compiler):
    payload = collect(
        compiler,
        {
            "a.cs": "using S; class A { B Run() => new B(); }",
            "b.cs": "namespace S { public class B {} }",
            "c.cs": "namespace S { public class Unused {} }",
        },
    )
    assert not payload["gaps"]
    assert {"source": "a.cs", "target": "b.cs"} in payload["file_dependencies"]
    assert {"source": "a.cs", "target": "c.cs"} not in payload["file_dependencies"]


def test_static_and_instance_constructors_have_distinct_identities(compiler):
    payload = collect(compiler, {"a.cs": "class A { static A() {} public A() {} }"})
    assert not payload["gaps"]
    ids = [unit["unit_id"] for unit in payload["units"]]
    assert len(ids) == len(set(ids)) == 2
    assert any("::StaticConstructor::" in identity for identity in ids)
    assert any("::Constructor::" in identity for identity in ids)


def test_local_function_identities_distinguish_lexical_branches(compiler):
    source = """
class A {
 int Left() => 1;
 int Right() => 2;
 int Run(bool flag) {
   if (flag) { int Rec() => Left(); return Rec(); }
   else { int Rec() => Right(); return Rec(); }
 }
}"""
    before = collect(compiler, {"a.cs": source})
    after = collect(compiler, {"a.cs": "\n\n" + source})
    assert not before["gaps"] and not after["gaps"]
    assert before["units"] == after["units"]
    locals = {
        unit["unit_id"]
        for unit in before["units"]
        if "::LocalFunction::" in unit["unit_id"]
    }
    assert len(locals) == 2
    edges = [edge for edge in before["dependencies"] if edge["source"] in locals]
    assert len(edges) == 2
    assert {edge["source"] for edge in edges} == locals
    assert {edge["target"].split("::")[-1] for edge in edges} == {
        "A.Left()",
        "A.Right()",
    }


@pytest.fixture
def workspace_project(tmp_path):
    project = tmp_path / "Probe.csproj"
    project.write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<TargetFramework>net10.0</TargetFramework>"
        "</PropertyGroup></Project>",
        encoding="utf-8",
    )
    subprocess.run(
        ["dotnet", "restore", str(project), "--nologo", "--source", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=180,
    )
    return tmp_path, project


def workspace_collect(
    compiler, workspace_project, sources, auxiliary=None, projects=None
):
    parser, _ = compiler
    root, project = workspace_project
    for path, source in sources.items():
        (root / path).write_text(source, encoding="utf-8")
    return parser.collect(
        {
            "sources": {**(auxiliary or {}), **sources},
            "retained_files": list(sources),
            "workspace_mode": True,
            "workspace_root": str(root),
            "projects": projects
            if projects is not None
            else [
                {
                    "id": "Probe.csproj",
                    "workspace_path": str(project),
                    "target_framework": "net10.0",
                }
            ],
        }
    )


def test_workspace_preserves_compiler_context_and_line_stable_graph(
    compiler, workspace_project
):
    root, _ = workspace_project
    helper = "internal static class Helper { public static int Value() => 1; }"
    (root / "Context.cs").write_text(helper, encoding="utf-8")
    source = "class A { int Run() => Helper.Value(); }"
    before = workspace_collect(
        compiler,
        workspace_project,
        {"a.cs": source},
        {"Context.cs": "class Helper { Missing Broken() => null; }"},
    )
    after = workspace_collect(compiler, workspace_project, {"a.cs": "\n\n" + source})
    assert not before["gaps"] and not after["gaps"]
    for field in ("units", "dependencies", "shared_resources", "file_dependencies"):
        assert before[field] == after[field]
    assert any(
        entry["path"] == "Context.cs"
        and entry["sha256"] == hashlib.sha256(helper.encode()).hexdigest()
        for entry in before["generated_sources"]
    )


def test_workspace_tracks_added_and_removed_compile_items(compiler, workspace_project):
    before = workspace_collect(
        compiler, workspace_project, {"a.cs": "class A { int Run() => 1; }"}
    )
    after = workspace_collect(
        compiler,
        workspace_project,
        {
            "a.cs": "class A { int Run() => B.Get(); }",
            "b.cs": "class B { public static int Get() => 1; }",
        },
    )
    assert not before["gaps"] and not after["gaps"]
    assert {"source": "a.cs", "target": "b.cs"} in after["file_dependencies"]
    assert after["file_modules"]["b.cs"] == ["Probe.csproj"]
    root, _ = workspace_project
    (root / "b.cs").unlink()
    removed = workspace_collect(
        compiler, workspace_project, {"a.cs": "class A { int Run() => 1; }"}
    )
    assert not removed["gaps"]
    assert removed["analyzed_files"] == ["a.cs"]
    assert removed["units"] == before["units"]


def test_workspace_does_not_measure_unselected_projects_with_linked_sources(
    compiler, workspace_project
):
    root, project = workspace_project
    support = root / "Support"
    support.mkdir()
    (support / "Support.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<TargetFramework>net10.0</TargetFramework>"
        "<EnableDefaultCompileItems>false</EnableDefaultCompileItems>"
        '</PropertyGroup><ItemGroup><Compile Include="..\\a.cs" />'
        "</ItemGroup></Project>",
        encoding="utf-8",
    )
    project.write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<TargetFramework>net10.0</TargetFramework>"
        "</PropertyGroup><ItemGroup>"
        '<ProjectReference Include="Support\\Support.csproj" '
        'ReferenceOutputAssembly="false" />'
        "</ItemGroup></Project>",
        encoding="utf-8",
    )
    subprocess.run(
        ["dotnet", "restore", str(project), "--nologo", "--source", str(root)],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=180,
    )
    payload = workspace_collect(
        compiler, workspace_project, {"a.cs": "class A { int Run() => 1; }"}
    )
    assert not payload["gaps"]
    assert payload["file_modules"]["a.cs"] == ["Probe.csproj"]
    assert len(payload["units"]) == 1


def test_workspace_resolves_selected_cross_project_source_symbols(
    compiler, workspace_project
):
    root, project = workspace_project
    library = root / "Library"
    library.mkdir()
    library_project = library / "Library.csproj"
    library_project.write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<TargetFramework>net10.0</TargetFramework>"
        "</PropertyGroup></Project>",
        encoding="utf-8",
    )
    project.write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        "<TargetFramework>net10.0</TargetFramework>"
        "</PropertyGroup><ItemGroup>"
        '<Compile Remove="Library\\**\\*.cs" />'
        '<ProjectReference Include="Library\\Library.csproj" />'
        "</ItemGroup></Project>",
        encoding="utf-8",
    )
    subprocess.run(
        ["dotnet", "restore", str(project), "--nologo", "--source", str(root)],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=180,
    )
    payload = workspace_collect(
        compiler,
        workspace_project,
        {
            "a.cs": "class A { int Run() => B.Get(); }",
            "Library/b.cs": "public class B { public static int Get() => 1; }",
        },
        projects=[
            {
                "id": "Probe.csproj",
                "workspace_path": str(project),
                "target_framework": "net10.0",
            },
            {
                "id": "Library/Library.csproj",
                "workspace_path": str(library_project),
                "target_framework": "net10.0",
            },
        ],
    )
    assert not payload["gaps"]
    assert {"source": "a.cs", "target": "Library/b.cs"} in payload["file_dependencies"]
    assert any(
        link["source"].startswith("Probe.csproj::a.cs::")
        and link["target"].startswith("Library/Library.csproj::Library/b.cs::")
        for link in payload["dependencies"]
    )
