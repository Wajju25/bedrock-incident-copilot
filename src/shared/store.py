"""DynamoDB incident store.

Table design:

* Partition key: ``incident_id`` (string) for direct lookups.
* GSI ``service-date-index``: partition ``service``, sort ``created_at``
  (ISO 8601 UTC, lexicographically sortable) for "what happened with the
  payments service last week" style queries.
"""

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Key

logger = logging.getLogger(__name__)

SERVICE_DATE_INDEX = "service-date-index"


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_incident_id(service: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"inc-{service}-{stamp}-{uuid4().hex[:8]}"


@dataclass(slots=True)
class IncidentRecord:
    """One triaged incident, as persisted to DynamoDB."""

    incident_id: str
    service: str
    created_at: str
    alarm_name: str
    aws_region: str
    severity: str
    summary: str
    probable_cause: str
    confidence: str
    impacted_resources: list[dict[str, str]] = field(default_factory=list)
    runbook_steps: list[str] = field(default_factory=list)
    needs_human_review: bool = False
    raw_analysis: str = "{}"

    @classmethod
    def from_analysis(
        cls,
        *,
        alarm: dict[str, Any],
        analysis: dict[str, Any],
        incident_id: str | None = None,
        created_at: str | None = None,
    ) -> "IncidentRecord":
        service = str(alarm.get("service") or "unknown")
        return cls(
            incident_id=incident_id or new_incident_id(service),
            service=service,
            created_at=created_at or utc_now_iso(),
            alarm_name=str(alarm.get("alarm_name") or "unknown"),
            aws_region=str(alarm.get("region") or "unknown"),
            severity=str(analysis.get("severity") or "SEV3"),
            summary=str(analysis.get("summary") or ""),
            probable_cause=str(analysis.get("probable_cause") or ""),
            confidence=str(analysis.get("confidence") or "low"),
            impacted_resources=list(analysis.get("impacted_resources") or []),
            runbook_steps=[str(step) for step in analysis.get("runbook_steps") or []],
            needs_human_review=bool(analysis.get("needs_human_review", False)),
            raw_analysis=json.dumps(analysis, default=str),
        )

    def to_item(self) -> dict[str, Any]:
        return asdict(self)


class IncidentStore:
    """Read/write access to the incident history table."""

    def __init__(self, table_name: str, *, resource: Any | None = None) -> None:
        dynamodb = resource or boto3.resource("dynamodb")
        self._table = dynamodb.Table(table_name)

    def put(self, record: IncidentRecord) -> None:
        self._table.put_item(Item=record.to_item())
        logger.info("stored incident %s (service=%s)", record.incident_id, record.service)

    def get(self, incident_id: str) -> dict[str, Any] | None:
        response = self._table.get_item(Key={"incident_id": incident_id})
        return response.get("Item")

    def query_by_service(
        self,
        service: str,
        *,
        start_iso: str | None = None,
        end_iso: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Newest-first incidents for a service, optionally within a window."""
        condition = Key("service").eq(service)
        if start_iso and end_iso:
            condition &= Key("created_at").between(start_iso, end_iso)
        elif start_iso:
            condition &= Key("created_at").gte(start_iso)
        elif end_iso:
            condition &= Key("created_at").lte(end_iso)
        response = self._table.query(
            IndexName=SERVICE_DATE_INDEX,
            KeyConditionExpression=condition,
            ScanIndexForward=False,
            Limit=limit,
        )
        return response.get("Items", [])

    def recent(self, *, limit: int = 25) -> list[dict[str, Any]]:
        """Best-effort recent incidents across all services.

        This is a bounded scan intended for the interactive CLI, not for a hot
        request path. Use :meth:`query_by_service` whenever the service is
        known.
        """
        response = self._table.scan(Limit=max(limit * 4, limit))
        items = response.get("Items", [])
        items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return items[:limit]
