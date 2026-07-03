"""DynamoDB incident store tests against a moto-backed table."""

import json

from shared.store import IncidentRecord, IncidentStore, new_incident_id


def _record(service: str, created_at: str, incident_id: str | None = None) -> IncidentRecord:
    return IncidentRecord(
        incident_id=incident_id or new_incident_id(service),
        service=service,
        created_at=created_at,
        alarm_name=f"{service}-5xx-rate",
        aws_region="us-east-1",
        severity="SEV2",
        summary="Elevated 5xx responses.",
        probable_cause="Bad deployment.",
        confidence="medium",
        impacted_resources=[{"resource": service, "resource_type": "ecs-service", "impact": "5xx"}],
        runbook_steps=["Roll back the deployment."],
        needs_human_review=False,
        raw_analysis=json.dumps({"summary": "Elevated 5xx responses."}),
    )


def test_put_and_get_roundtrip(incident_table):
    table_name, resource = incident_table
    store = IncidentStore(table_name, resource=resource)
    record = _record("payments", "2026-07-01T14:05:00.000Z", incident_id="inc-payments-x")

    store.put(record)
    item = store.get("inc-payments-x")

    assert item is not None
    assert item["service"] == "payments"
    assert item["severity"] == "SEV2"
    assert item["runbook_steps"] == ["Roll back the deployment."]


def test_query_by_service_returns_newest_first_within_window(incident_table):
    table_name, resource = incident_table
    store = IncidentStore(table_name, resource=resource)
    store.put(_record("payments", "2026-06-20T10:00:00.000Z"))
    store.put(_record("payments", "2026-06-28T10:00:00.000Z"))
    store.put(_record("payments", "2026-07-01T10:00:00.000Z"))
    store.put(_record("checkout", "2026-07-01T11:00:00.000Z"))

    items = store.query_by_service("payments", start_iso="2026-06-25T00:00:00")

    assert [item["created_at"] for item in items] == [
        "2026-07-01T10:00:00.000Z",
        "2026-06-28T10:00:00.000Z",
    ]
    assert all(item["service"] == "payments" for item in items)


def test_query_by_service_respects_limit(incident_table):
    table_name, resource = incident_table
    store = IncidentStore(table_name, resource=resource)
    for day in range(1, 6):
        store.put(_record("payments", f"2026-07-0{day}T10:00:00.000Z"))

    items = store.query_by_service("payments", limit=2)

    assert len(items) == 2
    assert items[0]["created_at"] == "2026-07-05T10:00:00.000Z"


def test_recent_returns_sorted_across_services(incident_table):
    table_name, resource = incident_table
    store = IncidentStore(table_name, resource=resource)
    store.put(_record("payments", "2026-07-01T10:00:00.000Z"))
    store.put(_record("checkout", "2026-07-02T10:00:00.000Z"))

    items = store.recent(limit=10)

    assert [item["service"] for item in items] == ["checkout", "payments"]


def test_from_analysis_applies_defaults_for_missing_fields(alarm_event):
    from functions.collector.handler import parse_alarm_event

    alarm = parse_alarm_event(alarm_event)
    record = IncidentRecord.from_analysis(alarm=alarm, analysis={})

    assert record.service == "payments-api"
    assert record.severity == "SEV3"
    assert record.confidence == "low"
    assert record.incident_id.startswith("inc-payments-api-")
    assert record.runbook_steps == []
