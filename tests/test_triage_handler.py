"""End-to-end triage handler tests with a stubbed model and moto DynamoDB."""

import pytest

from functions.triage import handler as triage
from shared.bedrock import ModelResponseError


class FakeConverseClient:
    """Stands in for ConverseClient; returns a canned analysis."""

    def __init__(self, analysis, *args, **kwargs):
        self._analysis = analysis
        self.calls: list[dict] = []

    def converse_structured(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self._analysis, Exception):
            raise self._analysis
        return self._analysis


@pytest.fixture()
def enriched_event(alarm_event):
    from functions.collector.handler import parse_alarm_event

    return {
        "alarm": parse_alarm_event(alarm_event),
        "context": {
            "lookback_minutes": 60,
            "alarm_history": [
                {"timestamp": "2026-07-01T14:02:11Z", "summary": "Alarm updated from OK to ALARM"}
            ],
            "log_events": [
                {
                    "@timestamp": "2026-07-01 14:01:58.221",
                    "@message": "ERROR connection refused to payments-db:5432",
                }
            ],
            "deployments": {"ecs": [{"service": "payments-api", "deployments": []}]},
            "collection_errors": [],
        },
    }


@pytest.fixture()
def triage_env(incident_table, sample_analysis, monkeypatch):
    table_name, resource = incident_table
    monkeypatch.setenv("INCIDENT_TABLE_NAME", table_name)
    monkeypatch.setenv("BEDROCK_MODEL_ID", "anthropic.claude-sonnet-4-5")
    monkeypatch.setenv("SLACK_WEBHOOK_PARAM", "/test/slack-webhook-url")

    fake_client = FakeConverseClient(sample_analysis)
    monkeypatch.setattr(triage, "ConverseClient", lambda *a, **k: fake_client)

    posted: list[dict] = []
    monkeypatch.setattr(triage, "_webhook_url_cache", None)
    monkeypatch.setattr(
        triage.slack, "get_webhook_url", lambda name, **kw: "https://hooks.slack.example/test"
    )
    monkeypatch.setattr(
        triage.slack,
        "post_incident",
        lambda url, **kwargs: posted.append({"url": url, **kwargs}),
    )
    return {"table": table_name, "resource": resource, "client": fake_client, "posted": posted}


def test_handler_stores_incident_and_posts_to_slack(enriched_event, triage_env):
    result = triage.lambda_handler(enriched_event)

    assert result["service"] == "payments-api"
    assert result["severity"] == "SEV2"
    assert result["slack_posted"] is True

    # The prompt sent to Bedrock carried the collected evidence.
    call = triage_env["client"].calls[0]
    assert "connection refused to payments-db" in call["user_message"]
    assert call["tool_name"] == "record_incident_analysis"

    # The record landed in DynamoDB.
    from shared.store import IncidentStore

    store = IncidentStore(triage_env["table"], resource=triage_env["resource"])
    item = store.get(result["incident_id"])
    assert item is not None
    assert item["alarm_name"] == "payments-api-5xx-rate"
    assert item["probable_cause"].startswith("Deployment ecs-svc/4837291")

    # Slack received the same incident.
    assert triage_env["posted"][0]["incident_id"] == result["incident_id"]


def test_handler_survives_slack_failure(enriched_event, triage_env, monkeypatch):
    from shared.slack import SlackError

    def _boom(url, **kwargs):
        raise SlackError("webhook down")

    monkeypatch.setattr(triage.slack, "post_incident", _boom)

    result = triage.lambda_handler(enriched_event)

    assert result["slack_posted"] is False
    # The incident record must still exist despite the Slack failure.
    from shared.store import IncidentStore

    store = IncidentStore(triage_env["table"], resource=triage_env["resource"])
    assert store.get(result["incident_id"]) is not None


def test_handler_propagates_model_failures(enriched_event, triage_env, monkeypatch):
    failing = FakeConverseClient(ModelResponseError("unparseable"))
    monkeypatch.setattr(triage, "ConverseClient", lambda *a, **k: failing)

    with pytest.raises(ModelResponseError):
        triage.lambda_handler(enriched_event)


def test_normalize_analysis_repairs_partial_output():
    normalized = triage.normalize_analysis(
        {
            "summary": "Something broke",
            "severity": "critical",  # not a valid enum value
            "confidence": "HIGH",  # wrong case
            "impacted_resources": [{"resource": "api"}, "not-a-dict"],
            "runbook_steps": ["step one", 2],
        }
    )
    assert normalized["severity"] == "SEV3"
    assert normalized["confidence"] == "high"
    assert normalized["impacted_resources"] == [
        {"resource": "api", "resource_type": "resource", "impact": ""}
    ]
    assert normalized["runbook_steps"] == ["step one", "2"]
    assert normalized["needs_human_review"] is False


def test_collector_parses_alarm_and_derives_service(alarm_event):
    from functions.collector.handler import parse_alarm_event

    alarm = parse_alarm_event(alarm_event)
    assert alarm["alarm_name"] == "payments-api-5xx-rate"
    assert alarm["state"] == "ALARM"
    assert alarm["service"] == "payments-api"
    assert alarm["namespace"] == "AWS/ApplicationELB"


def test_service_derivation_priority():
    from functions.collector.handler import derive_service

    assert derive_service("x-alarm", {"ServiceName": "payments-api"}, "") == "payments-api"
    assert derive_service("x-alarm", {}, "Owner: core. service=checkout") == "checkout"
    assert derive_service("orders-latency-p99", {}, "") == "orders"
