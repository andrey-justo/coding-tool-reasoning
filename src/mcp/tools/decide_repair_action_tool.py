from __future__ import annotations

import json
import math
import time
from typing import Any

from pydantic import BaseModel, ValidationError

from src.llm_client.multi_model_llm_client import MultiModelLLMClient
from src.models.repair_agent import RepairAgentDecision
from src.models.swe_config import SweMcpConfig
from src.models.utility_decisions import SemanticReview
from src.service.utility_llm_service import UtilityLlmService


class DecideRepairActionTool:
    def __init__(self, registry: Any) -> None:
        self._registry = registry

    def execute(self, state: dict[str, Any]) -> dict[str, Any]:
        return self._complete("repair_agent", RepairAgentDecision, state)

    def review(self, state: dict[str, Any]) -> dict[str, Any]:
        return self._complete("repair_review", SemanticReview, state)

    def _complete(
        self, template: str, result_type: type[BaseModel], state: dict[str, Any]
    ) -> dict[str, Any]:
        remaining = (state.get("budget") or {}).get("remaining_seconds")
        deadline = None
        if remaining is not None:
            if (
                isinstance(remaining, bool) or not isinstance(remaining, (int, float))
                or not math.isfinite(remaining) or remaining <= 0
            ):
                raise TimeoutError("Repair request has no valid remaining time budget.")
            deadline = time.monotonic() + remaining
        create_context = getattr(self._registry, "_create_swe_server_context", None)
        config = (
            getattr(create_context(), "config", None) if create_context else None
        ) or SweMcpConfig()
        client_cls = self._registry._llm_client_cls or MultiModelLLMClient
        utility = UtilityLlmService(
            client_cls(), response_config=config.structured_responses
        )
        try:
            return utility.complete(
                template, result_type, state, deadline=deadline
            ).model_dump()
        except ValidationError as error:
            raise RuntimeError(json.dumps({
                "status": "model_contract_failure",
                "stage": template,
                "response_attempts": utility.response_attempts,
            })) from error
