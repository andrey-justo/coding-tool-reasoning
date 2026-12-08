import json
import logging
from typing import List, Optional, Tuple

from pydantic import ValidationError

from src.llm_client.multi_model_llm_client import MultiModelLLMClient
from src.models.intent_planning_result import IntentPlanningResult
from src.models.issue_planning import (
    GroundedImplementationPlan,
    ImplementationStep,
    IssueDiscussion,
    IssueUnderstanding,
)
from src.models.swe_config import SweMcpConfig
from src.models.utility_decisions import SemanticReview
from src.service.issue_discussion_service import IssueDiscussionService
from src.service.issue_planning_service import IssuePlanningService
from src.service.language_detection import infer_language_from_text
from src.service.swe_knowledge_base_service import SweKnowledgeBase
from src.service.utility_llm_service import UtilityLlmService

logger = logging.getLogger(__name__)


class IntentPlanner:
    """Stage 1 planner: intent extraction + action planning.

    This component corresponds to the "Intent Extractor" and
    "Intent Action" blocks in the Plan4Code poster, but uses the
    existing SWE knowledge base rather than a separate ontology graph.
    """

    def __init__(
        self,
        kb: SweKnowledgeBase,
        llm_client: Optional[MultiModelLLMClient] = None,
        config: Optional[SweMcpConfig] = None,
    ) -> None:
        self.kb = kb
        self.llm_client = llm_client or MultiModelLLMClient()
        self.config = config or SweMcpConfig()

    # ------------------------- public API -------------------------
    def plan(
        self,
        problem_description: str,
        target_language: Optional[str] = None,
        nfr_focus: Optional[List[str]] = None,
        user_prompt_data: Optional[str] = None,
        issue_discussion: Optional[IssueDiscussion] = None,
        baseline_code_by_file: Optional[dict[str, str]] = None,
        target_file_hints: Optional[List[str]] = None,
    ) -> IntentPlanningResult:
        """Create a knowledge-base-guided high-level plan for a code change.

        - First, infer / normalize the NFR focus (Intent Extractor)
        - Then, call the LLM with Chain-of-Thought style instructions and
          a RAG-style summary of the SWE knowledge base (Intent Action)
        """
        if nfr_focus:
            raise ValueError(
                "NFR focus must be inferred from request evidence; manual overrides are not supported."
            )

        effective_target_language = target_language
        if (
            not effective_target_language
            and self.config.planning.infer_target_language_when_missing
        ):
            effective_target_language = self._infer_target_language(problem_description)

        understanding = None
        baseline_context = {}
        planning_service = IssuePlanningService(self.kb, self.llm_client)
        evidence = issue_discussion or IssueDiscussionService().build(
            {"title": "Maintenance request", "body": problem_description}, []
        )
        if issue_discussion is not None:
            baseline_context = planning_service.repository_context(
                baseline_code_by_file or {},
                query="\n".join(
                    [issue_discussion.title, *(item.body for item in issue_discussion.evidence)]
                ),
                priority_files=target_file_hints,
            )
        discovery = planning_service.understand(evidence)
        if issue_discussion is not None:
            understanding = discovery
        resolved_ids = [item.nfr_id for item in discovery.nfr_discovery]
        effective_nfr_focus, resolved_ids = self._expand_nfr_candidates_via_knowledge_base(
            focus=[self.kb.nodes[node_id].name or node_id for node_id in resolved_ids],
            resolved_ids=resolved_ids,
        )

        steps, llm_prompt, llm_raw_response, implementation_plan, reviews = (
            self._generate_steps_with_llm(
                problem_description=problem_description,
                target_language=effective_target_language,
                nfr_focus=effective_nfr_focus,
                resolved_nfr_ids=resolved_ids,
                user_prompt_data=user_prompt_data,
                understanding=understanding,
                baseline_context=baseline_context,
                baseline_code_by_file=baseline_code_by_file,
                target_file_hints=target_file_hints,
            )
        )

        return IntentPlanningResult(
            nfr_focus=effective_nfr_focus,
            resolved_nfr_ids=resolved_ids,
            high_level_steps=steps,
            inferred_target_language=effective_target_language,
            llm_prompt=llm_prompt,
            llm_raw_response=llm_raw_response,
            issue_summary=discovery.summary,
            issue_discussion=evidence,
            nfr_discovery=discovery.nfr_discovery,
            nfr_discovery_source="issue_evidence" if issue_discussion else "request_evidence",
            implementation_plan=implementation_plan,
            baseline_context=baseline_context,
            implementation_plan_reviews=reviews,
            semantic_review_policy=self.config.planning.semantic_review_policy,
        )

    # ------------------------- helpers ---------------------------
    def _expand_nfr_candidates_via_knowledge_base(
        self,
        focus: List[str],
        resolved_ids: List[str],
    ) -> Tuple[List[str], List[str]]:
        """Expand inferred intents by traversing NFR-to-NFR knowledge base links.

        Some NFR candidates imply additional NFRs via linked knowledge base edges.
        This loop runs up to ``planning.max_intent_inference_loops`` and stops
        early when no new NFR candidates are discovered.
        """

        max_loops = self.config.planning.max_intent_inference_loops
        if max_loops <= 0:
            return focus, resolved_ids

        focus_seen = {f.lower() for f in focus}
        nfr_id_seen = set(resolved_ids)
        all_edges = self.kb.edges

        for _ in range(max_loops):
            new_ids: List[str] = []

            for nfr_id in list(nfr_id_seen):
                for edge in all_edges:
                    # Traverse both directions so inverse links are also useful.
                    if edge.source_id == nfr_id:
                        neighbor_id = edge.target_id
                    elif edge.target_id == nfr_id:
                        neighbor_id = edge.source_id
                    else:
                        continue

                    neighbor = self.kb.nodes.get(neighbor_id)
                    if not neighbor or neighbor.type.upper() != "NFR":
                        continue
                    if neighbor.id in nfr_id_seen:
                        continue
                    nfr_id_seen.add(neighbor.id)
                    new_ids.append(neighbor.id)

                    # Keep focus labels human-readable while preserving order.
                    preferred_label = (
                        neighbor.name or neighbor.nfr_category or neighbor.id
                    )
                    label_key = preferred_label.lower()
                    if label_key not in focus_seen:
                        focus.append(preferred_label)
                        focus_seen.add(label_key)

            if not new_ids:
                break

        return focus, list(nfr_id_seen)

    def _infer_target_language(self, text: str) -> Optional[str]:
        """Infer target language from user request text when not explicit."""
        return infer_language_from_text(text)

    def _generate_steps_with_llm(
        self,
        problem_description: str,
        target_language: Optional[str],
        nfr_focus: List[str],
        resolved_nfr_ids: List[str],
        user_prompt_data: Optional[str],
        understanding: Optional[IssueUnderstanding] = None,
        baseline_context: Optional[dict] = None,
        baseline_code_by_file: Optional[dict[str, str]] = None,
        target_file_hints: Optional[List[str]] = None,
    ) -> Tuple[List[str], str, Optional[str], List[ImplementationStep], List[SemanticReview]]:
        """Use the LLM with knowledge base RAG to propose high-level steps.

        If the LLM output cannot be parsed as JSON, we fall back to a
        deterministic default step list so the MCP tool remains robust.
        """

        knowledge_base_summary = self.kb.summarize_for_prompt(
            resolved_nfr_ids,
            depth=self.config.knowledge_base.relationship_depth,
        )
        max_steps = self.config.planning.max_steps
        utility = UtilityLlmService(
            self.llm_client, response_config=self.config.structured_responses
        )
        prompt_data = {
            "request": problem_description,
            "language": target_language or "the project",
            "Additional user prompt data": user_prompt_data,
            "nfr_focus": nfr_focus,
            "SWE knowledge-base endorsement context": knowledge_base_summary,
            "lifecycle_stages": self.config.workflow.stages or [],
            "max_steps": max_steps,
        }
        prompt = utility.render("high_level_plan", prompt_data)
        if understanding is not None:
            prompt = utility.render(
                "implementation_plan",
                {
                    **prompt_data,
                    "issue_understanding": understanding.model_dump(),
                    "baseline_declarations": baseline_context,
                },
                GroundedImplementationPlan,
            )

        raw: Optional[str] = None
        reviews: List[SemanticReview] = []
        try:
            raw = self.llm_client.chat(prompt)
            if understanding is not None:

                def validate_response(
                    response: str,
                ) -> tuple[GroundedImplementationPlan, SemanticReview]:
                    structured = utility.parse_response(response, GroundedImplementationPlan)
                    review = IssuePlanningService.validate_implementation(
                        structured,
                        understanding,
                        baseline_context or {},
                        llm_client=self.llm_client,
                        semantic_review_policy="advisory",
                    )
                    reviews.append(review)
                    return structured, review

                transport_corrections = 0
                semantic_corrections = 0
                while True:
                    transport_failure = False
                    try:
                        structured, review = validate_response(raw)
                    except ValidationError as error:
                        if transport_corrections >= self.config.structured_responses.max_corrections:
                            raise
                        transport_corrections += 1
                        transport_failure = True
                        validation_error = str(error)
                    except ValueError as error:
                        if semantic_corrections >= 1:
                            raise
                        semantic_corrections += 1
                        validation_error = str(error)
                    else:
                        if review.approved or semantic_corrections >= 1:
                            break
                        semantic_corrections += 1
                        validation_error = "; ".join(review.concerns)
                    logger.warning(
                        "Grounded plan failed validation; requesting one correction: %s",
                        validation_error,
                    )
                    if not transport_failure and baseline_code_by_file and baseline_context is not None:
                        refreshed = IssuePlanningService.repository_context(
                            baseline_code_by_file,
                            query=validation_error,
                            priority_files=target_file_hints,
                        )
                        baseline_context.clear()
                        baseline_context.update(refreshed)
                        logger.info(
                            "Refreshed bounded pinned-source planning evidence from review feedback."
                        )
                    prompt = utility.render(
                        "implementation_plan",
                        {
                            **prompt_data,
                            "issue_understanding": understanding.model_dump(),
                            "baseline_declarations": baseline_context,
                        },
                        GroundedImplementationPlan,
                    )
                    prompt += "\n" + utility.render(
                        "implementation_plan_correction",
                        {
                            "validation_error": validation_error,
                            "previous_invalid_plan": raw[:24000],
                        },
                    )
                    raw = self.llm_client.chat(prompt)
                if not review.approved:
                    message = (
                        "Implementation plan semantic review rejected: "
                        + "; ".join(review.concerns)
                    )
                    if self.config.planning.semantic_review_policy == "strict":
                        raise ValueError(message)
                    logger.warning(
                        "%s; advisory policy continues to generation and verification.",
                        message,
                    )
                return (
                    structured.high_level_steps[:max_steps],
                    prompt,
                    raw,
                    structured.implementation_plan,
                    reviews,
                )
            data = json.loads(raw)
            steps = data.get("high_level_steps") or []
            if isinstance(steps, list) and all(isinstance(s, str) for s in steps):
                # Basic sanity filter to avoid empty or trivial output.
                cleaned = [s.strip() for s in steps if s and s.strip()]
                return cleaned[:max_steps], prompt, raw, [], reviews
        except Exception:
            if utility.response_attempts:
                logger.error("Planning response evidence: %s", json.dumps(utility.response_attempts))
            logger.exception("Implementation planning failed")
            if understanding is not None:
                raise

        # Fallback: deterministic knowledge base-aware steps.
        default_steps = [
            "Understand the current behavior and constraints from the existing code.",
            "Identify which NFRs are most impacted using the SWE knowledge base.",
            "Locate relevant principles, practices, and smells connected to those NFRs.",
            "Design small, incremental changes that improve the targeted NFRs without breaking behavior.",
            "Apply the changes in small commits, verifying behavior after each change.",
            "Update or add tests to cover both the original and new behavior.",
        ]
        return default_steps, prompt, raw, [], reviews
