from hashlib import sha256
import json
import sys
from unittest.mock import Mock

import httpx
from jsonschema import Draft202012Validator
from openai import OpenAI
import pytest

from src.agent.prompts.router import ROUTER_PROMPTS
from src.agent.router import (
    DEFAULT_ROUTER_RESPONSE_FORMAT,
    ROUTER_RESPONSE_SCHEMA,
    build_router_response_format,
    classify_route,
)
import try_router_response_format_poc as poc


QUESTION = "사용자가 입력한 원문 질문  "
SQL = {"route": "sql", "sql_question": "조회", "rag_question": None}
RAG = {"route": "rag", "sql_question": None, "rag_question": "문서"}
BOTH = {"route": "both", "sql_question": "  조회 ", "rag_question": " 문서  "}


def test_response_format_defaults_and_explicit_values():
    assert DEFAULT_ROUTER_RESPONSE_FORMAT == "json_object"
    assert build_router_response_format() == build_router_response_format("json_object") == {"type": "json_object"}
    assert build_router_response_format("json_schema") == {
        "type": "json_schema",
        "json_schema": {"name": "router_result", "strict": True, "schema": ROUTER_RESPONSE_SCHEMA},
    }


def test_unknown_format_is_rejected_before_model_call():
    client = Mock()
    with pytest.raises(ValueError, match="Invalid router response format"):
        build_router_response_format("unknown")
    with pytest.raises(ValueError, match="Invalid router response format"):
        classify_route(client, QUESTION, response_format="unknown")
    client.chat.completions.create.assert_not_called()


def test_router_prompts_match_phase_6_5_checkout():
    assert {key: sha256(prompt.encode()).hexdigest() for key, prompt in ROUTER_PROMPTS.items()} == {
        "v1": "f92af48a592c58851a72fdbc16a68dc022f7483b40f879a7cbe558a8de061a21",
        "v2": "15adc4abfc10cf4ebd485f5447fd0de741655d8d3812b29f8b9c77989edc6e65",
        "v3": "b77753de22efad17eb58bab7d30fbaa967f1c2f5b30a138f9c87b13c1e9a35ce",
        "v4": "1dcc374851d47b2ca34adc16d8253a16d073c0f0583ec51588266a8874c945c0",
    }



@pytest.mark.xfail(strict=True, raises=AssertionError, reason="V3 checkout differs from the historical PoC hash.")
def test_router_v3_matches_historical_poc_bytes():
    assert sha256(ROUTER_PROMPTS["v3"].encode()).hexdigest() == (
        "1a89c94b7ee00e3c4ce3de4d5cfca96288fe4b9ee332977158d601d3998003a7"
    )


@pytest.mark.parametrize("payload", [SQL, RAG, BOTH])
def test_valid_schema_branches(payload):
    Draft202012Validator.check_schema(ROUTER_RESPONSE_SCHEMA)
    contract = poc.raw_contract(json.dumps(payload), Draft202012Validator(ROUTER_RESPONSE_SCHEMA))
    assert contract["schema_valid"] is True
    assert contract["raw_contract_pass"] is True


@pytest.mark.parametrize(
    ("payload", "check", "schema_valid"),
    [
        ({**BOTH, "sql_question": None}, "active_strings", False),
        ({**BOTH, "rag_question": None}, "active_strings", False),
        ({**SQL, "sql_question": 1}, "active_strings", False),
        ({**SQL, "sql_question": ""}, "active_nonblank", False),
        ({**RAG, "rag_question": ""}, "active_nonblank", False),
        ({**BOTH, "sql_question": "\t \n"}, "active_nonblank", True),
        ({**RAG, "rag_question": " "}, "active_nonblank", True),
        ({**BOTH, "route": "other"}, "valid_route", False),
        ({**BOTH, "route": []}, "valid_route", False),
        ({**BOTH, "extra": 0}, "no_additional_fields", False),
        ({"route": "sql", "sql_question": "조회"}, "required_fields", False),
        ({"route": "rag", "rag_question": "문서"}, "required_fields", False),
        ({"sql_question": "조회", "rag_question": None}, "required_fields", False),
        ({**RAG, "sql_question": "조회"}, "inactive_null", False),
        ({**SQL, "rag_question": "문서"}, "inactive_null", False),
        ([], "is_object", False),
    ],
)
def test_invalid_raw_output(payload, check, schema_valid):
    contract = poc.raw_contract(json.dumps(payload), Draft202012Validator(ROUTER_RESPONSE_SCHEMA))
    assert contract["json_parsed"] is True
    assert contract[check] is False
    assert contract["schema_valid"] is schema_valid
    assert contract["raw_contract_pass"] is False


@pytest.mark.parametrize("content", [None, "```json\n{}\n```", "{", ["unexpected"]])
def test_unparseable_output_is_recorded(content):
    contract = poc.raw_contract(content, Draft202012Validator(ROUTER_RESPONSE_SCHEMA))
    assert contract["json_parsed"] is False
    assert contract["schema_valid"] is None
    assert contract["raw_contract_pass"] is False


