"""Runtime configuration resolved from environment variables.

The Bedrock model id lives here and only here. Set ``BEDROCK_MODEL_ID`` to a
foundation model id such as ``anthropic.claude-sonnet-4-5`` or to a
cross-region inference profile id such as ``us.anthropic.claude-sonnet-4-5``.
Nothing else in the codebase hardcodes a model id.
"""

import os
from dataclasses import dataclass

DEFAULT_MODEL_ID = "anthropic.claude-sonnet-4-5"
DEFAULT_TABLE_NAME = "bedrock-incident-copilot-incidents"
DEFAULT_SLACK_WEBHOOK_PARAM = "/bedrock-incident-copilot/slack-webhook-url"


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class Settings:
    """Central, immutable configuration for the copilot."""

    model_id: str
    bedrock_region: str | None
    max_tokens: int
    temperature: float
    max_input_chars: int
    table_name: str
    slack_webhook_param: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model_id=_env_str("BEDROCK_MODEL_ID", DEFAULT_MODEL_ID),
            bedrock_region=os.environ.get("BEDROCK_REGION") or None,
            max_tokens=_env_int("BEDROCK_MAX_TOKENS", 1500),
            temperature=_env_float("BEDROCK_TEMPERATURE", 0.2),
            max_input_chars=_env_int("BEDROCK_MAX_INPUT_CHARS", 120_000),
            table_name=_env_str("INCIDENT_TABLE_NAME", DEFAULT_TABLE_NAME),
            slack_webhook_param=_env_str("SLACK_WEBHOOK_PARAM", DEFAULT_SLACK_WEBHOOK_PARAM),
        )
