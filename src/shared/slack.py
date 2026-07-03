"""Slack incoming-webhook integration.

The webhook URL is stored as an SSM SecureString parameter, never in code or
Lambda environment variables. Message text is truncated to stay under Slack's
per-block limits.
"""

import json
import logging
import urllib.error
import urllib.request
from typing import Any

import boto3

logger = logging.getLogger(__name__)

_BLOCK_TEXT_LIMIT = 2_900  # Slack caps section text at 3000 chars
_MAX_LIST_ITEMS = 6


class SlackError(RuntimeError):
    """Posting to the Slack webhook failed."""


def get_webhook_url(parameter_name: str, *, ssm_client: Any | None = None) -> str:
    """Fetch the webhook URL from an SSM SecureString parameter."""
    client = ssm_client or boto3.client("ssm")
    response = client.get_parameter(Name=parameter_name, WithDecryption=True)
    return response["Parameter"]["Value"]


def _clip(text: str, limit: int = _BLOCK_TEXT_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def build_incident_blocks(
    *,
    incident_id: str,
    service: str,
    alarm_name: str,
    analysis: dict[str, Any],
) -> dict[str, Any]:
    """Render an incident analysis as a Slack Block Kit payload."""
    severity = analysis.get("severity", "SEV3")
    resources = analysis.get("impacted_resources") or []
    steps = analysis.get("runbook_steps") or []

    resource_lines = [
        f"- *{item.get('resource', 'unknown')}* ({item.get('resource_type', 'resource')}): "
        f"{item.get('impact', '')}"
        for item in resources[:_MAX_LIST_ITEMS]
    ] or ["- None identified"]
    step_lines = [f"{index}. {step}" for index, step in enumerate(steps[:_MAX_LIST_ITEMS], 1)] or [
        "1. No runbook steps produced"
    ]

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": _clip(f"{severity} | {alarm_name}", 150)},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Incident*\n`{incident_id}`"},
                {"type": "mrkdwn", "text": f"*Service*\n{service}"},
                {"type": "mrkdwn", "text": f"*Severity*\n{severity}"},
                {
                    "type": "mrkdwn",
                    "text": f"*Confidence*\n{analysis.get('confidence', 'unknown')}",
                },
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _clip(f"*Summary*\n{analysis.get('summary', 'No summary produced.')}"),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _clip(f"*Probable cause*\n{analysis.get('probable_cause', 'Unknown.')}"),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _clip("*Impacted resources*\n" + "\n".join(resource_lines)),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": _clip("*Suggested runbook*\n" + "\n".join(step_lines)),
            },
        },
    ]
    if analysis.get("needs_human_review"):
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": (
                            "The model flagged this analysis for human review. "
                            "Validate before acting."
                        ),
                    }
                ],
            }
        )
    return {"text": f"{severity} {alarm_name} ({incident_id})", "blocks": blocks}


def post_message(webhook_url: str, payload: dict[str, Any], *, timeout: float = 10.0) -> None:
    """POST a payload to a Slack incoming webhook."""
    request = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            status = getattr(response, "status", 200)
            if status >= 300:
                raise SlackError(f"Slack webhook returned HTTP {status}")
    except urllib.error.URLError as exc:
        raise SlackError(f"Slack webhook request failed: {exc}") from exc


def post_incident(
    webhook_url: str,
    *,
    incident_id: str,
    service: str,
    alarm_name: str,
    analysis: dict[str, Any],
) -> None:
    payload = build_incident_blocks(
        incident_id=incident_id,
        service=service,
        alarm_name=alarm_name,
        analysis=analysis,
    )
    post_message(webhook_url, payload)
    logger.info("posted incident %s to slack", incident_id)
