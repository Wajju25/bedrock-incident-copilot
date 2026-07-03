"""Prompt assembly and schema contract tests."""

from functions.collector.handler import parse_alarm_event
from shared import prompts


def test_tool_schema_declares_required_fields():
    required = set(prompts.INCIDENT_ANALYSIS_SCHEMA["required"])
    assert {
        "summary",
        "severity",
        "probable_cause",
        "confidence",
        "impacted_resources",
        "runbook_steps",
    } <= required
    properties = prompts.INCIDENT_ANALYSIS_SCHEMA["properties"]
    assert required <= set(properties)
    assert properties["severity"]["enum"] == ["SEV1", "SEV2", "SEV3", "SEV4"]
    assert properties["confidence"]["enum"] == ["low", "medium", "high"]


def test_system_prompt_forces_tool_call_and_grounding():
    assert prompts.TOOL_NAME in prompts.TRIAGE_SYSTEM_PROMPT
    assert "Never invent" in prompts.TRIAGE_SYSTEM_PROMPT
    # The few-shot example must be present to anchor the output format.
    assert "<example>" in prompts.TRIAGE_SYSTEM_PROMPT


def test_incident_prompt_contains_all_evidence_sections(alarm_event):
    alarm = parse_alarm_event(alarm_event)
    context = {
        "alarm_history": [{"timestamp": "2026-07-01T14:00:00Z", "summary": "OK to ALARM"}],
        "log_events": [{"@message": "connection refused to payments-db"}],
        "deployments": {"ecs": [{"service": "payments-api"}]},
        "collection_errors": [],
    }
    prompt = prompts.build_incident_prompt(alarm, context)
    assert "payments-api-5xx-rate" in prompt
    assert "connection refused to payments-db" in prompt
    assert "## Alarm state history" in prompt
    assert "## Recent error logs" in prompt
    assert "## Recent deployment activity" in prompt
    # No warnings section when collection succeeded everywhere.
    assert "collection warnings" not in prompt


def test_incident_prompt_surfaces_collection_warnings(alarm_event):
    alarm = parse_alarm_event(alarm_event)
    context = {
        "alarm_history": [],
        "log_events": [],
        "deployments": {},
        "collection_errors": ["logs: no LOG_GROUP_NAMES configured"],
    }
    prompt = prompts.build_incident_prompt(alarm, context)
    assert "## Context collection warnings" in prompt
    assert "no LOG_GROUP_NAMES configured" in prompt


def test_incident_prompt_truncates_noisy_log_sections(alarm_event):
    alarm = parse_alarm_event(alarm_event)
    context = {
        "alarm_history": [],
        "log_events": [{"@message": "x" * 50_000}],
        "deployments": {},
        "collection_errors": [],
    }
    prompt = prompts.build_incident_prompt(alarm, context)
    assert "[truncated for token budget]" in prompt
    assert len(prompt) < 60_000


def test_question_prompt_includes_question_and_records():
    prompt = prompts.build_question_prompt(
        "what happened with payments last week?",
        [{"incident_id": "inc-payments-1", "summary": "5xx spike"}],
    )
    assert "what happened with payments last week?" in prompt
    assert "inc-payments-1" in prompt
