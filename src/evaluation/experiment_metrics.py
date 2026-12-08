from __future__ import annotations

import logging
import subprocess
import tokenize
from pathlib import Path
from typing import Any, Optional, Sequence

from bert_score import BERTScorer

from src.evaluation.metrics import (
    ComplexityMetricsStrategy,
    IntentAdherenceMetricsStrategy,
    LLMEvaluation,
    ReadabilityMetricsStrategy,
    SolidDeltaResult,
    SolidMetricsStrategy,
    TestPassRate,
)
from src.evaluation.metrics.readability import LegacyReadabilityMetricsStrategy
from src.evaluation.metrics.source_metrics import BuseWeimerModel, measure_complexity
from src.evaluation.metrics.source_scopes import SourceScopePolicy, measure_source_scopes

logger = logging.getLogger(__name__)


class ExperimentMetricsEvaluator:
    """Orchestrates metric strategies and returns grouped metric maps.

    Grouped outputs:
    - design_quality
    - complexity
    - intent_adherence
    - readability
    """

    def __init__(
        self,
        scorer: Optional[BERTScorer] = None,
        *,
        readability_model: BuseWeimerModel | None = None,
        source_scope_policy: SourceScopePolicy | None = None,
    ) -> None:
        self._scorer = scorer
        self._complexity = ComplexityMetricsStrategy()
        self._intent = IntentAdherenceMetricsStrategy()
        self._readability = ReadabilityMetricsStrategy(readability_model)
        self._csharp_parser = readability_model.csharp_parser if readability_model else None
        self._readability_model = readability_model
        self._source_scope_policy = source_scope_policy
        self._solid = SolidMetricsStrategy()

    def _get_scorer(self) -> BERTScorer:
        if self._scorer is None:
            self._scorer = BERTScorer(
                model_type="microsoft/codebert-base",
                num_layers=12,
                lang="en",
            )
        return self._scorer

    # Compatibility wrappers for existing callers/tests.
    def cyclomatic_complexity(self, code: str) -> int:
        return self._complexity.cyclomatic_complexity(code)

    def cognitive_complexity(self, code: str) -> int:
        return self._complexity.cognitive_complexity(code)

    def semantic_similarity_codebert(
        self,
        generated_code: str,
        reference_code: str,
    ) -> dict[str, float]:
        return self._intent.semantic_similarity_codebert(
            generated_code=generated_code,
            reference_code=reference_code,
            scorer=self._get_scorer(),
        )

    def requirements_coverage(
        self,
        requirements: Sequence[str],
        artifacts: Sequence[str] | str,
    ) -> dict[str, Any]:
        return self._intent.requirements_coverage(requirements, artifacts)

    @staticmethod
    def test_pass_rate_from_counts(
        total: int, failures: int, errors: int = 0
    ) -> TestPassRate:
        return IntentAdherenceMetricsStrategy.test_pass_rate_from_counts(
            total, failures, errors
        )

    def test_pass_rate_from_junit_xml(self, xml_path: str | Path) -> TestPassRate:
        return self._intent.test_pass_rate_from_junit_xml(xml_path)

    def legacy_readability_proxy(self, code: str) -> float:
        """Historical formatting heuristic; not the Buse-Weimer model."""
        return LegacyReadabilityMetricsStrategy().buse_weimer_readability_proxy(code)

    def llm_readability_evaluation(
        self,
        code: str,
        llm_client: Any,
        model: Optional[str] = None,
    ) -> LLMEvaluation:
        return self._readability.llm_readability_evaluation(code, llm_client, model)

    def solid_violation_delta(
        self,
        violations_before: int,
        violations_after: int,
    ) -> SolidDeltaResult:
        return self._solid.solid_violation_delta(violations_before, violations_after)

    def count_solid_violations_from_issues(
        self,
        issues: Sequence[dict[str, Any]],
        rule_keys: set[str] | None = None,
        severities: set[str] | None = None,
    ) -> int:
        return self._solid.count_violations_from_issues(issues, rule_keys, severities)

    def evaluate_all(
        self,
        generated_code: str,
        reference_code: Optional[str],
        requirements: Sequence[str],
        artifacts: Sequence[str] | str,
        test_total: Optional[int] = None,
        test_failures: Optional[int] = None,
        test_errors: int = 0,
        junit_xml_path: Optional[str | Path] = None,
        llm_client: Optional[Any] = None,
        llm_model: Optional[str] = None,
        solid_violations_before: Optional[int] = None,
        solid_violations_after: Optional[int] = None,
        compute_semantic_similarity: bool = True,
        source_files: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        scorer = (
            self._get_scorer()
            if reference_code and compute_semantic_similarity
            else None
        )

        files = (
            source_files if source_files is not None else {"snippet.py": generated_code}
        )
        try:
            complexity = measure_complexity(files, csharp_parser=self._csharp_parser)
        except (ValueError, SyntaxError, tokenize.TokenError, OSError, subprocess.SubprocessError) as error:
            logger.error("Source complexity unavailable: %s", error)
            complexity = {
                "status": "unavailable",
                "reason": str(error),
                "cyclomatic_complexity": None,
                "cognitive_complexity": None,
            }
        try:
            readability = self._readability.compute(
                code=generated_code,
                source_files=files,
                llm_client=llm_client,
                llm_model=llm_model,
            )
        except (
            ValueError,
            SyntaxError,
            tokenize.TokenError,
            OSError,
            subprocess.SubprocessError,
        ) as error:
            logger.error("Source readability unavailable: %s", error)
            readability = {
                "status": "unavailable",
                "reason": str(error),
                "buse_weimer": None,
                "llm_evaluation": None,
            }
        result = {
            "design_quality": {
                "solid_violation_delta": self._solid.compute(
                    violations_before=solid_violations_before,
                    violations_after=solid_violations_after,
                )
            },
            "complexity": complexity,
            "intent_adherence": self._intent.compute(
                generated_code=generated_code,
                reference_code=reference_code,
                requirements=requirements,
                artifacts=artifacts,
                scorer=scorer,
                test_total=test_total,
                test_failures=test_failures,
                test_errors=test_errors,
                junit_xml_path=junit_xml_path,
            ),
            "readability": readability,
        }
        if self._source_scope_policy:
            result["source_scopes"] = measure_source_scopes(
                files, self._source_scope_policy,
                complexity=complexity, readability=readability,
                model=self._readability_model,
            )
        return result
