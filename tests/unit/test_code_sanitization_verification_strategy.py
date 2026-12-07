from __future__ import annotations

from pathlib import Path

import pytest

from src.service.code_sanitization import (
    VerificationContext,
    VerificationStrategyResolver,
)


def _context(repo: Path, changed: tuple[str, ...] = (), language: str | None = None):
    artifacts = repo / ".experiment_artifacts"
    return VerificationContext(
        repo_path=repo,
        junit_xml_path=artifacts / "junit.xml",
        coverage_xml_path=artifacts / "coverage.xml",
        changed_files=changed,
        language=language,
    )


def _make_python_repo(root: Path) -> Path:
    repo = root / "py"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    return repo


def _make_dotnet_repo(root: Path) -> Path:
    repo = root / "net"
    (repo / "src" / "Core").mkdir(parents=True)
    (repo / "src" / "Core.Tests").mkdir(parents=True)
    (repo / "Product.slnx").write_text("<Solution />", encoding="utf-8")
    (repo / "src" / "Core" / "Core.csproj").write_text("<Project />", encoding="utf-8")
    (repo / "src" / "Core.Tests" / "Core.Tests.csproj").write_text(
        "<Project />", encoding="utf-8"
    )
    return repo


def test_resolver_prefers_strategy_matching_changed_file_language(
    tmp_path: Path,
) -> None:
    repo = _make_dotnet_repo(tmp_path)
    # A polyglot repository that would otherwise match the Python strategy first.
    (repo / "tests").mkdir()

    resolved = VerificationStrategyResolver().resolve(
        _context(repo, changed=("src/Core/Changed.cs",), language="c#")
    )

    assert resolved.project_type == "dotnet"
    assert resolved.build_command[:2] == ["dotnet", "build"]


def test_resolver_falls_back_to_declaration_order_without_language(
    tmp_path: Path,
) -> None:
    repo = _make_python_repo(tmp_path)
    resolved = VerificationStrategyResolver().resolve(_context(repo))

    assert resolved.project_type == "python"


def test_resolver_returns_unknown_for_unrecognized_repository(tmp_path: Path) -> None:
    repo = tmp_path / "empty"
    repo.mkdir()
    resolved = VerificationStrategyResolver().resolve(_context(repo))

    assert resolved.project_type == "unknown"
    assert resolved.build_command is None
    assert resolved.test_command is None


def test_java_maven_resolution_and_overrides(tmp_path: Path) -> None:
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    resolved = VerificationStrategyResolver().resolve(
        _context(tmp_path, changed=("src/Main.java",), language="java")
    )
    assert resolved.project_type == "java"
    assert resolved.build_command[-2:] == ["--phase", "test-compile"]
    assert "--junit" in resolved.test_command
    overridden = VerificationStrategyResolver(config={
        "project_type": "java",
        "language_overrides": {"java": {"build_command": ["custom-maven", "compile"]}},
    }).resolve(_context(tmp_path, language="java"))
    assert overridden.build_command == ["custom-maven", "compile"]


def test_surefire_evidence_counts_and_invalid_results(tmp_path: Path) -> None:
    import xml.etree.ElementTree as ET

    from src.service.code_sanitization.maven_verification import collect_reports

    source = tmp_path / "TEST-example.xml"
    source.write_text(
        '<testsuite tests="4" failures="1" errors="1" skipped="1">'
        '<testcase name="pass"/><testcase name="fail"><failure/></testcase>'
        '<testcase name="error"><error/></testcase>'
        '<testcase name="skip"><skipped/></testcase></testsuite>',
        encoding="utf-8",
    )
    destination = tmp_path / "combined.xml"
    archive = tmp_path / "archive"
    collect_reports([source], destination, archive)
    assert len(ET.parse(destination).getroot().findall("testsuite/testcase")) == 4
    assert (archive / "0000-TEST-example.xml").read_bytes() == source.read_bytes()
    source.write_text('<testsuite tests="1"/>', encoding="utf-8")
    with pytest.raises(ValueError, match="count mismatch"):
        collect_reports([source], destination, tmp_path / "bad")
    source.write_text('<testsuite tests="0"/>', encoding="utf-8")
    with pytest.raises(ValueError, match="no test cases"):
        collect_reports([source], destination, tmp_path / "empty")
    with pytest.raises(ValueError, match="no Surefire"):
        collect_reports([], destination, tmp_path / "absent")


