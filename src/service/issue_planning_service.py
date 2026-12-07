from __future__ import annotations

import ast
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Literal

from src.llm_client.multi_model_llm_client import MultiModelLLMClient
from src.models.issue_planning import (
    GroundedImplementationPlan,
    IssueDiscussion,
    IssueUnderstanding,
)
from src.models.utility_decisions import SemanticReview
from src.service.ast_context_service import (
    AstContextService,
    AstScope,
    declaration_signature_at,
)
from src.service.localizer.ast.python_symbol_extractor import PythonSymbolExtractor
from src.service.localizer.ast.regex_symbol_extractor import RegexSymbolExtractor
from src.service.localizer.utils import extract_focus_symbols
from src.service.swe_knowledge_base_service import SweKnowledgeBase
from src.service.utility_llm_service import UtilityLlmService

logger = logging.getLogger(__name__)


class IssuePlanningService:
    """Ground issue understanding and edit ownership in evidence and baseline code."""

    def __init__(self, kb: SweKnowledgeBase, llm_client: MultiModelLLMClient) -> None:
        self.kb = kb
        self.llm_client = llm_client
        self._utility = UtilityLlmService(llm_client)

    def understand(self, discussion: IssueDiscussion) -> IssueUnderstanding:
        taxonomy = [
            {"nfr_id": node.id, "name": node.name, "description": node.description}
            for node in sorted(self.kb.get_all_nfrs(), key=lambda node: node.id)
        ]
        if not taxonomy:
            raise ValueError(
                "NFR discovery requires a populated knowledge-base taxonomy."
            )
        try:
            result = self._utility.complete(
                "issue_understanding",
                IssueUnderstanding,
                {"nfr_taxonomy": taxonomy, "issue_evidence": discussion.model_dump()},
            )
            known_sources = {source.source_id for source in discussion.evidence}
            claims = [
                claim
                for field in type(result.summary).model_fields
                for claim in getattr(result.summary, field)
            ]
            for claim in [*claims, *result.nfr_discovery]:
                if not set(claim.evidence_ids) <= known_sources:
                    raise ValueError(
                        "Issue understanding cites evidence that was not supplied."
                    )
            known_nfrs = {node["nfr_id"] for node in taxonomy}
            if any(item.nfr_id not in known_nfrs for item in result.nfr_discovery):
                raise ValueError(
                    "Issue understanding invented an NFR outside the knowledge base."
                )
            requirement_ids = [
                item.requirement_id for item in result.summary.requirements
            ]
            if len(set(requirement_ids)) != len(requirement_ids):
                raise ValueError("Issue summary contains duplicate requirement IDs.")
            if len({item.nfr_id for item in result.nfr_discovery}) != len(
                result.nfr_discovery
            ):
                raise ValueError(
                    "Issue understanding contains duplicate NFR endorsements."
                )
            logger.info(
                "Discovered %s evidence-backed NFRs and %s requirements",
                len(result.nfr_discovery),
                len(requirement_ids),
            )
            return result
        except Exception:
            logger.exception(
                "Evidence-backed issue understanding failed; code generation is blocked"
            )
            raise

    @staticmethod
    def repository_context(
        code_by_file: dict[str, str], max_chars: int = 24000, *, query: str = "",
        priority_files: list[str] | None = None,
    ) -> dict[str, Any]:
        if not code_by_file:
            raise ValueError("Grounded planning requires baseline source files.")
        ast_service = AstContextService()
        context: dict[str, Any] = {}
        outlines: dict[str, list[AstScope]] = {}
        symbol_inventory: dict[str, list[str]] = {}
        focus = {symbol.lower() for symbol in extract_focus_symbols(query)}
        pattern = (
            re.compile(r"\b(?:" + "|".join(re.escape(term) for term in sorted(focus)) + r")\b", re.I)
            if focus else None
        )
        priority = set(priority_files or [])
        for path in sorted(code_by_file, key=lambda path: (path not in priority, path)):
            code = code_by_file[path]
            lines = code.splitlines()
            outline = ast_service.describe_outline(path, code, max_declarations=None)
            scopes = outline.declarations
            if not outline.available and Path(path).suffix == ".py":
                try:
                    tree = ast.parse(code)
                    scopes = [
                        AstScope(
                            node_type=type(node).__name__,
                            name=node.name,
                            start_line=node.lineno,
                            end_line=node.end_lineno or node.lineno,
                        )
                        for node in ast.walk(tree)
                        if isinstance(
                            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                        )
                    ]
                except SyntaxError as error:
                    logger.warning(
                        "Cannot build Python baseline outline for %s: %s", path, error
                    )
            outlines[path] = scopes
            extractor = (
                PythonSymbolExtractor()
                if Path(path).suffix == ".py"
                else RegexSymbolExtractor()
            )
            symbols = sorted(
                {scope.name.lower() for scope in scopes if scope.name}
                | extractor.extract(Path(path), code).definitions
            )
            symbol_inventory[path] = symbols
            entry: dict[str, Any] = {
                "sha256": hashlib.sha256(code.encode()).hexdigest(),
                "line_count": max(1, len(lines)),
                "declarations": [],
                "symbols": [],
                "omitted_symbols": len(symbols),
                "outline_available": outline.available,
                "outline_error": outline.error,
                "omitted_declarations": len(scopes),
                "source_excerpt": "",
                "source_ranges": [],
                "omitted_source_lines": len(lines),
            }
            context[path] = entry
        remaining = max_chars - len(json.dumps(context))
        if remaining < 0:
            raise ValueError(
                "Baseline file inventory exceeds the planning context budget."
            )
        weights = [4 if path in priority else 1 for path in context]
        for index, (path, entry) in enumerate(context.items()):
            allocation = remaining * weights[index] // sum(weights[index:])
            lines = code_by_file[path].splitlines()
            limit = len(json.dumps(context)) + allocation
            name_scores = {
                id(scope): max(
                    (
                        2 if (scope.name or "").lower() == term else
                        1 if len(term) >= 4 and term in (scope.name or "").lower() else 0
                        for term in focus
                    ),
                    default=0,
                )
                for scope in outlines[path]
            }

            def relevance(scope: AstScope) -> tuple[int, int, int, int]:
                header = scope.header or declaration_signature_at(lines, scope.start_line)
                body = lines[scope.start_line - 1:scope.end_line]
                return (
                    name_scores[id(scope)] + max(
                        (
                            name_scores[id(owner)] for owner in outlines[path]
                            if owner.start_line <= scope.start_line
                            and scope.end_line <= owner.end_line
                            and owner is not scope
                        ),
                        default=0,
                    ),
                    len(set(pattern.findall(header.lower()))) if pattern else 0,
                    max((len(set(pattern.findall(line.lower()))) for line in body), default=0)
                    if pattern else 0,
                    -(scope.end_line - scope.start_line),
                )

            ranked = sorted(outlines[path], key=lambda scope: (*relevance(scope), -scope.start_line), reverse=True)
            declaration_limit = len(json.dumps(context)) + allocation // 3
            for scope in ranked:
                declaration = {
                    **scope.to_dict(),
                    "signature": scope.header or declaration_signature_at(lines, scope.start_line),
                }
                entry["declarations"].append(declaration)
                entry["omitted_declarations"] -= 1
                if len(json.dumps(context)) > declaration_limit:
                    entry["declarations"].pop()
                    entry["omitted_declarations"] += 1

            containers = {
                "class_declaration", "class_definition", "ClassDef",
                "interface_declaration", "struct_declaration", "enum_declaration",
                "record_declaration", "record_struct_declaration",
                "namespace_declaration", "file_scoped_namespace_declaration",
            }
            bodies = [scope for scope in ranked if scope.node_type not in containers]
            bodies = [
                scope for scope in bodies
                if not any(
                    scope.start_line < other.start_line <= other.end_line < scope.end_line
                    for other in bodies
                )
            ]
            if not bodies:
                bodies = ranked or [AstScope("file", None, 1, len(lines))]
            selected_lines: set[int] = set()

            def include_source_lines(proposed: set[int], source_limit: int) -> bool:
                ordered = sorted(proposed)
                ranges: list[dict[str, int]] = []
                for number in ordered:
                    if ranges and number == ranges[-1]["end_line"] + 1:
                        ranges[-1]["end_line"] = number
                    else:
                        ranges.append({"start_line": number, "end_line": number})
                previous = (
                    entry["source_excerpt"], entry["source_ranges"],
                    entry["omitted_source_lines"],
                )
                entry["source_excerpt"] = "\n".join(
                    f"L{number}: {lines[number - 1]}" for number in ordered
                )
                entry["source_ranges"] = ranges
                entry["omitted_source_lines"] = len(lines) - len(proposed)
                if len(json.dumps(context)) > source_limit:
                    (
                        entry["source_excerpt"], entry["source_ranges"],
                        entry["omitted_source_lines"],
                    ) = previous
                    return False
                return True

            for body_index, scope in enumerate(bodies):
                available = limit - len(json.dumps(context))
                if available <= 0:
                    break
                scope_lines = range(scope.start_line, scope.end_line + 1)
                complete = selected_lines | set(scope_lines)
                if include_source_lines(complete, limit):
                    selected_lines = complete
                    continue
                # Leave room for another declaration when a large method needs a window.
                body_limit = len(json.dumps(context)) + (
                    available // 2 if body_index + 1 < len(bodies) else available
                )
                anchor = max(
                    scope_lines,
                    key=lambda line: len(set(pattern.findall(lines[line - 1].lower())))
                    if pattern else 0,
                    default=scope.start_line,
                )
                ordered_lines = sorted(scope_lines, key=lambda line: (abs(line - anchor), line))
                for line in ordered_lines:
                    if line in selected_lines or not 1 <= line <= len(lines):
                        continue
                    proposed = selected_lines | {line}
                    if not include_source_lines(proposed, body_limit):
                        break
                    selected_lines = proposed
            for symbol in sorted(
                symbol_inventory[path], key=lambda name: (name not in focus, name)
            ):
                entry["symbols"].append(symbol)
                entry["omitted_symbols"] -= 1
                if len(json.dumps(context)) > limit:
                    entry["symbols"].pop()
                    entry["omitted_symbols"] += 1
            if lines and not entry["source_excerpt"]:
                raise ValueError(f"Planning context budget cannot include source evidence for {path}.")
            remaining = max_chars - len(json.dumps(context))
        if len(json.dumps(context)) > max_chars:
            raise ValueError(
                "Baseline context exceeded the configured planning budget."
            )
        return context

    @staticmethod
    def validate_implementation(
        plan: GroundedImplementationPlan,
        understanding: IssueUnderstanding,
        repository_context: dict[str, Any],
        *,
        llm_client: MultiModelLLMClient | None = None,
        semantic_review_policy: Literal["advisory", "strict"] = "strict",
    ) -> SemanticReview:
        requirements = {
            item.requirement_id for item in understanding.summary.requirements
        }
        steps = {step.step_id: step for step in plan.implementation_plan}
        if len(steps) != len(plan.implementation_plan):
            raise ValueError("Implementation plan contains duplicate step IDs.")
        covered: set[str] = set()
        for step in plan.implementation_plan:
            if step.target_file not in repository_context:
                raise ValueError(
                    f"Implementation plan targets an ungrounded file: {step.target_file}"
                )
            entry = repository_context[step.target_file]
            if not 1 <= step.start_line <= step.end_line <= entry["line_count"]:
                raise ValueError(
                    f"Invalid baseline line range for step {step.step_id}."
                )
            if step.action == "create" and step.start_line != step.end_line:
                raise ValueError(
                    "New declarations require one insertion anchor, owned by one chunk."
                )
            if not set(step.requirement_ids) <= requirements:
                raise ValueError("Implementation plan references unknown requirements.")
            covered.update(step.requirement_ids)
            if (
                step.step_id in step.depends_on
                or not set(step.depends_on) <= steps.keys()
            ):
                raise ValueError("Implementation plan has invalid dependencies.")
        if covered != requirements:
            raise ValueError("Implementation plan leaves issue requirements uncovered.")
        visited: set[str] = set()
        visiting: set[str] = set()

        def visit(step_id: str) -> None:
            if step_id in visiting:
                raise ValueError("Implementation plan contains a dependency cycle.")
            if step_id in visited:
                return
            visiting.add(step_id)
            for dependency in steps[step_id].depends_on:
                visit(dependency)
            visiting.remove(step_id)
            visited.add(step_id)

        for step_id in steps:
            visit(step_id)
        review = UtilityLlmService(llm_client).complete(
            "implementation_plan_review",
            SemanticReview,
            {
                "plan": plan.model_dump(),
                "issue_understanding": understanding.model_dump(),
                "baseline_context": repository_context,
            },
        )
        if not review.approved and semantic_review_policy == "strict":
            raise ValueError(
                "Implementation plan semantic review rejected: "
                + "; ".join(review.concerns)
            )
        return review
