"""Shared pytest fixtures for the incident copilot test suite."""

import json
import os
from pathlib import Path

import boto3
import pytest

EXAMPLES_DIR = Path(__file__).parent.parent / "examples"

# Guarantee no test ever touches a real AWS account.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SECURITY_TOKEN", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")


@pytest.fixture()
def alarm_event() -> dict:
    """The sample EventBridge alarm event shipped in examples/."""
    with open(EXAMPLES_DIR / "alarm-event.json") as handle:
        return json.load(handle)


@pytest.fixture()
def sample_analysis() -> dict:
    """A well-formed model analysis, mirroring the tool schema."""
    return {
        "summary": "The payments-api service is returning elevated 5xx responses.",
        "severity": "SEV2",
        "probable_cause": (
            "Deployment ecs-svc/4837291 rolled out task definition payments-api:87 "
            "minutes before connection-refused errors to payments-db began."
        ),
        "confidence": "medium",
        "impacted_resources": [
            {
                "resource": "payments-api",
                "resource_type": "ecs-service",
                "impact": "Elevated 5xx error rate",
            }
        ],
        "runbook_steps": [
            "Diff task definitions payments-api:86 and payments-api:87.",
            "Roll back the payments-api ECS service to task definition payments-api:86.",
        ],
        "needs_human_review": False,
    }


@pytest.fixture()
def incident_table():
    """A moto-backed DynamoDB table matching the Terraform definition."""
    from moto import mock_aws

    table_name = "test-incidents"
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        resource.create_table(
            TableName=table_name,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "incident_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "incident_id", "AttributeType": "S"},
                {"AttributeName": "service", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "service-date-index",
                    "KeySchema": [
                        {"AttributeName": "service", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        yield table_name, resource
