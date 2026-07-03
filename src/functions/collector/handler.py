"""Context collector Lambda.

First state in the triage workflow. Takes the raw EventBridge "CloudWatch
Alarm State Change" event and enriches it with:

* recent error-shaped log lines via a CloudWatch Logs Insights query,
* the alarm's recent state-transition history,
* recent deployment activity (ECS service deployments and events, plus basic
  EKS cluster status when configured).

Every collection source fails soft: a failure is recorded in
``context.collection_errors`` and the pipeline continues with partial context,
because a triage on partial evidence still beats no triage at all.
"""

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3

from shared.logs import LogsInsightsClient

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_MAX_ALARM_HISTORY_ITEMS = 10
_MAX_ECS_EVENTS = 5

_SERVICE_DIMENSION_KEYS = ("ServiceName", "service", "Service", "app", "Application")


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def derive_service(
    alarm_name: str,
    dimensions: dict[str, str],
    description: str,
) -> str:
    """Best-effort service name derivation, in priority order.

    1. A well-known service dimension on the alarm's metric.
    2. A ``service=<name>`` token in the alarm description.
    3. The leading token of the alarm name (``payments-api-5xx`` -> ``payments``).
    """
    for key in _SERVICE_DIMENSION_KEYS:
        if dimensions.get(key):
            return dimensions[key]
    for token in description.replace(",", " ").split():
        if token.lower().startswith("service="):
            value = token.split("=", 1)[1].strip()
            if value:
                return value
    head = alarm_name.split("-", 1)[0].strip().lower()
    return head or "unknown"


def parse_alarm_event(event: dict[str, Any]) -> dict[str, Any]:
    """Normalize an EventBridge CloudWatch alarm state-change event."""
    detail = event.get("detail", {}) or {}
    state = detail.get("state", {}) or {}
    previous_state = detail.get("previousState", {}) or {}
    configuration = detail.get("configuration", {}) or {}
    description = configuration.get("description") or ""

    namespace = ""
    metric_name = ""
    dimensions: dict[str, str] = {}
    for metric_entry in configuration.get("metrics", []) or []:
        metric = (metric_entry.get("metricStat") or {}).get("metric") or {}
        if metric:
            namespace = metric.get("namespace", "")
            metric_name = metric.get("name", "")
            dimensions = dict(metric.get("dimensions", {}) or {})
            break

    alarm_name = detail.get("alarmName", "unknown-alarm")
    return {
        "alarm_name": alarm_name,
        "alarm_arn": (event.get("resources") or [""])[0],
        "state": state.get("value", "UNKNOWN"),
        "reason": state.get("reason", ""),
        "state_changed_at": state.get("timestamp", event.get("time", "")),
        "previous_state": previous_state.get("value", "UNKNOWN"),
        "region": event.get("region", os.environ.get("AWS_REGION", "")),
        "account": event.get("account", ""),
        "namespace": namespace,
        "metric_name": metric_name,
        "dimensions": dimensions,
        "description": description,
        "service": derive_service(alarm_name, dimensions, description),
    }


def _collect_alarm_history(
    alarm: dict[str, Any],
    errors: list[str],
    *,
    cloudwatch_client: Any | None = None,
) -> list[dict[str, str]]:
    try:
        client = cloudwatch_client or boto3.client("cloudwatch")
        response = client.describe_alarm_history(
            AlarmName=alarm["alarm_name"],
            HistoryItemType="StateUpdate",
            MaxRecords=_MAX_ALARM_HISTORY_ITEMS,
            ScanBy="TimestampDescending",
        )
        return [
            {
                "timestamp": str(_iso(item.get("Timestamp", ""))),
                "summary": item.get("HistorySummary", ""),
            }
            for item in response.get("AlarmHistoryItems", [])
        ]
    except Exception as exc:  # noqa: BLE001 - collection must fail soft
        logger.warning("alarm history collection failed: %s", exc)
        errors.append(f"alarm_history: {exc}")
        return []


