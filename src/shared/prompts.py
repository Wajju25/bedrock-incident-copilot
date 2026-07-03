"""Prompt constants and prompt assembly for incident triage.

Design notes
------------
* The model must respond through the ``record_incident_analysis`` tool so
  output is schema-constrained JSON rather than free text. The Converse API
  ``toolChoice`` forces the tool call.
* The system prompt pins the model to the evidence it is given. It may not
  invent resources, log lines, or deployments, and it must lower its stated
  confidence when the evidence is thin.
* A single compact few-shot example anchors tone, severity calibration, and
  the level of detail expected in runbook steps.
"""

import json
from typing import Any

TOOL_NAME = "record_incident_analysis"

TOOL_DESCRIPTION = (
    "Record the structured triage analysis for one infrastructure incident. "
    "Call this tool exactly once with the completed analysis."
)

INCIDENT_ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": (
                "Two to three sentences describing what is happening, written for an "
                "on-call engineer who has not seen the alarm yet."
            ),
        },
        "severity": {
            "type": "string",
            "enum": ["SEV1", "SEV2", "SEV3", "SEV4"],
            "description": (
                "SEV1: full customer-facing outage. SEV2: degraded customer-facing "
                "functionality. SEV3: internal impact or elevated error budget burn. "
                "SEV4: informational, no action likely required."
            ),
        },
        "probable_cause": {
            "type": "string",
            "description": (
                "The single most likely root cause, grounded in the provided evidence. "
                "Reference concrete log lines or deployment events when possible."
            ),
        },
        "confidence": {
            "type": "string",
            "enum": ["low", "medium", "high"],
            "description": "Confidence in the probable cause given the available evidence.",
        },
        "impacted_resources": {
            "type": "array",
            "description": "AWS resources that appear in the evidence and are affected.",
            "items": {
                "type": "object",
                "properties": {
                    "resource": {"type": "string", "description": "Name or ARN as it appears."},
                    "resource_type": {
                        "type": "string",
                        "description": "For example ecs-service, alb-target-group, lambda.",
                    },
                    "impact": {"type": "string", "description": "How the resource is affected."},
                },
                "required": ["resource", "impact"],
            },
        },
        "runbook_steps": {
            "type": "array",
            "description": (
                "Ordered, concrete next steps for the responder. Diagnostic steps first, "
                "then mitigation. Each step must be executable as written."
            ),
            "items": {"type": "string"},
        },
        "needs_human_review": {
            "type": "boolean",
            "description": (
                "True when the evidence is contradictory or insufficient and a human "
                "should validate the analysis before acting on it."
            ),
        },
    },
    "required": [
        "summary",
        "severity",
        "probable_cause",
        "confidence",
        "impacted_resources",
        "runbook_steps",
    ],
}

_FEW_SHOT_EXAMPLE = """\
<example>
Input evidence (abridged): alarm "orders-api-p99-latency" entered ALARM; Logs Insights shows
repeated "TimeoutError: connection pool exhausted host=orders-db" entries starting 14:02 UTC;
ECS shows service "orders-api" deployment "ecs-svc/9021384" reached COMPLETED at 13:57 UTC
with task definition orders-api:214.

Correct tool call input:
{
  "summary": "The orders-api service is breaching its p99 latency alarm. Application logs show database connection pool exhaustion beginning at 14:02 UTC, roughly five minutes after ECS deployment ecs-svc/9021384 (task definition orders-api:214) completed.",
  "severity": "SEV2",
  "probable_cause": "The orders-api:214 deployment at 13:57 UTC likely changed connection handling; the pool-exhaustion errors against orders-db start immediately after rollout, so the new revision is the most probable trigger.",
  "confidence": "medium",
  "impacted_resources": [
    {"resource": "orders-api", "resource_type": "ecs-service", "impact": "Elevated p99 latency and timeouts"},
    {"resource": "orders-db", "resource_type": "database", "impact": "Connection pool saturated by application retries"}
  ],
  "runbook_steps": [
    "Compare task definitions orders-api:213 and orders-api:214 for connection pool or timeout configuration changes.",
    "Check orders-db active connection count against its configured maximum.",
    "If the new revision is confirmed as the trigger, roll back the orders-api service to task definition orders-api:213.",
    "After rollback, confirm the p99 latency alarm returns to OK and pool-exhaustion log entries stop."
  ],
  "needs_human_review": false
}
</example>"""

TRIAGE_SYSTEM_PROMPT = f"""\
You are an incident-triage assistant for a site reliability engineering team. You receive a
CloudWatch alarm that just fired, plus context gathered automatically: recent error logs from
CloudWatch Logs Insights, the alarm's recent state history, and recent deployment activity.

Follow these rules without exception:
1. Ground every conclusion in the provided evidence. Quote or reference specific log lines,
   alarm transitions, or deployment events that support the probable cause.
2. Never invent resource names, log messages, metrics, or deployments that do not appear in
   the evidence.
3. If the evidence is thin or contradictory, say so plainly, set confidence to "low", and set
   needs_human_review to true. A low-confidence honest answer is more useful than a
   confident guess.
4. Do not reproduce secrets, tokens, credentials, email addresses, or other personal data
   that may appear in log excerpts. Refer to such values generically, for example
   "a customer email address".
5. Write runbook steps a responder can execute verbatim: name the exact resources, consoles,
   and commands involved.
6. Respond by calling the {TOOL_NAME} tool exactly once. Do not reply with prose.

{_FEW_SHOT_EXAMPLE}"""

ANSWER_SYSTEM_PROMPT = """\
You are an assistant that answers questions about past infrastructure incidents. You receive
the user's question and a set of incident records retrieved from an incident-history database.

Rules:
1. Answer only from the provided incident records. If the records do not contain the answer,
   say so instead of guessing.
2. Reference incidents by their incident_id and timestamp so the user can look them up.
3. Keep answers concise and factual. Group related incidents when the user asks about trends.
4. Do not reproduce secrets or personal data that may appear in stored log excerpts.
"""

_SECTION_LIMIT_CHARS = 8_000


def _truncate(text: str, limit: int = _SECTION_LIMIT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... [truncated for token budget]"


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, default=str)


def build_incident_prompt(alarm: dict[str, Any], context: dict[str, Any]) -> str:
    """Assemble the user message for triage from the collected evidence.

    Each section is independently truncated so one noisy source (usually logs)
    cannot crowd out the others or blow the input-token budget.
    """
    sections = [
        "Analyze the following incident evidence and record your triage analysis.",
        "## Alarm\n" + _truncate(_dump(alarm)),
        "## Alarm state history (most recent first)\n"
        + _truncate(_dump(context.get("alarm_history", []))),
        "## Recent error logs (CloudWatch Logs Insights)\n"
        + _truncate(_dump(context.get("log_events", []))),
        "## Recent deployment activity\n" + _truncate(_dump(context.get("deployments", {}))),
    ]
    collection_errors = context.get("collection_errors") or []
    if collection_errors:
        sections.append(
            "## Context collection warnings\n"
            "Some context sources could not be collected. Factor this into your confidence.\n"
            + _truncate(_dump(collection_errors))
        )
    return "\n\n".join(sections)


def build_question_prompt(question: str, incidents: list[dict[str, Any]]) -> str:
    """Assemble the user message for a follow-up question about past incidents."""
    return f"Question: {question}\n\n## Incident records\n" + _truncate(
        _dump(incidents), limit=40_000
    )
