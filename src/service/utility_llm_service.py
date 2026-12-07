from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from src.llm_client.multi_model_llm_client import MultiModelLLMClient
from src.models.swe_config import StructuredResponseConfig
from src.service.tool_prompt_template_service import ToolPromptTemplateService

logger = logging.getLogger(__name__)
Result = TypeVar("Result", bound=BaseModel)
MAX_RESPONSE_CORRECTIONS = 1


class UtilityLlmService:
    """Run schema-validated semantic decisions using external utility prompts."""

    def __init__(
        self,
        llm_client: MultiModelLLMClient | None = None,
        templates_root: str | Path | None = None,
        response_config: StructuredResponseConfig | None = None,
    ) -> None:
        self._client = llm_client
        self.response_config = response_config or StructuredResponseConfig()
        self.response_attempts: list[dict[str, Any]] = []
        self._templates = ToolPromptTemplateService(
            templates_root or Path(__file__).resolve().parents[2] / "templates",
            subdirectory="utils",
        )

    def render(
        self,
        template: str,
        payload: dict[str, Any],
        result_type: type[BaseModel] | None = None,
    ) -> str:
        values = {"INPUT_JSON": json.dumps(payload, ensure_ascii=False)}
        if result_type is not None:
            values["SCHEMA"] = json.dumps(result_type.model_json_schema())
        return self._templates.render(template, values)

    def complete(
        self,
        template: str,
        result_type: type[Result],
        payload: dict[str, Any],
        *,
        deadline: float | None = None,
    ) -> Result:
        try:
            original_prompt = self.render(template, payload, result_type)
            prompt = original_prompt
            if self._client is None:
                self._client = MultiModelLLMClient()
            corrections = 0
            while True:
                options = {}
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Utility LLM request budget exhausted.")
                    options["request_timeout"] = remaining
                response = self._client.chat(prompt, **options)
                try:
                    return self.parse_response(response, result_type)
                except ValidationError as error:
                    if corrections >= self.response_config.max_corrections:
                        raise
                    corrections += 1
                    logger.warning(
                        "LLM utility decision '%s' violated its response contract; "
                        "requesting one model correction (%s/%s): %s",
                        template,
                        corrections,
                        self.response_config.max_corrections,
                        error,
                    )
                    prompt = self.render(
                        "structured_response_correction",
                        {
                            "original_request": original_prompt,
                            "previous_response": response,
                            "validation_error": str(error),
                        },
                        result_type,
                    )
        except Exception:
            if self.response_attempts:
                logger.error("Structured response evidence: %s", json.dumps(self.response_attempts))
            logger.exception(
                "LLM utility decision '%s' failed; no heuristic fallback is permitted",
                template,
            )
            raise

    def parse_response(self, response: str, result_type: type[Result]) -> Result:
        normalized = response
        transformation = "none"
        if self.response_config.allow_json_fence:
            fence = re.fullmatch(
                r"```(?:json)?[ \t]*\r?\n(.*)\r?\n```",
                response.strip(), flags=re.DOTALL | re.IGNORECASE,
            )
            if fence:
                normalized = fence.group(1)
                transformation = "whole-response-json-fence"
        record: dict[str, Any] = {
            "raw_response": response,
            "raw_sha256": hashlib.sha256(response.encode("utf-8")).hexdigest(),
            "normalized_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
            "transformation": transformation,
        }
        self.response_attempts.append(record)
        try:
            result = result_type.model_validate_json(normalized)
        except ValidationError as error:
            record["validation_error"] = str(error)
            raise
        if transformation != "none":
            logger.info("Normalized structured response transport: %s (%s)",
                        transformation, record["raw_sha256"])
        return result
