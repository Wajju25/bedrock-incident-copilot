"""Converse wrapper tests using stubbed bedrock-runtime responses."""

import json

import boto3
import pytest
from botocore.stub import Stubber

from shared.bedrock import (
    BedrockError,
    ContextTooLargeError,
    ConverseClient,
    ModelResponseError,
    extract_json,
)

MODEL_ID = "anthropic.claude-sonnet-4-5"
TOOL_NAME = "record_incident_analysis"
TOOL_SCHEMA = {"type": "object", "properties": {"summary": {"type": "string"}}}


def _make_client(stubbed_responses=None):
    raw = boto3.client("bedrock-runtime", region_name="us-east-1")
    stubber = Stubber(raw)
    client = ConverseClient(
        MODEL_ID,
        client=raw,
        max_retries=2,
        backoff_base_seconds=0.0,
        sleep=lambda _seconds: None,
    )
    return client, stubber


def _tool_use_response(tool_input):
    return {
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "toolUse": {
                            "toolUseId": "tooluse_abc123",
                            "name": TOOL_NAME,
                            "input": tool_input,
                        }
                    }
                ],
            }
        },
        "stopReason": "tool_use",
        "usage": {"inputTokens": 900, "outputTokens": 210, "totalTokens": 1110},
        "metrics": {"latencyMs": 1500},
    }


def _text_response(text):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 500, "outputTokens": 90, "totalTokens": 590},
        "metrics": {"latencyMs": 800},
    }


def _converse_structured(client):
    return client.converse_structured(
        system="system prompt",
        user_message="user message",
        tool_name=TOOL_NAME,
        tool_schema=TOOL_SCHEMA,
        tool_description="record the analysis",
    )


class TestConverseStructured:
    def test_parses_forced_tool_use_block(self):
        client, stubber = _make_client()
        expected = {"summary": "db connection pool exhausted", "severity": "SEV2"}
        stubber.add_response("converse", _tool_use_response(expected))
        with stubber:
            assert _converse_structured(client) == expected

    def test_falls_back_to_json_embedded_in_text(self):
        client, stubber = _make_client()
        text = 'Here is my analysis:\n```json\n{"summary": "recovered from text"}\n```'
        stubber.add_response("converse", _text_response(text))
        with stubber:
            assert _converse_structured(client) == {"summary": "recovered from text"}

    def test_raises_when_response_has_no_structure(self):
        client, stubber = _make_client()
        stubber.add_response("converse", _text_response("no json here at all"))
        with stubber, pytest.raises(ModelResponseError):
            _converse_structured(client)

    def test_retries_throttling_then_succeeds(self):
        client, stubber = _make_client()
        stubber.add_client_error("converse", service_error_code="ThrottlingException")
        stubber.add_client_error("converse", service_error_code="ThrottlingException")
        stubber.add_response("converse", _tool_use_response({"summary": "after retries"}))
        with stubber:
            assert _converse_structured(client) == {"summary": "after retries"}
        stubber.assert_no_pending_responses()

    def test_gives_up_after_max_retries(self):
        client, stubber = _make_client()
        for _ in range(3):  # max_retries=2 means 3 attempts total
            stubber.add_client_error("converse", service_error_code="ThrottlingException")
        with stubber, pytest.raises(BedrockError):
            _converse_structured(client)
        stubber.assert_no_pending_responses()

    def test_does_not_retry_non_retryable_errors(self):
        client, stubber = _make_client()
        stubber.add_client_error("converse", service_error_code="ValidationException")
        with stubber, pytest.raises(BedrockError):
            _converse_structured(client)
        stubber.assert_no_pending_responses()

    def test_refuses_oversized_prompts_before_calling_bedrock(self):
        raw = boto3.client("bedrock-runtime", region_name="us-east-1")
        client = ConverseClient(MODEL_ID, client=raw, max_input_chars=100)
        with pytest.raises(ContextTooLargeError):
            client.converse_structured(
                system="s" * 200,
                user_message="u" * 200,
                tool_name=TOOL_NAME,
                tool_schema=TOOL_SCHEMA,
                tool_description="d",
            )


class TestConverseText:
    def test_returns_concatenated_text(self):
        client, stubber = _make_client()
        stubber.add_response("converse", _text_response("The payments incident was caused by X."))
        with stubber:
            answer = client.converse_text(system="s", user_message="u")
        assert answer == "The payments incident was caused by X."


class TestExtractJson:
    def test_plain_object(self):
        assert extract_json('{"a": 1}') == {"a": 1}

    def test_object_inside_prose_and_fences(self):
        text = 'Sure! ```json\n{"a": {"b": [1, 2]}, "c": "x"}\n``` hope that helps'
        assert extract_json(text) == {"a": {"b": [1, 2]}, "c": "x"}

    def test_braces_inside_strings_do_not_confuse_the_scanner(self):
        payload = {"msg": 'error {code} at "line 3"', "ok": True}
        assert extract_json(f"prefix {json.dumps(payload)} suffix") == payload

    def test_returns_none_for_arrays_and_garbage(self):
        assert extract_json("[1, 2, 3]") is None
        assert extract_json("not json at all") is None
        assert extract_json("{broken: json}") is None
