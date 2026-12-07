from __future__ import annotations

import ast
import hashlib
import io
import json
import logging
import math
import re
import subprocess
import tokenize
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

import lizard
import tree_sitter_c_sharp
import tree_sitter_java
from tree_sitter import Language, Node, Parser

from src.evaluation.metrics.csharp_source_parser import CSharpSourceParser

logger = logging.getLogger(__name__)
PROTOCOL = "source-functions-v2"
_CALLABLES = {
    "method_declaration",
    "constructor_declaration",
    "local_function_statement",
    "operator_declaration",
    "conversion_operator_declaration",
    "accessor_declaration",
}


@dataclass(frozen=True)
class SourceView:
    source: str
    without_comments: str
    snippets: list[str]
    snippets_without_comments: list[str]
    parser: dict | None = None
    analysis_source: str | None = None


def source_view(
    filename: str, source: str, *, csharp_parser: CSharpSourceParser | None = None
) -> SourceView:
    if any(line.startswith("### FILE: ") for line in source.splitlines()):
        raise ValueError(
            "Synthetic file markers are not source; pass files separately."
        )
    suffix = Path(filename).suffix.lower()
    data = source.encode("utf-8")
    masked = bytearray(data)
    spans: list[tuple[int, int]] = []
    comments: list[tuple[int, int]] = []
    inactive: list[tuple[int, int]] = []
    parser_details = None
    if suffix == ".py":
        tree = ast.parse(source, filename=filename)
        lines = data.splitlines(keepends=True)
        text_lines = source.splitlines()
        offsets = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        for item in tokenize.generate_tokens(io.StringIO(source).readline):
            if item.type == tokenize.COMMENT:
                row, column = item.start
                start = offsets[row - 1] + len(
                    text_lines[row - 1][:column].encode("utf-8")
                )
                comments.append((start, start + len(item.string.encode("utf-8"))))

        def walk_python(node: ast.AST) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno is not None and node.end_col_offset is not None
                spans.append(
                    (
                        offsets[node.lineno - 1] + node.col_offset,
                        offsets[node.end_lineno - 1] + node.end_col_offset,
                    )
                )
            else:
                for child in ast.iter_child_nodes(node):
                    walk_python(child)

        walk_python(tree)
    elif suffix == ".cs" and csharp_parser is not None:
        parsed = csharp_parser.parse(filename, source)
        spans = parsed["callables"]
        comments = parsed["comments"]
        inactive = parsed["inactive"]
        parser_details = parsed["instrument"]
    elif suffix in {".java", ".cs"}:
        grammar = tree_sitter_java if suffix == ".java" else tree_sitter_c_sharp
        root = Parser(Language(grammar.language())).parse(data).root_node
        if root.has_error:
            errors = []
            pending = [root]
            while pending and len(errors) < 10:
                node = pending.pop()
                if node.is_error or node.is_missing:
                    errors.append(f"{node.type}@{node.start_point.row + 1}:{node.start_point.column + 1}")
                pending.extend(reversed(node.children))
            raise ValueError(
                f"Parser unavailable for {filename}: {grammar.__name__} "
                f"{version('tree-sitter-c-sharp' if suffix == '.cs' else 'tree-sitter-java')}; "
                f"{', '.join(errors)}. Parser rejection alone does not establish invalid source."
            )
        parser_details = {
            "name": grammar.__name__,
            "version": version("tree-sitter-c-sharp" if suffix == ".cs" else "tree-sitter-java"),
        }

        def walk(node: Node, inside_callable: bool = False) -> None:
            if node.type in {"comment", "line_comment", "block_comment"}:
                comments.append((node.start_byte, node.end_byte))
                return
            is_callable = (
                node.type in _CALLABLES and node.child_by_field_name("body") is not None
            )
            if is_callable and not inside_callable:
                spans.append((node.start_byte, node.end_byte))
            for child in node.children:
                walk(child, inside_callable or is_callable)

        walk(root)
    else:
        raise ValueError(f"No registered source-metric parser for {filename}.")
    for start, end in comments:
        masked[start:end] = bytes(
            byte if byte in (10, 13) else 32 for byte in data[start:end]
        )
    analysis = bytearray(masked)
    for start, end in inactive:
        analysis[start:end] = bytes(
            byte if byte in (10, 13) else 32 for byte in data[start:end]
        )
    return SourceView(
        source,
        masked.decode("utf-8"),
        [data[start:end].decode("utf-8") for start, end in spans],
        [masked[start:end].decode("utf-8") for start, end in spans],
        parser_details,
        analysis.decode("utf-8"),
    )