@pytest.mark.parametrize("return_code", [0, 1])
def test_maven_runner_separates_build_and_test_jdks_and_keeps_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, return_code: int,
) -> None:
    import os
    import subprocess
    import sys

    from src.service.code_sanitization.maven_verification import main

    java = tmp_path / "build-jdk"
    test_java = tmp_path / "test-jdk"
    executable = "java.exe" if os.name == "nt" else "java"
    for home in (java, test_java):
        (home / "bin").mkdir(parents=True)
        (home / "bin" / executable).touch()
    maven = tmp_path / "maven"
    (maven / "boot").mkdir(parents=True)
    (maven / "boot" / "plexus-classworlds-test.jar").touch()
    reports = tmp_path / "target" / "surefire-reports"
    reports.mkdir(parents=True)
    stale = reports / "TEST-stale.xml"
    stale.write_text("<invalid/>", encoding="utf-8")
    destination = tmp_path / "junit.xml"
    destination.write_text("<stale/>", encoding="utf-8")

    def run(command, **kwargs):
        assert command[0] == str(java / "bin" / executable)
        assert f"-Djvm={test_java / 'bin' / executable}" in command
        assert kwargs["env"]["JAVA_HOME"] == str(java)
        assert not stale.exists() and not destination.exists()
        (reports / "TEST-new.xml").write_text(
            '<testsuite tests="1"><testcase name="actual"/></testsuite>',
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(command, return_code)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", [
        "maven-verification", "--repo", str(tmp_path), "--phase", "test",
        "--java-home", str(java), "--test-java-home", str(test_java),
        "--maven-home", str(maven), "--junit", str(destination),
    ])
    assert main() == return_code
    assert destination.exists()


def test_configured_project_type_none_skips_verification(tmp_path: Path) -> None:
    repo = _make_python_repo(tmp_path)
    resolved = VerificationStrategyResolver(config={"project_type": "none"}).resolve(
        _context(repo)
    )

    assert resolved.project_type == "unknown"
    assert resolved.build_command is None


