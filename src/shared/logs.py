"""CloudWatch Logs Insights helper with query polling."""

import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import boto3

logger = logging.getLogger(__name__)

#: Default query: recent error-shaped log lines, newest first.
DEFAULT_ERROR_QUERY = (
    "fields @timestamp, @logStream, @message"
    " | filter @message like /(?i)(error|exception|fail|fatal|timeout|refused)/"
    " | sort @timestamp desc"
    " | limit 50"
)

_TERMINAL_FAILURE_STATUSES = frozenset({"Failed", "Cancelled", "Timeout"})


class LogsQueryError(RuntimeError):
    """A Logs Insights query failed or did not complete in time."""


def _row_to_dict(row: list[dict[str, str]]) -> dict[str, str]:
    return {cell["field"]: cell["value"] for cell in row if "field" in cell}


class LogsInsightsClient:
    """Runs a Logs Insights query and polls until completion or timeout."""

    def __init__(self, *, client: Any | None = None, region: str | None = None) -> None:
        self._client = client or boto3.client("logs", region_name=region)

    def run_query(
        self,
        *,
        log_group_names: list[str],
        start_time: datetime,
        end_time: datetime,
        query_string: str = DEFAULT_ERROR_QUERY,
        timeout_seconds: float = 30.0,
        poll_interval_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> list[dict[str, str]]:
        """Execute a query and return result rows as field/value dicts.

        Raises :class:`LogsQueryError` on query failure or timeout. Callers in
        the collection pipeline treat this as a soft failure and continue with
        partial context.
        """
        if not log_group_names:
            return []

        response = self._client.start_query(
            logGroupNames=log_group_names,
            startTime=int(start_time.timestamp()),
            endTime=int(end_time.timestamp()),
            queryString=query_string,
        )
        query_id = response["queryId"]
        deadline = monotonic() + timeout_seconds

        while monotonic() < deadline:
            result = self._client.get_query_results(queryId=query_id)
            status = result.get("status", "Unknown")
            if status == "Complete":
                rows = [_row_to_dict(row) for row in result.get("results", [])]
                logger.info(
                    "logs insights query %s complete: %s rows from %s",
                    query_id,
                    len(rows),
                    log_group_names,
                )
                return rows
            if status in _TERMINAL_FAILURE_STATUSES:
                raise LogsQueryError(f"Logs Insights query {query_id} ended with status {status}")
            sleep(poll_interval_seconds)

        # Best effort cancel so the query does not keep running server-side.
        try:
            self._client.stop_query(queryId=query_id)
        except Exception:  # noqa: BLE001 - cancellation is best effort only
            logger.debug("failed to cancel logs insights query %s", query_id, exc_info=True)
        raise LogsQueryError(
            f"Logs Insights query {query_id} did not complete within {timeout_seconds}s"
        )
