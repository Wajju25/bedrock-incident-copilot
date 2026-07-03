"""Ask natural-language questions about past incidents.

Retrieves incident records from DynamoDB (via the service+date GSI when a
service is given, otherwise a bounded scan of recent incidents) and asks
Claude on Amazon Bedrock to answer strictly from those records.

Examples:

    incident-ask "what happened with the payments service last week?" --service payments
    incident-ask "which incidents needed human review this month?" --days 30
    python -m cli.ask "summarize recurring causes for checkout" --service checkout --days 14
"""

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta

import boto3

from shared import prompts
from shared.bedrock import BedrockError, ConverseClient
from shared.config import DEFAULT_MODEL_ID, DEFAULT_TABLE_NAME
from shared.store import IncidentStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="incident-ask",
        description="Ask questions about past incidents stored by the incident copilot.",
    )
    parser.add_argument("question", help="Natural-language question about past incidents")
    parser.add_argument(
        "--service",
        help="Restrict retrieval to one service (uses the service+date GSI)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="How many days of history to retrieve (default: 7)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Maximum number of incident records to retrieve (default: 25)",
    )
    parser.add_argument(
        "--table",
        default=os.environ.get("INCIDENT_TABLE_NAME", DEFAULT_TABLE_NAME),
        help="DynamoDB table name (default: $INCIDENT_TABLE_NAME)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("BEDROCK_MODEL_ID", DEFAULT_MODEL_ID),
        help="Bedrock model id or inference profile id (default: $BEDROCK_MODEL_ID)",
    )
    parser.add_argument("--region", default=None, help="AWS region override")
    parser.add_argument("--profile", default=None, help="AWS named profile to use")
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=1024,
        help="Output token cap for the answer (default: 1024)",
    )
    return parser


def retrieve_incidents(
    store: IncidentStore,
    *,
    service: str | None,
    days: int,
    limit: int,
) -> list[dict]:
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    if service:
        return store.query_by_service(service, start_iso=since, limit=limit)
    incidents = store.recent(limit=limit)
    return [item for item in incidents if str(item.get("created_at", "")) >= since]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    store = IncidentStore(args.table, resource=session.resource("dynamodb"))

    incidents = retrieve_incidents(store, service=args.service, days=args.days, limit=args.limit)
    if not incidents:
        scope = f"service '{args.service}'" if args.service else "any service"
        print(f"No incidents found for {scope} in the last {args.days} days.")
        return 1

    client = ConverseClient(
        args.model,
        max_tokens=args.max_tokens,
        client=session.client("bedrock-runtime"),
    )
    try:
        answer = client.converse_text(
            system=prompts.ANSWER_SYSTEM_PROMPT,
            user_message=prompts.build_question_prompt(args.question, incidents),
        )
    except BedrockError as exc:
        print(f"Bedrock request failed: {exc}", file=sys.stderr)
        return 2

    print(f"Retrieved {len(incidents)} incident(s) from '{args.table}'.\n")
    print(answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
