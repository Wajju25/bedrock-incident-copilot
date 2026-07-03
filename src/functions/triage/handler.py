"""Triage Lambda: the core of the incident copilot.

Given an alarm plus collected context (normally produced by the collector
state; gathered inline when invoked directly with a raw alarm event), this
function:

1. assembles the triage prompt,
2. calls Amazon Bedrock (Claude, Converse API) with a forced tool call so the
   analysis comes back as schema-constrained JSON,
3. normalizes and validates the analysis,
4. persists an incident record to DynamoDB, and
5. posts a formatted summary to Slack (best effort — a Slack outage must not
   lose the incident record).
"""

import logging
from typing import Any

from functions.collector.handler import collect_context, parse_alarm_event
from shared import prompts, slack
from shared.bedrock import ConverseClient
from shared.config import Settings
from shared.store import IncidentRecord, IncidentStore

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_VALID_SEVERITIES = frozenset({"SEV1", "SEV2", "SEV3", "SEV4"})
_VALID_CONFIDENCES = frozenset({"low", "medium", "high"})

# Cached across warm invocations to avoid an SSM round trip per incident.
_webhook_url_cache: str | None = None


def normalize_analysis(analysis: dict[str, Any]) -> dict[str, Any]:
    """Coerce a model analysis into the shape downstream code relies on.

    The forced tool schema makes malformed output rare, but the fallback text
    parser can surface partial objects, so every field gets a safe default.
    """
    severity = str(analysis.get("severity", "")).upper()
    confidence = str(analysis.get("confidence", "")).lower()
    impacted: list[dict[str, str]] = []
    for item in analysis.get("impacted_resources") or []:
        if isinstance(item, dict):
            impacted.append(
                {
                    "resource": str(item.get("resource", "unknown")),
                    "resource_type": str(item.get("resource_type", "resource")),
                    "impact": str(item.get("impact", "")),
                }
            )
    return {
        "summary": str(analysis.get("summary") or "The model did not produce a summary."),
        "severity": severity if severity in _VALID_SEVERITIES else "SEV3",
        "probable_cause": str(analysis.get("probable_cause") or "Undetermined."),
        "confidence": confidence if confidence in _VALID_CONFIDENCES else "low",
        "impacted_resources": impacted,
        "runbook_steps": [str(step) for step in analysis.get("runbook_steps") or []],
        "needs_human_review": bool(analysis.get("needs_human_review", False)),
    }


def run_analysis(
    alarm: dict[str, Any],
    context: dict[str, Any],
    settings: Settings,
    *,
    client: ConverseClient | None = None,
) -> dict[str, Any]:
    """Send the evidence to Bedrock and return a normalized analysis."""
    converse = client or ConverseClient(
        settings.model_id,
        region=settings.bedrock_region,
        max_tokens=settings.max_tokens,
        temperature=settings.temperature,
        max_input_chars=settings.max_input_chars,
    )
    user_message = prompts.build_incident_prompt(alarm, context)
    raw = converse.converse_structured(
        system=prompts.TRIAGE_SYSTEM_PROMPT,
        user_message=user_message,
        tool_name=prompts.TOOL_NAME,
        tool_schema=prompts.INCIDENT_ANALYSIS_SCHEMA,
        tool_description=prompts.TOOL_DESCRIPTION,
    )
    return normalize_analysis(raw)


def _post_to_slack(record: IncidentRecord, settings: Settings) -> bool:
    """Best-effort Slack notification. Returns whether the post succeeded."""
    global _webhook_url_cache
    try:
        if _webhook_url_cache is None:
            _webhook_url_cache = slack.get_webhook_url(settings.slack_webhook_param)
        slack.post_incident(
            _webhook_url_cache,
            incident_id=record.incident_id,
            service=record.service,
            alarm_name=record.alarm_name,
            analysis={
                "severity": record.severity,
                "summary": record.summary,
                "probable_cause": record.probable_cause,
                "confidence": record.confidence,
                "impacted_resources": record.impacted_resources,
                "runbook_steps": record.runbook_steps,
                "needs_human_review": record.needs_human_review,
            },
        )
        return True
    except Exception as exc:  # noqa: BLE001 - notification is best effort
        logger.error("slack notification failed for %s: %s", record.incident_id, exc)
        return False


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """Entry point.

    Accepts either the collector's output (``{"alarm": ..., "context": ...}``)
    or a raw EventBridge alarm event, in which case context is gathered inline.
    """
    settings = Settings.from_env()

    if isinstance(event.get("alarm"), dict) and isinstance(event.get("context"), dict):
        alarm: dict[str, Any] = event["alarm"]
        incident_context: dict[str, Any] = event["context"]
    else:
        logger.info("no pre-collected context on the event; gathering inline")
        alarm = parse_alarm_event(event)
        incident_context = collect_context(alarm)

    analysis = run_analysis(alarm, incident_context, settings)
    record = IncidentRecord.from_analysis(alarm=alarm, analysis=analysis)

    IncidentStore(settings.table_name).put(record)
    slack_posted = _post_to_slack(record, settings)

    result = {
        "incident_id": record.incident_id,
        "service": record.service,
        "severity": record.severity,
        "confidence": record.confidence,
        "needs_human_review": record.needs_human_review,
        "slack_posted": slack_posted,
    }
    logger.info("triage complete: %s", result)
    return result
