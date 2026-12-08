"""Native javac symbol-bound dependency evidence, with no lexical fallback.

Only explicit source methods/constructors are callable units. Lambda bodies are
attributed to enclosing methods; initializer references contribute file evidence.
Virtual calls bind to their static compiler target; reflective runtime targets
are outside this static scope. Context sources resolve symbols but are not units.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Literal

from src.evaluation.metrics.structural import canonical_hash
from src.models.dependency_metrics import DependencyGraph

PARSER = Path(__file__).resolve().parents[3] / "tools" / "JavaDependencyParser" / "DependencyParser.java"
IDENTITY = "maven-module|canonical-source-path|binary-qualified-owner#name(erased-parameter-types)"


def compile_java_dependency_parser(jdk: Path, output: Path) -> dict:
    """Build in an explicitly supplied directory, leaving installed tools intact."""
    output.mkdir(parents=True, exist_ok=True)
    executable = jdk / "bin" / ("javac.exe" if os.name == "nt" else "javac")
    command = [str(executable), "-encoding", "UTF-8", "-d", str(output)]
    if (jdk / "lib" / "tools.jar").exists():
        command += ["-classpath", str(jdk / "lib" / "tools.jar")]
    subprocess.run(
        [*command, str(PARSER)],
        check=True, capture_output=True, text=True, timeout=120,
    )
    return {
        "source_sha256": hashlib.sha256(PARSER.read_bytes()).hexdigest(),
        "adapter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "classes_sha256": canonical_hash({
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(output.glob("*.class"))
        }),
        "javac_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        "java_sha256": hashlib.sha256((jdk / "bin" / ("java.exe" if os.name == "nt" else "java")).read_bytes()).hexdigest(),
        "platform_sha256": {
            name: hashlib.sha256(jdk.joinpath(*name.split("/")).read_bytes()).hexdigest()
            for name in ("lib/ct.sym", "lib/modules", "lib/tools.jar", "jre/lib/rt.jar")
            if jdk.joinpath(*name.split("/")).exists()
        },
    }


def collect_java_dependencies(
    *,
    jdk: Path,
    parser_classes: Path,
    output: Path,
    sources: dict[str, Path],
    modules: dict[str, str],
    retained: set[str],
    compiler_options: list[str],
    context: dict,
    retained_context: set[str] | None = None,
) -> dict:
    """Analyze one exact compiler context; preserve errors and raw native evidence."""
    if set(sources) != set(modules) or not retained <= sources.keys():
        raise ValueError("Every compiler source needs a module; retained files must be sources.")
    output.mkdir(parents=True, exist_ok=True)
    manifest = output / "sources.tsv"
    global_retained = retained | (retained_context or set())
    if not global_retained <= sources.keys():
        raise ValueError("Retained context files must be compiler sources.")
    manifest.write_text("".join(
        f"{path.resolve()}\t{name}\t{modules[name]}\t{str(name in retained).lower()}\t{str(name in global_retained).lower()}\n"
        for name, path in sorted(sources.items())
    ), encoding="utf-8")
    raw = output / "native.json"
    classpath = [str(parser_classes.resolve())]
    if (jdk / "lib" / "tools.jar").exists():
        classpath.append(str(jdk / "lib" / "tools.jar"))
    command = [
        str(jdk / "bin" / ("java.exe" if os.name == "nt" else "java")),
        "-cp", os.pathsep.join(classpath), "DependencyParser",
        str(manifest.resolve()), str(raw.resolve()), *compiler_options,
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=600)
    (output / "process.json").write_text(json.dumps({
        "command": command, "exit_code": result.returncode,
        "stdout": result.stdout, "stderr": result.stderr,
    }, indent=2), encoding="utf-8")
    if result.returncode:
        native = {
            "version": "javac-dependencies-v1", "coverage": "unavailable",
            "units": [], "dependencies": [], "shared_resources": [],
            "file_dependencies": [], "file_resources": [], "analyzed_files": [],
            "gaps": [{"reason": f"Native compiler process failed ({result.returncode}): {result.stderr}"}],
            "diagnostics": [],
        }
    else:
        native = json.loads(raw.read_text(encoding="utf-8"))
    native["instrument_sha256"] = hashlib.sha256(PARSER.read_bytes()).hexdigest()
    native["adapter_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    native["context"] = context
    native["context_sha256"] = canonical_hash(context)
    (output / "evidence.json").write_text(json.dumps(native, indent=2), encoding="utf-8")
    return native


def java_dependency_graph(
    native: dict,
    *,
    sources: dict[str, str],
    modules: dict[str, str],
    unit_kind: Literal["callable", "file"],
    configuration_sha256: str,
    module_definition_sha256: str,
    measurement_extent: Literal["selected_files", "whole_project"] = "whole_project",
) -> DependencyGraph:
    """Project native symbols to the common graph; failed attribution is nonnumeric."""
    if set(sources) != set(modules):
        raise ValueError("Measured sources require exact module membership.")
    complete = native["coverage"] == "complete" and set(native["analyzed_files"]) == set(sources)
    gaps = list(native["gaps"])
    if not complete and not gaps:
        gaps.append({"reason": "Compiler did not analyze the complete retained source inventory."})
    if unit_kind == "file":
        units = [{"unit_id": path, "kind": "file", "path": path, "module_id": modules[path]} for path in sorted(sources)]
        links, resources = native["file_dependencies"], native["file_resources"]
        gaps = [{key: value for key, value in gap.items() if key != "source"} for gap in gaps]
    else:
        units, links, resources = native["units"], native["dependencies"], native["shared_resources"]
    # Do not expose partial numeric-looking relationships from failed attribution.
    if not complete:
        links, resources = [], None
        if unit_kind == "callable":
            units = []
            gaps = [{key: value for key, value in gap.items() if key != "source"} for gap in gaps]
    return DependencyGraph(
        language="java", instrument="javac-trees", instrument_version=native["instrument_sha256"],
        configuration_sha256=configuration_sha256, identity_strategy=IDENTITY,
        module_definition_sha256=module_definition_sha256, dependency_basis="semantic",
        unit_kind=unit_kind, source_role="production", measurement_extent=measurement_extent,
        files=[{
            "path": path, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "loc": len(text.splitlines()),
        } for path, text in sorted(sources.items())],
        analyzed_files=sorted(set(native["analyzed_files"]) & sources.keys()),
        units=units, dependencies=links, coverage="complete" if complete else "unavailable",
        gaps=gaps, shared_resources=resources,
    )


def merge_java_dependency_evidence(contexts: list[dict]) -> dict:
    """Merge independently attributed Maven modules, preserving cross-module IDs."""
    if not contexts:
        raise ValueError("At least one compiler context is required.")
    instruments = {item["instrument_sha256"] for item in contexts}
    if len(instruments) != 1:
        raise ValueError("Compiler contexts used different instruments.")
    units: dict[str, dict] = {}
    gaps = []
    for item in contexts:
        gaps.extend(item["gaps"])
        for unit in item["units"]:
            previous = units.setdefault(unit["unit_id"], unit)
            if previous != unit:
                gaps.append({"reason": "Conflicting compiler source identity.", "path": unit["path"]})
    merged = {
        "version": "javac-dependencies-v1",
        "instrument_sha256": next(iter(instruments)),
        "coverage": "complete" if all(item["coverage"] == "complete" for item in contexts) and not gaps else "unavailable",
        "units": sorted(units.values(), key=lambda unit: unit["unit_id"]),
        "analyzed_files": sorted({path for item in contexts for path in item["analyzed_files"]}),
        "gaps": gaps,
        "diagnostics": [diagnostic for item in contexts for diagnostic in item["diagnostics"]],
        "contexts": [{"context": item["context"], "context_sha256": item["context_sha256"]} for item in contexts],
    }
    for key in ("dependencies", "file_dependencies"):
        pairs = {(edge["source"], edge["target"]) for item in contexts for edge in item[key]}
        merged[key] = [{"source": source, "target": target} for source, target in sorted(pairs)]
    for key in ("shared_resources", "file_resources"):
        resources: dict[str, set[str]] = {}
        for item in contexts:
            for resource in item[key]:
                resources.setdefault(resource["resource_id"], set()).update(resource["users"])
        merged[key] = [{"resource_id": identity, "users": sorted(users)} for identity, users in sorted(resources.items())]
    return merged