def _make_analyzer_reference(repo: Path) -> Path:
    tooling = repo / "tooling"
    tooling.mkdir()
    analyzer = tooling / "CompilerPlugin.csproj"
    analyzer.write_text("<Project />", encoding="utf-8")
    (repo / "src" / "Core" / "Core.csproj").write_text(
        '<Project><ItemGroup><ProjectReference Include="../../tooling/CompilerPlugin.csproj" '
        'OutputItemType="Analyzer" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    return analyzer


def test_reference_graph_finds_all_non_sibling_suites_and_keeps_framework_off_generators(tmp_path):
    repo = _make_dotnet_repo(tmp_path)
    _make_analyzer_reference(repo)
    suites = []
    for name in ("contracts", "integration"):
        folder = repo / "checks" / name
        folder.mkdir(parents=True)
        project = folder / f"{name}.csproj"
        project.write_text(
            '<Project><PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup>'
            '<ItemGroup><ProjectReference Include="../../src/Core/Core.csproj"/></ItemGroup></Project>',
            encoding="utf-8",
        )
        suites.append(str(project.relative_to(repo)))
    resolved = VerificationStrategyResolver(config={
        "discovery": {"framework": "net10.0", "configuration": "Release"},
    }).resolve(_context(repo, ("src/Core/Changed.cs",), "c#"))
    assert {command[2] for command in resolved.test_commands} == set(suites)
    assert len({
        command[command.index("--results-directory") + 1] for command in resolved.test_commands
    }) == 2
    assert all("--framework" in command and "Release" in command for command in resolved.test_commands)
    assert all("--framework" not in command for command in resolved.pre_build_commands)
    assert all("LogFilePrefix=" in " ".join(command) for command in resolved.test_commands)
    overridden = VerificationStrategyResolver(config={
        "language_overrides": {"c#": {"test_command": ["custom-test"]}},
    }).resolve(_context(repo, ("src/Core/Changed.cs",), "c#"))
    assert overridden.test_commands == [["custom-test"]]


def test_transitive_project_references_find_suite_with_no_naming_relationship(tmp_path):
    repo = _make_dotnet_repo(tmp_path)
    for name, reference, is_test in (
        ("Adapter", "../src/Core/Core.csproj", False),
        ("Contract", "../Adapter/Adapter.csproj", True),
    ):
        folder = repo / name
        folder.mkdir()
        (folder / f"{name}.csproj").write_text(
            f'<Project><PropertyGroup><IsTestProject>{str(is_test).lower()}</IsTestProject>'
            f'</PropertyGroup><ItemGroup><ProjectReference Include="{reference}" /></ItemGroup></Project>',
            encoding="utf-8",
        )
    result = VerificationStrategyResolver().resolve(_context(repo, ("src/Core/Value.cs",), "c#"))
    assert len(result.test_commands) == 1
    assert "Contract.csproj" in result.test_command[2]
    assert "Contract.csproj" in result.build_command[2]


def test_nested_repository_root_and_project_hints_do_not_require_changed_source(tmp_path):
    repo = _make_dotnet_repo(tmp_path)
    result = VerificationStrategyResolver(config={
        "project_type": "dotnet",
        "discovery": {"root": "net", "projects": ["src/Core.Tests/Core.Tests.csproj"]},
    }).resolve(_context(tmp_path))
    assert result.working_directory == str(repo.resolve())
    assert result.test_command[2] == str(Path("src") / "Core.Tests" / "Core.Tests.csproj")
    assert result.evidence["projects"] == [result.test_command[2]]
    with pytest.raises(ValueError, match="outside the discovery root"):
        VerificationStrategyResolver(config={
            "discovery": {"root": "net"},
        }).resolve(_context(tmp_path, ("other/Value.cs",), "c#"))
    with pytest.raises(ValueError, match="inside the repository"):
        VerificationStrategyResolver(config={
            "discovery": {"root": ".."},
        }).resolve(_context(tmp_path))


def test_nested_maven_root_is_discovered_without_python_parent_interference(tmp_path):
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    server = tmp_path / "server"
    server.mkdir()
    (server / "pom.xml").write_text("<project/>", encoding="utf-8")
    result = VerificationStrategyResolver(config={
        "discovery": {"root": "server"},
    }).resolve(_context(tmp_path))
    assert result.project_type == "java"
    assert result.working_directory == str(server.resolve())
    assert result.build_command[result.build_command.index("--repo") + 1] == str(server.resolve())


def test_traversal_escapes_project_paths_and_invalid_hints_do_not_fall_back(tmp_path):
    import xml.etree.ElementTree as ET

    for name in ("R&D.csproj", "Other.csproj"):
        (tmp_path / name).write_text("<Project/>", encoding="utf-8")
    result = VerificationStrategyResolver(config={
        "project_type": "dotnet", "discovery": {"projects": ["R&D.csproj", "Other.csproj"]},
    }).resolve(_context(tmp_path))
    traversal = ET.parse(tmp_path / result.build_command[2])
    assert {Path(item.get("Include")).name for item in traversal.findall(".//GateProject")} == {
        "R&D.csproj", "Other.csproj",
    }
    with pytest.raises(ValueError, match="existing in-repository"):
        VerificationStrategyResolver(config={
            "project_type": "dotnet", "discovery": {"projects": ["missing.csproj"]},
        }).resolve(_context(tmp_path))


def test_stages_are_discovered_from_analyzer_metadata_not_project_names(tmp_path: Path):
    repo = _make_dotnet_repo(tmp_path)
    analyzer = _make_analyzer_reference(repo)
    resolved = VerificationStrategyResolver().resolve(
        _context(repo, changed=("src/Core/Changed.cs",), language="c#")
    )
    assert resolved.pre_build_commands == [
        ["dotnet", "build", str(analyzer.relative_to(repo)), "--nologo"]
    ]
    assert "-p:EmitCompilerGeneratedFiles=true" in resolved.build_command


def test_stage_discovery_honors_roslyn_metadata_and_project_reference_cycles(
    tmp_path: Path,
):
    repo = _make_dotnet_repo(tmp_path)
    core = repo / "src" / "Core" / "Core.csproj"
    core.write_text(
        "<Project><PropertyGroup><IsRoslynComponent>true</IsRoslynComponent></PropertyGroup>"
        '<ItemGroup><ProjectReference Include="../Core.Tests/Core.Tests.csproj" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    (repo / "src" / "Core.Tests" / "Core.Tests.csproj").write_text(
        '<Project><ItemGroup><ProjectReference Include="../Core/Core.csproj" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    resolved = VerificationStrategyResolver().resolve(
        _context(repo, changed=("src/Core/Changed.cs",), language="c#")
    )
    assert len(resolved.pre_build_commands) == 1
    assert resolved.pre_build_commands[0][2] == str(core.relative_to(repo))


def test_stage_flags_are_preserved_and_custom_main_command_disables_auto_stages(
    tmp_path: Path,
):
    repo = _make_dotnet_repo(tmp_path)
    _make_analyzer_reference(repo)
    override = {"extra_build_args": ["--verbosity", "quiet"]}
    config = {"language_overrides": {"c#": override}}
    resolver = VerificationStrategyResolver(config=config)
    context = _context(repo, changed=("src/Core/Changed.cs",), language="c#")
    assert resolver.resolve(context).pre_build_commands[0][-2:] == [
        "--verbosity",
        "quiet",
    ]
    override["build_command"] = ["custom-build"]
    assert (
        VerificationStrategyResolver(config=config).resolve(context).pre_build_commands
        == []
    )
    override.pop("build_command")
    override["pre_build_commands"] = []
    assert (
        VerificationStrategyResolver(config=config).resolve(context).pre_build_commands
        == []
    )


def test_explicit_stages_are_available_to_other_language_strategies(tmp_path: Path):
    repo = _make_python_repo(tmp_path)
    config = {
        "language_overrides": {
            "python": {
                "pre_build_commands": [["make", "-C", "{repo_path}", "generate"]],
            }
        }
    }
    resolved = VerificationStrategyResolver(config=config).resolve(
        _context(repo, language="python")
    )
    assert resolved.pre_build_commands == [["make", "-C", repo.as_posix(), "generate"]]


@pytest.mark.parametrize("commands", [[[]], ["make"], [[""]]])
def test_invalid_stage_commands_fail_explicitly(tmp_path: Path, commands):
    repo = _make_python_repo(tmp_path)
    with pytest.raises(ValueError, match="nonempty command token lists"):
        VerificationStrategyResolver(
            config={"language_overrides": {"python": {"pre_build_commands": commands}}}
        ).resolve(_context(repo, language="python"))


def test_configured_project_type_forces_strategy(tmp_path: Path) -> None:
    repo = _make_dotnet_repo(tmp_path)
    resolved = VerificationStrategyResolver(config={"project_type": "dotnet"}).resolve(
        _context(repo, changed=("src/Core/Changed.cs",))
    )

    assert resolved.project_type == "dotnet"
    assert "src\\Core.Tests\\Core.Tests.csproj" in resolved.test_command or (
        "src/Core.Tests/Core.Tests.csproj" in resolved.test_command
    )


def test_extra_args_are_appended_to_discovered_commands(tmp_path: Path) -> None:
    repo = _make_dotnet_repo(tmp_path)
    config = {
        "project_type": "auto",
        "language_overrides": {
            "c#": {"extra_build_args": ["-p:WarningsNotAsErrors=NU1902"]}
        },
    }

    resolved = VerificationStrategyResolver(config=config).resolve(
        _context(repo, changed=("src/Core/Changed.cs",), language="c#")
    )

    assert resolved.build_command[:2] == ["dotnet", "build"]
    assert "gate-targets.proj" in resolved.build_command[2]
    assert resolved.build_command[-1] == "-p:WarningsNotAsErrors=NU1902"


def test_dotnet_build_targets_affected_projects_instead_of_solution(
    tmp_path: Path,
) -> None:
    repo = _make_dotnet_repo(tmp_path)

    VerificationStrategyResolver().resolve(
        _context(repo, changed=("src/Core/Changed.cs",), language="c#")
    )

    traversal = repo / ".experiment_artifacts" / "gate-targets.proj"
    assert traversal.exists()
    content = traversal.read_text(encoding="utf-8")
    assert "Core.csproj" in content
    assert "Core.Tests.csproj" in content
    assert "Product.slnx" not in content


def test_dotnet_baseline_discovers_test_inventory_without_changed_files(
    tmp_path: Path,
) -> None:
    repo = _make_dotnet_repo(tmp_path)

    resolved = VerificationStrategyResolver(config={"project_type": "dotnet"}).resolve(
        _context(repo, language="c#")
    )

    assert "Core.Tests.csproj" in resolved.build_command[2]
    assert resolved.test_commands
    assert resolved.evidence["test_selection"] == "repository test inventory"


def test_no_language_does_not_guess_between_strong_ecosystem_markers(tmp_path):
    repo = _make_dotnet_repo(tmp_path)
    (repo / "pyproject.toml").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="Multiple verification ecosystems"):
        VerificationStrategyResolver().resolve(_context(repo))