@pytest.fixture
def evaluate_mock():
    def evaluate(arm, expected_route, response):
        requests = Mock(side_effect=response) if isinstance(response, Exception) else Mock(return_value=response)
        records = []
        trace = poc.HTTPTrace(records)
        with httpx.Client(transport=httpx.MockTransport(requests), event_hooks=trace.hooks()) as http:
            with OpenAI(api_key="mock", base_url="http://ollama.test/v1", max_retries=0, http_client=http) as client:
                row = poc.evaluate(client, trace, {"question_id": "sample", "question": QUESTION,
                                                   "expected_route": expected_route}, arm,
                                   Draft202012Validator(ROUTER_RESPONSE_SCHEMA))
        requests.assert_called_once()
        assert row["generation_call_count"] == 1
        assert row["http"]["wall_seconds"] >= 0
        assert row["http"]["url"] == "http://ollama.test/v1/chat/completions"
        assert row["http"]["request"] == {
            "model": "gemma4:e4b", "messages": [{"role": "system", "content": ROUTER_PROMPTS["v1"]},
                                              {"role": "user", "content": QUESTION}],
            "temperature": 0, "reasoning_effort": "none", "max_tokens": 512,
            "response_format": build_router_response_format(poc.FORMATS[arm]),
        }
        return row
    return evaluate


def completion(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 30, "completion_tokens": 10}})


@pytest.mark.parametrize("arm", poc.FORMATS)
@pytest.mark.parametrize(
    ("payload", "result"),
    [(SQL, {**SQL, "sql_question": QUESTION}), (RAG, {**RAG, "rag_question": QUESTION}),
     (BOTH, {**BOTH, "sql_question": "조회", "rag_question": "문서"})],
)
def test_actual_router_and_openai_sdk_preserve_result_contract(evaluate_mock, arm, payload, result):
    content = json.dumps(payload, ensure_ascii=False, indent=2)
    row = evaluate_mock(arm, payload["route"], completion(content))
    assert row["raw_model_response"] == content
    assert row["router_result"] == result
    assert row["router_error"] is None
    assert row["route_match"] is True
    assert row["single_route_preserved_original"] is (None if payload is BOTH else True)
    assert (row["input_tokens"], row["output_tokens"], row["finish_reason"]) == (30, 10, "stop")


@pytest.mark.parametrize("arm", poc.FORMATS)
def test_single_route_overwrite_does_not_hide_raw_contract_violation(evaluate_mock, arm):
    bad = {**SQL, "sql_question": None, "rag_question": "extra"}
    row = evaluate_mock(arm, "sql", completion(json.dumps(bad)))
    assert row["route_match"] is True
    assert row["raw_contract"]["raw_contract_pass"] is False
    assert row["router_result"] == {**SQL, "sql_question": QUESTION}


@pytest.mark.parametrize("arm", poc.FORMATS)
@pytest.mark.parametrize("invalid", [None, " \t "])
def test_both_operational_error_preserves_raw_response(evaluate_mock, arm, invalid):
    content = json.dumps({**BOTH, "sql_question": invalid})
    row = evaluate_mock(arm, "rag", completion(content))
    assert row["raw_model_response"] == content
    assert row["router_result"] is None
    assert row["router_error"]["type"] == "RouterResponseError"
    assert row["http"]["http_status"] == 200
    assert row["api_error"] is None


def test_retryable_http_failure_is_retained_without_regeneration(evaluate_mock):
    error = {"message": "schema grammar compilation failed", "type": "server_error"}
    row = evaluate_mock("B", "rag", httpx.Response(500, json={"error": error}))
    assert row["http"]["http_status"] == 500
    assert row["schema_request_error"] == error
    assert row["api_error"]["type"] == "InternalServerError"
    assert row["router_result"] is row["finish_reason"] is row["output_tokens"] is None


def test_transport_failure_preserves_request_and_elapsed_time(evaluate_mock):
    row = evaluate_mock("A", "rag", httpx.ConnectError("connection unavailable"))
    assert row["http"]["http_status"] is None
    assert row["api_error"]["type"] == "APIConnectionError"
    assert row["api_error"]["cause"] == "connection unavailable"
    assert row["router_result"] is None


@pytest.mark.parametrize("argv", [[], ["--preflight"]])
def test_preflight_never_opens_client_and_records_interleaved_order(monkeypatch, tmp_path, argv):
    monkeypatch.setattr(poc, "OUTPUT_DIR", tmp_path)
    unexpected = Mock(side_effect=AssertionError("offline preflight tried to contact Ollama"))
    monkeypatch.setattr(poc.httpx, "Client", unexpected)
    monkeypatch.setattr(poc, "OpenAI", unexpected)
    monkeypatch.setattr(sys, "argv", ["poc", *argv])
    poc.main()
    unexpected.assert_not_called()

    output, = tmp_path.iterdir()
    run = json.loads((output / "run.json").read_bytes())
    assert [(row["question_id"], row["arm"]) for row in run["schedule"]] == list(zip(
        [item for item in poc.QUESTION_IDS for _ in range(2)], "ABBAABBAAB"))
    preflight = json.loads((output / "preflight.json").read_bytes())
    assert preflight["runtime_status"] == "not_checked"
    assert preflight["schema_meta_validation"] == "pass"
    assert json.loads((output / "results.json").read_bytes()) == []
    assert json.loads((output / "summary.json").read_bytes())["generation_call_count"] == 0