def measure_complexity(
    sources: dict[str, str], *, csharp_parser: CSharpSourceParser | None = None
) -> dict:
    analyzer = lizard.FileAnalyzer(lizard.get_extensions(["cognitive"]))
    files = []
    for filename, code in sorted(sources.items()):
        view = source_view(filename, code, csharp_parser=csharp_parser)
        result = analyzer.analyze_source_code(
            filename, view.analysis_source
            if view.analysis_source is not None else view.without_comments
        )
        functions = [
            {
                "name": item.long_name,
                "start_line": item.start_line,
                "end_line": item.end_line,
                "cyclomatic_complexity": item.cyclomatic_complexity,
                "cognitive_complexity": item.cognitive_complexity,
            }
            for item in result.function_list
        ]
        files.append(
            {
                "path": filename,
                "source_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
                "nloc": result.nloc,
                "functions": functions,
                "parser": view.parser,
            }
        )
    return {
        "protocol": PROTOCOL,
        "instrument": f"lizard-{version('lizard')}+cognitive",
        "comments": "syntax-masked; strings preserved; library comment directives disabled",
        "aggregation": "sum of per-function scores; files analyzed independently",
        "cyclomatic_complexity": sum(
            f["cyclomatic_complexity"] for file in files for f in file["functions"]
        ),
        "cognitive_complexity": sum(
            f["cognitive_complexity"] for file in files for f in file["functions"]
        ),
        "files": files,
    }


@dataclass(frozen=True)
class BuseWeimerModel:
    java: Path
    jar: Path
    jar_sha256: str
    source_url: str
    timeout_seconds: int = 120
    csharp_parser: CSharpSourceParser | None = None

    @classmethod
    def from_config(cls, path: Path) -> BuseWeimerModel:
        config = json.loads(path.read_bytes())

        def local(name: str) -> Path:
            value = Path(config[name])
            return (
                (path.parent / value).resolve()
                if not value.is_absolute()
                else value.resolve()
            )

        model = cls(
            local("java"), local("jar"), config["jar_sha256"], config["source_url"],
            csharp_parser=CSharpSourceParser.from_config(config["csharp_parser"], path.parent)
            if config.get("csharp_parser") is not None else None,
        )
        if not model.java.is_file() or not model.jar.is_file():
            raise ValueError("Buse-Weimer Java executable or model JAR is missing.")
        if hashlib.sha256(model.jar.read_bytes()).hexdigest() != model.jar_sha256:
            raise ValueError("Buse-Weimer JAR differs from the registered SHA-256.")
        return model

    def predict(self, snippets: list[str]) -> list[float]:
        if not snippets:
            return []
        if any(
            line.strip() == "###"
            for snippet in snippets
            for line in snippet.splitlines()
        ):
            raise ValueError(
                "Source collides with the Buse-Weimer batch transport delimiter."
            )
        result = subprocess.run(
            [
                str(self.java),
                "-Dfile.encoding=UTF-8",
                "-cp",
                str(self.jar),
                "raykernel.apps.readability.eval.Main",
            ],
            input="\n###\n".join(snippets) + "\n###\n",
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=self.timeout_seconds,
        )
        if result.stderr.strip():
            logger.warning("Buse-Weimer diagnostic: %s", result.stderr.strip())
        scores = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if not line or re.fullmatch(
                r"\*\*\* Readability Metric [0-9.]+ \*\*\*", line
            ):
                continue
            try:
                score = float(line)
            except ValueError as error:
                raise ValueError(f"Unexpected Buse-Weimer output: {line}") from error
            if not math.isfinite(score) or not 0 <= score <= 1:
                raise ValueError(f"Invalid Buse-Weimer probability: {line}")
            scores.append(score)
        if len(scores) != len(snippets):
            raise ValueError(
                f"Buse-Weimer returned {len(scores)} scores for {len(snippets)} snippets."
            )
        return scores


def measure_readability(sources: dict[str, str], model: BuseWeimerModel | None) -> dict:
    if model is None:
        reason = (
            "Authentic Buse-Weimer model not configured; no heuristic substitution."
        )
        logger.warning(reason)
        return {
            "protocol": PROTOCOL,
            "buse_weimer": None,
            "without_comments_debug": None,
            "status": "unavailable",
            "reason": reason,
        }
    units = []
    parsers = {}
    for filename, source in sorted(sources.items()):
        view = source_view(filename, source, csharp_parser=getattr(model, "csharp_parser", None))
        parsers[filename] = view.parser
        units.extend(
            (filename, original, masked)
            for original, masked in zip(
                view.snippets, view.snippets_without_comments, strict=True
            )
        )
    with_comments = model.predict([item[1] for item in units])
    without_comments = model.predict([item[2] for item in units])
    return {
        "protocol": PROTOCOL,
        "status": "measured" if units else "no_callable_units",
        "buse_weimer": sum(with_comments) / len(with_comments)
        if with_comments
        else None,
        "without_comments_debug": sum(without_comments) / len(without_comments)
        if without_comments
        else None,
        "instrument": {
            "model": "Buse-Weimer Readability Metric; bundled raykernel scorer, not Scalabrino",
            "jar_sha256": model.jar_sha256,
            "source_url": model.source_url,
            "aggregation": "equal-weight mean of outer callable snippets; synthetic file markers excluded",
            "comment_ablation": "replace comment bytes with spaces; preserve line breaks and code positions",
            "m1_component": False,
            "validation_domain": "Java snippets",
            "application": "Java-domain"
            if all(Path(path).suffix == ".java" for path in sources)
            else "exploratory cross-language transfer",
        },
        "units": [
            {
                "path": item[0],
                "unit_index": index,
                "with_comments": with_comments[index],
                "without_comments_debug": without_comments[index],
            }
            for index, item in enumerate(units)
        ],
        "source_parsers": parsers,
    }