def test_language_override_replaces_commands_and_expands_tokens(
    tmp_path: Path,
) -> None:
    repo = _make_python_repo(tmp_path)
    config = {
        "project_type": "auto",
        "language_overrides": {
            "python": {
                "build_command": ["make", "build"],
                "test_command": ["make", "test", "--junit={junit_xml}"],
            }
        },
    }

    resolved = VerificationStrategyResolver(config=config).resolve(_context(repo))

    assert resolved.project_type == "python"
    assert resolved.build_command == ["make", "build"]
    assert resolved.test_command[-1].endswith("junit.xml")
    assert "{junit_xml}" not in resolved.test_command[-1]


def test_dotnet_strategy_runs_tests_when_changed_file_is_in_a_test_project(
    tmp_path: Path,
) -> None:
    repo = _make_dotnet_repo(tmp_path)

    resolved = VerificationStrategyResolver().resolve(
        _context(repo, changed=("src/Core.Tests/NewSpec.cs",), language="c#")
    )

    assert resolved.test_command is not None
    assert resolved.test_command[:2] == ["dotnet", "test"]
    assert "Core.Tests" in resolved.test_command[2]


def test_dotnet_strategy_builds_and_tests_the_exact_changed_test_project(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "net-exact"
    project_dir = repo / "tests" / "Component"
    project_dir.mkdir(parents=True)
    project_file = project_dir / "Component.csproj"
    project_file.write_text(
        "<Project><PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup></Project>",
        encoding="utf-8",
    )
    (project_dir / "Spec.cs").write_text("class Spec {}", encoding="utf-8")

    resolved = VerificationStrategyResolver().resolve(
        _context(
            repo,
            changed=("tests/Component/Component.csproj",),
            language="c#",
        )
    )

    assert resolved.build_command is not None
    assert "tests\\Component\\Component.csproj" in resolved.build_command[2] or (
        "tests/Component/Component.csproj" in resolved.build_command[2]
    )
    assert resolved.test_command is not None
    assert resolved.test_command[0:3] == [
        "dotnet",
        "test",
        resolved.build_command[2],
    ]


def test_dotnet_strategy_recognizes_test_project_by_is_test_project_property(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "net-property"
    project_dir = repo / "tests" / "Component"
    project_dir.mkdir(parents=True)
    project_file = project_dir / "Component.csproj"
    project_file.write_text(
        "<Project><PropertyGroup><IsTestProject>true</IsTestProject></PropertyGroup></Project>",
        encoding="utf-8",
    )
    (project_dir / "Spec.cs").write_text("class Spec {}", encoding="utf-8")

    resolved = VerificationStrategyResolver().resolve(
        _context(repo, changed=("tests/Component/Spec.cs",), language="c#")
    )

    assert resolved.test_command is not None
    assert "Component.csproj" in resolved.test_command[2]


def test_dotnet_strategy_matches_suite_by_project_name_prefix(tmp_path: Path) -> None:
    repo = tmp_path / "net-prefix"
    (repo / "src" / "Akka.Serialization.V2.Generators").mkdir(parents=True)
    (repo / "src" / "Akka.Serialization.V2.Tests").mkdir(parents=True)
    (repo / "Product.slnx").write_text("<Solution />", encoding="utf-8")
    (
        repo
        / "src"
        / "Akka.Serialization.V2.Generators"
        / "Akka.Serialization.V2.Generators.csproj"
    ).write_text("<Project />", encoding="utf-8")
    (
        repo
        / "src"
        / "Akka.Serialization.V2.Tests"
        / "Akka.Serialization.V2.Tests.csproj"
    ).write_text("<Project />", encoding="utf-8")

    resolved = VerificationStrategyResolver().resolve(
        _context(
            repo,
            changed=("src/Akka.Serialization.V2.Generators/Generator.cs",),
            language="c#",
        )
    )

    assert resolved.test_command is not None
    assert "Akka.Serialization.V2.Tests" in resolved.test_command[2]
