from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import ClassVar

from src.service.code_sanitization.verification_strategy import (
    VerificationCommands,
    VerificationCommandStrategy,
    VerificationContext,
)

logger = logging.getLogger(__name__)


class DotnetVerificationStrategy(VerificationCommandStrategy):
    """Discover dotnet build/test commands for .NET repositories."""

    project_type: ClassVar[str] = "dotnet"
    languages: ClassVar[frozenset[str]] = frozenset({"c#", "csharp", "dotnet"})

    def matches(self, context: VerificationContext) -> bool:
        return bool(self._solution_candidates(context.repo_path)) or bool(
            next(context.repo_path.rglob("*.csproj"), None)
        )

    def build(self, context: VerificationContext) -> VerificationCommands:
        repo_path = context.repo_path
        hints = context.discovery
        declared = self._declared_projects(repo_path, hints.projects)
        owning_projects = list(dict.fromkeys(
            declared + self._infer_owning_projects(repo_path, context.changed_files)
        ))
        graph = self._reference_graph(repo_path)
        test_projects = (
            self._declared_projects(repo_path, hints.test_projects)
            if hints.test_projects else self._infer_test_projects(repo_path, owning_projects, graph)
        )
        inventory_scope = not owning_projects and not context.changed_files and not hints.test_projects
        if inventory_scope:
            test_projects = [project for project in graph if self._is_test_project(project)]
        generator_projects = self._generator_projects(
            repo_path, owning_projects + test_projects
        )

        build_target = self._resolve_build_target(
            repo_path,
            [p for p in owning_projects if p not in self._dependencies(test_projects, graph)],
            test_projects,
        )
        if build_target is None:
            return VerificationCommands(project_type=self.project_type)

        build_command = [
            "dotnet",
            "build",
            self._as_argument(repo_path, build_target),
            "--nologo",
        ]
        if generator_projects:
            build_command.append("-p:EmitCompilerGeneratedFiles=true")
        for option, value in (("--framework", hints.framework), ("--configuration", hints.configuration)):
            if value:
                build_command.extend([option, value])

        test_commands = []
        for index, project in enumerate(test_projects):
            trx_path = context.junit_xml_path.with_suffix(".trx")
            results = (
                trx_path.parent if len(test_projects) == 1
                else trx_path.parent / f"suite-{index:03d}"
            )
            test_command = [
                "dotnet",
                "test",
                str(project.relative_to(repo_path)),
                "--no-build",
                "--nologo",
                "--logger",
                f"trx;LogFilePrefix={trx_path.stem}",
                "--results-directory",
                str(results),
            ]
            for option, value in (("--framework", hints.framework), ("--configuration", hints.configuration)):
                if value:
                    test_command.extend([option, value])
            test_commands.append(test_command)

        return VerificationCommands(
            project_type=self.project_type,
            build_command=build_command,
            test_command=test_commands[0] if test_commands else None,
            test_commands=test_commands,
            evidence={
                "projects": [self._as_argument(repo_path, p) for p in owning_projects],
                "test_projects": [self._as_argument(repo_path, p) for p in test_projects],
                "generator_projects": [self._as_argument(repo_path, p) for p in generator_projects],
                "test_selection": (
                    "configured" if hints.test_projects else "repository test inventory"
                    if inventory_scope else "project references and naming"
                ),
                "framework": hints.framework,
                "configuration": hints.configuration,
                "framework_policy": "Use declared project targets unless a framework is explicitly configured.",
            },
            pre_build_commands=[
                [
                    "dotnet", "build", self._as_argument(repo_path, project), "--nologo",
                    *(["--configuration", hints.configuration] if hints.configuration else []),
                ]
                for project in generator_projects
            ],
        )

    @staticmethod
    def _declared_projects(repo_path: Path, paths: tuple[str, ...]) -> list[Path]:
        projects = []
        for value in paths:
            path = (repo_path / value.replace("\\", "/")).resolve()
            if not path.is_relative_to(repo_path.resolve()) or path.suffix.lower() != ".csproj" or not path.is_file():
                raise ValueError(f"Configured project must be an existing in-repository .csproj: {value}")
            projects.append(path)
        return list(dict.fromkeys(projects))

    @staticmethod
    def _generator_projects(repo_path: Path, projects: list[Path]) -> list[Path]:
        pending = list(projects)
        visited: set[Path] = set()
        generators: set[Path] = set()
        root = repo_path.resolve()
        while pending:
            project = pending.pop().resolve()
            if project in visited or not project.is_relative_to(root):
                continue
            visited.add(project)
            try:
                document = ET.parse(project)
            except (OSError, ET.ParseError) as error:
                logger.warning(
                    "Cannot inspect project %s for generator staging: %s",
                    project,
                    error,
                )
                continue
            elements = list(document.iter())
            if any(
                element.tag.rsplit("}", 1)[-1] == "IsRoslynComponent"
                and (element.text or "").strip().lower() == "true"
                for element in elements
            ):
                generators.add(project)
            for element in elements:
                if element.tag.rsplit("}", 1)[-1] != "ProjectReference":
                    continue
                include = element.get("Include")
                if not include or "$(" in include:
                    continue
                reference = (project.parent / include.replace("\\", "/")).resolve()
                if not reference.is_relative_to(root):
                    continue
                pending.append(reference)
                output_type = element.get("OutputItemType") or next(
                    (
                        child.text
                        for child in element
                        if child.tag.rsplit("}", 1)[-1] == "OutputItemType"
                    ),
                    "",
                )
                if (output_type or "").strip().lower() == "analyzer":
                    generators.add(reference)
        return sorted(generators)

    def _resolve_build_target(
        self,
        repo_path: Path,
        owning_projects: list[Path],
        test_projects: list[Path],
    ) -> Path | None:
        """Prefer the projects affected by the change over the whole solution.

        Building the full solution pulls in unrelated projects whose pre-existing
        failures mask the generated code, so only the owning projects and their
        test projects are compiled. A single target is passed directly; several
        targets are compiled through a generated MSBuild traversal project.
        """

        targets = list(dict.fromkeys(owning_projects + test_projects))
        if len(targets) == 1:
            return targets[0]
        if targets:
            return self._write_traversal_project(repo_path, targets)

        solution_candidates = self._solution_candidates(repo_path)
        if solution_candidates:
            return solution_candidates[0]
        return next(iter(sorted(repo_path.rglob("*.csproj"))), None)

    @staticmethod
    def _as_argument(repo_path: Path, target: Path) -> str:
        try:
            return str(target.relative_to(repo_path))
        except ValueError:
            return str(target)

    @staticmethod
    def _write_traversal_project(repo_path: Path, targets: list[Path]) -> Path:
        traversal_dir = repo_path / ".experiment_artifacts"
        traversal_dir.mkdir(parents=True, exist_ok=True)
        traversal_path = traversal_dir / "gate-targets.proj"

        document = ET.Element("Project", DefaultTargets="Build")
        items = ET.SubElement(document, "ItemGroup")
        for project in targets:
            ET.SubElement(items, "GateProject", Include=str(project))
        for name in ("Restore", "Build"):
            target = ET.SubElement(document, "Target", Name=name)
            ET.SubElement(
                target, "MSBuild", Projects="@(GateProject)", Targets=name,
                BuildInParallel="true",
            )
        ET.ElementTree(document).write(traversal_path, encoding="utf-8")
        return traversal_path

    @staticmethod
    def _solution_candidates(repo_path: Path) -> list[Path]:
        return sorted(repo_path.glob("*.sln")) + sorted(repo_path.glob("*.slnx"))

    @staticmethod
    def _infer_owning_projects(
        repo_path: Path, changed_files: tuple[str, ...]
    ) -> list[Path]:
        owning_projects: list[Path] = []
        for relative_file in changed_files:
            changed_path = repo_path / relative_file
            if changed_path.suffix.lower() == ".csproj" and changed_path.is_file():
                owning_projects.append(changed_path)
                continue

            current = (repo_path / relative_file).parent
            while current != repo_path and repo_path in current.parents:
                projects = sorted(current.glob("*.csproj"))
                if projects:
                    owning_projects.extend(projects)
                    break
                current = current.parent

        return list(dict.fromkeys(owning_projects))

    @staticmethod
    def _is_test_project(project: Path) -> bool:
        stem = project.stem.lower()
        if stem.endswith((".tests", ".test", "tests")) or ".tests." in stem:
            return True

        try:
            project_text = project.read_text(encoding="utf-8-sig")
        except OSError:
            return False

        return "<istestproject>true</istestproject>" in "".join(
            project_text.lower().split()
        ) or "microsoft.net.test.sdk" in project_text.lower()

    @classmethod
    def _infer_test_projects(
        cls, repo_path: Path, owning_projects: list[Path],
        references: dict[Path, set[Path]] | None = None,
    ) -> list[Path]:
        test_projects: list[Path] = []
        references = references if references is not None else cls._reference_graph(repo_path)
        owners = {p.resolve() for p in owning_projects}
        matched = set()
        for project in references:
            if not cls._is_test_project(project):
                continue
            covered = owners & cls._dependencies([project], references)
            if covered:
                test_projects.append(project)
                matched.update(covered)
        for owning_project in owning_projects:
            if owning_project.resolve() in matched:
                continue
            if cls._is_test_project(owning_project):
                test_projects.append(owning_project)
                continue

            parent = owning_project.parent.parent
            stem = owning_project.stem
            patterns = [f"{stem}.Tests*", f"{stem}.Test*"]
            if "." in stem:
                prefix = stem.rsplit(".", 1)[0]
                patterns.extend([f"{prefix}.Tests*", f"{prefix}.Test*"])
            for pattern in patterns:
                for candidate_dir in sorted(parent.glob(pattern)):
                    test_projects.extend(
                        p for p in sorted(candidate_dir.glob("*.csproj"))
                        if cls._is_test_project(p)
                    )
        return list(dict.fromkeys(test_projects))

    @staticmethod
    def _dependencies(projects: list[Path], graph: dict[Path, set[Path]]) -> set[Path]:
        pending, visited = list(projects), set()
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            pending.extend(graph.get(current, set()) - visited)
        return visited

    @staticmethod
    def _reference_graph(repo_path: Path) -> dict[Path, set[Path]]:
        root = repo_path.resolve()
        projects = [
            p.resolve() for p in sorted(repo_path.rglob("*.csproj"))
            if p.resolve().is_relative_to(root)
            and not set(p.relative_to(repo_path).parts) & {
                ".git", "bin", "obj", ".experiment_artifacts", "node_modules", "packages",
            }
        ]
        references: dict[Path, set[Path]] = {}
        for project in projects:
            try:
                document = ET.parse(project)
            except (OSError, ET.ParseError) as error:
                logger.warning("Cannot inspect project references in %s: %s", project, error)
                continue
            references[project] = {
                (project.parent / element.get("Include", "").replace("\\", "/")).resolve()
                for element in document.iter()
                if element.tag.rsplit("}", 1)[-1] == "ProjectReference"
                and element.get("Include") and "$(" not in element.get("Include", "")
            }
        return references
