"""Wrapper around the Amazon Bedrock Runtime Converse API.

Responsibilities:

* One place that calls ``bedrock-runtime`` — the rest of the codebase never
  touches boto3 for model inference.
* Structured output via tool use: the model is forced (``toolChoice``) to call
  a single tool whose input schema is the response contract.
* Robust parsing with a fallback path: if the model answers in text instead of
  a tool call, the wrapper extracts the first valid JSON object from the text.
* Retries with exponential backoff and jitter for throttling and transient
  service errors. The boto3 client's own retries are disabled so backoff
  behavior lives in exactly one place.
* Cost guards: a hard cap on estimated input size, a hard ``maxTokens`` output
  cap, and per-call token usage logging.
"""

import json
import logging
import random
import time
from collections.abc import Callable
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

#: Error codes worth retrying. Everything else fails fast.
RETRYABLE_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "TooManyRequestsException",
        "ServiceUnavailableException",
        "InternalServerException",
        "ModelTimeoutException",
        "ModelNotReadyException",
    }
)

#: Crude but serviceable estimate for guarding input size before a call.
CHARS_PER_TOKEN_ESTIMATE = 4


class BedrockError(RuntimeError):
    """Base error for Bedrock interactions."""


class ContextTooLargeError(BedrockError):
    """The assembled prompt exceeds the configured input budget."""


class ModelResponseError(BedrockError):
    """The model response could not be parsed into the expected structure."""


def estimate_tokens(text: str) -> int:
    """Rough token estimate used only for pre-flight budget checks."""
    return max(1, len(text) // CHARS_PER_TOKEN_ESTIMATE)


def extract_json(text: str) -> dict[str, Any] | None:
    """Extract the first valid top-level JSON object from free text.

    Handles model output that wraps JSON in prose or markdown fences. Returns
    ``None`` when no parseable object is present.
    """
    try:
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : index + 1]
                    try:
                        loaded = json.loads(candidate)
                        if isinstance(loaded, dict):
                            return loaded
                    except json.JSONDecodeError:
                        pass
                    break
        start = text.find("{", start + 1)
    return None


class ConverseClient:
    """Small, dependency-injectable client for the Bedrock Converse API."""

    def __init__(
        self,
        model_id: str,
        *,
        region: str | None = None,
        max_tokens: int = 1500,
        temperature: float = 0.2,
        max_input_chars: int = 120_000,
        max_retries: int = 4,
        backoff_base_seconds: float = 1.0,
        backoff_cap_seconds: float = 20.0,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._model_id = model_id
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._max_input_chars = max_input_chars
        self._max_retries = max_retries
        self._backoff_base = backoff_base_seconds
        self._backoff_cap = backoff_cap_seconds
        self._sleep = sleep
        self._client = client or boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(
                retries={"max_attempts": 0},  # backoff is handled here, not in botocore
                read_timeout=120,
                connect_timeout=10,
            ),
        )

    # ------------------------------------------------------------------ API

    def converse_structured(
        self,
        *,
        system: str,
        user_message: str,
        tool_name: str,
        tool_schema: dict[str, Any],
        tool_description: str,
    ) -> dict[str, Any]:
        """Run one Converse call and return the tool input as a dict.

        The tool call is forced via ``toolChoice``, so a well-behaved response
        contains exactly one ``toolUse`` block. If the model answers in plain
        text anyway, the text is scanned for a JSON object as a fallback.
        """
        self._guard_input_size(system, user_message)
        tool_config = {
            "tools": [
                {
                    "toolSpec": {
                        "name": tool_name,
                        "description": tool_description,
                        "inputSchema": {"json": tool_schema},
                    }
                }
            ],
            "toolChoice": {"tool": {"name": tool_name}},
        }
        response = self._converse_with_retries(system, user_message, tool_config=tool_config)
        self._log_usage(response)
        return self._parse_structured(response, tool_name)

    def converse_text(self, *, system: str, user_message: str) -> str:
        """Run one Converse call and return the concatenated text output."""
        self._guard_input_size(system, user_message)
        response = self._converse_with_retries(system, user_message)
        self._log_usage(response)
        content = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(block["text"] for block in content if "text" in block).strip()
        if not text:
            raise ModelResponseError("Model returned no text content")
        return text

    # ------------------------------------------------------------- internals

    def _guard_input_size(self, system: str, user_message: str) -> None:
        total_chars = len(system) + len(user_message)
        if total_chars > self._max_input_chars:
            raise ContextTooLargeError(
                f"Prompt is {total_chars} chars (~{estimate_tokens(system + user_message)} "
                f"tokens), which exceeds the configured budget of "
                f"{self._max_input_chars} chars. Refusing to send."
            )
        logger.debug(
            "bedrock input size: %s chars (~%s tokens)",
            total_chars,
            estimate_tokens(system + user_message),
        )

    def _converse_with_retries(
        self,
        system: str,
        user_message: str,
        tool_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "modelId": self._model_id,
            "system": [{"text": system}],
            "messages": [{"role": "user", "content": [{"text": user_message}]}],
            "inferenceConfig": {
                "maxTokens": self._max_tokens,
                "temperature": self._temperature,
            },
        }
        if tool_config is not None:
            kwargs["toolConfig"] = tool_config

        last_error: ClientError | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return self._client.converse(**kwargs)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code not in RETRYABLE_ERROR_CODES:
                    raise BedrockError(f"Converse call failed with {code}: {exc}") from exc
                last_error = exc
                if attempt == self._max_retries:
                    break
                delay = min(self._backoff_cap, self._backoff_base * (2**attempt))
                delay += random.uniform(0, self._backoff_base)
                logger.warning(
                    "bedrock %s on attempt %s/%s, retrying in %.1fs",
                    code,
                    attempt + 1,
                    self._max_retries + 1,
                    delay,
                )
                self._sleep(delay)
        raise BedrockError(
            f"Converse call failed after {self._max_retries + 1} attempts"
        ) from last_error

    def _parse_structured(self, response: dict[str, Any], tool_name: str) -> dict[str, Any]:
        content = response.get("output", {}).get("message", {}).get("content", [])

        for block in content:
            tool_use = block.get("toolUse")
            if (
                tool_use
                and tool_use.get("name") == tool_name
                and isinstance(tool_use.get("input"), dict)
            ):
                return tool_use["input"]

        # Fallback: the model ignored the forced tool and answered in text.
        text = "".join(block.get("text", "") for block in content if "text" in block)
        parsed = extract_json(text)
        if parsed is not None:
            logger.warning(
                "model responded with text instead of a %s tool call; "
                "recovered a JSON object from the text",
                tool_name,
            )
            return parsed

        raise ModelResponseError(
            f"Response contained neither a '{tool_name}' tool call nor parseable JSON "
            f"(stopReason={response.get('stopReason')!r})"
        )

    def _log_usage(self, response: dict[str, Any]) -> None:
        usage = response.get("usage", {})
        logger.info(
            "bedrock usage model=%s input_tokens=%s output_tokens=%s total_tokens=%s "
            "stop_reason=%s",
            self._model_id,
            usage.get("inputTokens"),
            usage.get("outputTokens"),
            usage.get("totalTokens"),
            response.get("stopReason"),
        )
