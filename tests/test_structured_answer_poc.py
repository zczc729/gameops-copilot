import json

import httpx
from openai import OpenAI
import pytest

import try_structured_answer_poc as poc


@pytest.fixture(scope="module")
def inputs():
    tokenizer = poc.load_answer_tokenizer()
    schema = poc.StructuredAnswer.model_json_schema()
    cases = poc.fixed_cases(
        poc.read_json(poc.SELECTION), poc.read_json(poc.LEGACY / "run.json"), tokenizer, "v1", schema,
    )
    return {case["question_id"]: case for case in cases}, schema


def completion(content, finish_reason, prompt_tokens):
    return {
        "id": "mock", "model": poc.MODEL, "created": 0, "object": "chat.completion",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 31, "total_tokens": prompt_tokens + 31},
    }


def test_fixed_cases_preserve_historical_scope(inputs):
    cases, _ = inputs
    assert list(cases) == [f"AG1_{ident:03}" for ident in (1, 6, 8, 11, 19, 24, 33, 34, 50, 51, 53, 54)]
    for case in cases.values():
        assert case["legacy"]["local_input_tokens"] == case["legacy"]["server_input_tokens"]
        assert case["context_sha256"] == poc.sha(case["context"])
    assert cases["AG1_008"]["evidence"]["sql_result"]["rows"] == []
    assert cases["AG1_019"]["answerability"] == "full"
    assert cases["AG1_019"]["answerability_by_v1_scope"] == "partial"
    assert cases["AG1_051"]["evidence"]["sql_result"]["truncated"] is True
    for suffix, included, original in (("053", 44, 100), ("054", 25, 45)):
        result = cases[f"AG1_{suffix}"]["evidence"]["sql_result"]
        assert (len(result["rows"]), result["original_row_count"]) == (included, original)
        assert result["context_truncated"] is True and result["truncated"] is False


@pytest.mark.parametrize(
    ("content", "finish_reason", "json_ok", "schema_ok", "stage"),
    [
        ('{"answerability":"none","claims":[],"limitations":[]}', "stop", True, False, "pydantic_validation"),
        ('{"answerability":"none",', "length", False, False, "finish_reason"),
        ('{"answerability":"none",', "stop", False, False, "json_parsing"),
        ("  ", "stop", False, None, "empty_content"),
    ],
)
def test_raw_http_and_usage_survive_generation_failure(inputs, content, finish_reason, json_ok, schema_ok, stage):
    cases, schema = inputs
    case = cases["AG1_050"]
    expected_tokens = case["structured_local_input_tokens"]
    body = json.dumps(completion(content, finish_reason, expected_tokens))
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text=body, headers={"Content-Type": "application/json"})

    with OpenAI(api_key="ollama", base_url="http://localhost/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(respond))) as client:
        result = poc.generate_case(client, case, "v1", schema)
    (request,) = requests
    assert request == poc.structured_request(case, "v1", schema)
    assert result["raw_http_response"] == body and result["raw_answer"] == content
    assert result["server_input_tokens"] == expected_tokens and result["output_tokens"] == 31
    assert result["finish_reason"] == finish_reason and result["answer_generation_ms"] >= 0
    assert result["generation_success"] is False and result["error"]["stage"] == stage
    assert result["json_parsing_success"] is json_ok
    assert result["pydantic_validation_success"] is schema_ok


def test_reference_checks_keep_null_and_identify_out_of_scope_references(inputs):
    cases, _ = inputs
    answer = poc.StructuredAnswer.model_validate({
        "answerability": "full", "limitations": [],
        "claims": [
            {"kind": "sql_value", "label": "환불 ID",
             "evidence_ref": {"source": "sql", "row_index": 0, "column_name": "refund_id"}},
            {"kind": "text", "text": "주장", "evidence_refs": [
                {"source": "sql", "row_index": 99, "column_name": "unknown"},
                {"source": "rag", "document_number": 1},
                {"source": "sql_result"},
            ]},
        ],
    })
    valid, bad_cell, bad_doc, result = poc.inspect_references(answer, cases["AG1_006"]["evidence"])
    assert valid["cell_available"] is True and valid["cell_value"] is None
    assert bad_cell["row_valid"] is bad_cell["column_valid"] is bad_cell["cell_available"] is False
    assert bad_doc["document_valid"] is False and bad_doc["document"] is None
    assert result["sql_result_usable"] is True and result["complete_empty_result"] is False
    rag = poc.inspect_references(answer, cases["AG1_033"]["evidence"])
    assert rag[2]["document_valid"] is True and rag[2]["document"]["content"]
    assert rag[3]["sql_result_usable"] is False


def test_sequential_run_preserves_http_failure_skips_budget_and_continues(inputs):
    cases, schema = inputs
    cases = [cases[ident] for ident in ("AG1_001", "AG1_053", "AG1_008")]
    payload = {
        "answerability": "full", "limitations": [],
        "claims": [{"kind": "text", "text": "일치하는 행 없음", "evidence_refs": [{"source": "sql_result"}]}],
    }
    calls, rows = [], []

    def respond(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(503, json={"error": {"message": "unavailable"}})
        return httpx.Response(200, json=completion(json.dumps(payload), "stop", cases[-1]["structured_local_input_tokens"]))

    with OpenAI(api_key="ollama", base_url="http://localhost/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(respond))) as client:
        poc.run_cases(client, cases, {"AG1_001", "AG1_008"}, lambda: None, "v1", schema, rows.append)
    assert len(calls) == 2
    failure, skipped, valid = [row["structured"] for row in rows]
    assert failure["http_status"] == 503 and json.loads(failure["raw_http_response"])["error"]
    assert failure["status"] == "generation_failed" and failure["usage"] is None
    assert skipped["status"] == "input_budget_exceeded" and skipped["llm_called"] is False
    assert valid["validated_answer"] == payload and valid["generation_success"] is True
    assert valid["reference_checks"][0]["complete_empty_result"] is True
    assert valid["answerability_match"] is True and valid["local_server_input_tokens_match"] is True