def _collect_error_logs(
    alarm: dict[str, Any],
    errors: list[str],
    *,
    lookback_minutes: int,
    logs_client: LogsInsightsClient | None = None,
) -> list[dict[str, str]]:
    log_groups = _env_list("LOG_GROUP_NAMES")
    if not log_groups:
        errors.append("logs: no LOG_GROUP_NAMES configured")
        return []
    try:
        client = logs_client or LogsInsightsClient()
        end = datetime.now(UTC)
        start = end - timedelta(minutes=lookback_minutes)
        return client.run_query(
            log_group_names=log_groups,
            start_time=start,
            end_time=end,
            timeout_seconds=_env_int("LOGS_QUERY_TIMEOUT_SECONDS", 30),
        )
    except Exception as exc:  # noqa: BLE001 - collection (incl. LogsQueryError) fails soft
        logger.warning("logs insights collection failed: %s", exc)
        errors.append(f"logs: {exc}")
        return []


def _collect_deployments(
    alarm: dict[str, Any],
    errors: list[str],
    *,
    ecs_client: Any | None = None,
    eks_client: Any | None = None,
) -> dict[str, Any]:
    deployments: dict[str, Any] = {}

    ecs_cluster = os.environ.get("ECS_CLUSTER", "").strip()
    if ecs_cluster:
        try:
            client = ecs_client or boto3.client("ecs")
            response = client.describe_services(
                cluster=ecs_cluster,
                services=[alarm["service"]],
            )
            services = response.get("services", [])
            deployments["ecs"] = [
                {
                    "service": svc.get("serviceName", ""),
                    "deployments": [
                        {
                            "id": dep.get("id", ""),
                            "status": dep.get("status", ""),
                            "rollout_state": dep.get("rolloutState", ""),
                            "task_definition": dep.get("taskDefinition", ""),
                            "desired_count": dep.get("desiredCount", 0),
                            "running_count": dep.get("runningCount", 0),
                            "created_at": str(_iso(dep.get("createdAt", ""))),
                            "updated_at": str(_iso(dep.get("updatedAt", ""))),
                        }
                        for dep in svc.get("deployments", [])
                    ],
                    "recent_events": [
                        {
                            "created_at": str(_iso(evt.get("createdAt", ""))),
                            "message": evt.get("message", ""),
                        }
                        for evt in svc.get("events", [])[:_MAX_ECS_EVENTS]
                    ],
                }
                for svc in services
            ]
            for failure in response.get("failures", []):
                errors.append(f"ecs: {failure.get('arn')} {failure.get('reason')}")
        except Exception as exc:  # noqa: BLE001 - collection must fail soft
            logger.warning("ecs collection failed: %s", exc)
            errors.append(f"ecs: {exc}")

    eks_cluster = os.environ.get("EKS_CLUSTER", "").strip()
    if eks_cluster:
        try:
            client = eks_client or boto3.client("eks")
            cluster = client.describe_cluster(name=eks_cluster).get("cluster", {})
            deployments["eks_cluster"] = {
                "name": cluster.get("name", ""),
                "status": cluster.get("status", ""),
                "version": cluster.get("version", ""),
                "platform_version": cluster.get("platformVersion", ""),
                "health_issues": [
                    {
                        "code": issue.get("code", ""),
                        "message": issue.get("message", ""),
                    }
                    for issue in (cluster.get("health", {}) or {}).get("issues", [])
                ],
            }
        except Exception as exc:  # noqa: BLE001 - collection must fail soft
            logger.warning("eks collection failed: %s", exc)
            errors.append(f"eks: {exc}")

    return deployments


def collect_context(alarm: dict[str, Any]) -> dict[str, Any]:
    """Gather all enrichment context for a parsed alarm."""
    lookback_minutes = _env_int("LOOKBACK_MINUTES", 60)
    errors: list[str] = []
    context = {
        "lookback_minutes": lookback_minutes,
        "alarm_history": _collect_alarm_history(alarm, errors),
        "log_events": _collect_error_logs(alarm, errors, lookback_minutes=lookback_minutes),
        "deployments": _collect_deployments(alarm, errors),
        "collection_errors": errors,
    }
    logger.info(
        "collected context for alarm=%s: %s history items, %s log rows, %s warnings",
        alarm["alarm_name"],
        len(context["alarm_history"]),
        len(context["log_events"]),
        len(errors),
    )
    return context


def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    """Entry point: raw EventBridge alarm event in, enriched bundle out."""
    alarm = parse_alarm_event(event)
    return {"alarm": alarm, "context": collect_context(alarm)}
