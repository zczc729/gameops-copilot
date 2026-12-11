import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
from openai import APIStatusError
from openai.types.chat import ChatCompletion
import pytest

import try_router_regression_benchmark as benchmark
from src.agent.prompts.router import DEFAULT_PROMPT_VERSION, ROUTER_PROMPT_V4, get_router_prompt
from src.agent.router import (
    DEFAULT_ROUTER_RESPONSE_FORMAT,
    RouterResponseError,
    classify_route,
    extract_router_response_content,
    parse_router_response,
)

QUESTION = "원본 질문을 보존하고 비교해 주세요."
MODEL = benchmark.MODEL
SQL = {"route": "sql", "sql_question": QUESTION, "rag_question": None}
RAG = {"route": "rag", "sql_question": None, "rag_question": QUESTION}
BOTH = {"route": "both", "sql_question": "  조회\t", "rag_question": " 문서 검색\n"}
ENDPOINT = "http://127.0.0.1:11435/v1"


def completion(content, finish="stop", model=MODEL):
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [{"index": 0, "finish_reason": finish,
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 21, "completion_tokens": 6, "total_tokens": 27,
                  "prompt_tokens_details": {"cached_tokens": 4}},
    }


def read(output, name):
    return json.loads((output / name).read_text())


@pytest.mark.parametrize(("overrides", "message"), [
    ({"choices": []}, "no choices"),
    ({"finish": "length"}, "Unexpected finish reason: length"),
    ({"finish": "content_filter"}, "Unexpected finish reason: content_filter"),
    ({"finish": "tool_calls"}, "Unexpected finish reason: tool_calls"),
    ({"content": None}, "empty content"),
    ({"content": ""}, "empty content"),
    ({"content": " \n\t"}, "empty content"),
])
def test_extract_rejects_invalid_completion(overrides, message):
    arguments = {"content": " {}", **overrides}
    choices = arguments.pop("choices", None)
    payload = completion(**arguments)
    if choices is not None:
        payload["choices"] = choices
    with pytest.raises(RouterResponseError, match=message):
        extract_router_response_content(ChatCompletion.model_validate(payload))


def test_extract_preserves_exact_content():
    raw = ' \n {"route":"rag","sql_question":null,"rag_question":"정책"}\t'
    assert extract_router_response_content(ChatCompletion.model_validate(completion(raw))) == raw


def test_json_decode_cause_and_value_error_compatibility():
    with pytest.raises(RouterResponseError, match="invalid JSON") as caught:
        parse_router_response("{", QUESTION)
    assert isinstance(caught.value, ValueError)
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)


@pytest.mark.parametrize(("data", "message"), [
    (None, "JSON object"),
    (["sql"], "JSON object"),
    ({"route": ["sql"]}, "Invalid route"),
    ({"route": "sql", "sql_question": QUESTION}, "Required question fields"),
    ({**BOTH, "sql_question": 1}, "must be strings"),
    ({**BOTH, "rag_question": None}, "must be strings"),
    ({**BOTH, "sql_question": ""}, "must not be empty"),
    ({**BOTH, "rag_question": "\t\u3000"}, "must not be empty"),
])
def test_parse_reports_explicit_validation_errors(data, message):
    with pytest.raises(RouterResponseError, match=message):
        parse_router_response(json.dumps(data), QUESTION)


@pytest.mark.parametrize(("data", "expected"), [
    ({"route": "sql", "sql_question": None, "rag_question": "추가 검색"}, SQL),
    ({"route": "rag", "sql_question": 1, "rag_question": "다른 질문"}, RAG),
    (BOTH, {"route": "both", "sql_question": "조회", "rag_question": "문서 검색"}),
])
def test_parse_returns_compatible_structures(data, expected):
    assert parse_router_response(json.dumps(data), QUESTION) == expected


def test_v4_registration_and_default_configuration():
    assert get_router_prompt("v4") == ROUTER_PROMPT_V4
    assert DEFAULT_PROMPT_VERSION == "v1"
    assert DEFAULT_ROUTER_RESPONSE_FORMAT == "json_object"
    client = Mock()
    client.chat.completions.create.return_value = ChatCompletion.model_validate(completion(json.dumps(BOTH)))
    classify_route(client, QUESTION, prompt_version="v4", response_format="json_schema")
    arguments = client.chat.completions.create.call_args.kwargs
    assert arguments["response_format"]["json_schema"]["schema"] == benchmark.ROUTER_RESPONSE_SCHEMA
    assert arguments["messages"] == [{"role": "system", "content": ROUTER_PROMPT_V4},
                                     {"role": "user", "content": QUESTION}]
    assert client.chat.completions.create.call_count == 1


def test_sdk_error_propagates_once():
    request = httpx.Request("POST", ENDPOINT + "/chat/completions")
    sdk_error = APIStatusError("service unavailable", response=httpx.Response(503, request=request), body=None)
    client = Mock()
    client.chat.completions.create.side_effect = sdk_error
    with pytest.raises(APIStatusError) as caught:
        classify_route(client, QUESTION)
    assert caught.value is sdk_error
    client.chat.completions.create.assert_called_once()


def test_offline_full_plan_does_not_open_any_clients(monkeypatch, tmp_path):
    monkeypatch.setattr(benchmark, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(benchmark, "load_answer_tokenizer", Mock(side_effect=AssertionError("tokenizer")))
    monkeypatch.setattr(benchmark, "HTTPClient", Mock(side_effect=AssertionError("HTTP")))
    output, status = benchmark.run_benchmark(benchmark.parse_args([]))
    run = read(output, "run.json")
    pre = read(output, "preflight.json")
    summary = read(output, "summary.json")
    assert status == run["status"] == "completed"
    assert run["scope"] == "full"
    assert len(run["schedule"]) == 270
    assert "".join(step["group"] for step in run["schedule"][:9]) == "ABCBCACAB"
    assert set(pre["rotation_counts"].values()) == {30}
    assert summary["overall"]["generation_requests"] == 0
    assert summary["overall"]["unattempted"] == 270
    assert summary["groups"]["A"]["combined"]["route_accuracy"]["final_route_accuracy"]["value"] is None
    assert read(output, "results.json") == []
    assert (output / "results.jsonl").read_bytes() == b""


def test_partial_plan_preserves_rotation_and_rejects_mismatched_dataset():
    items, _ = benchmark.load_datasets()
    full = benchmark.make_plan(items, ["router", "e2e"], [], "ABC")
    focus = benchmark.make_plan(items, ["e2e"], ["E2E1_011"], "AC")
    assert [step["group"] for step in focus] == [
        step["group"] for step in full if step["question_id"] == "E2E1_011" and step["group"] != "B"]
    with pytest.raises(ValueError, match="outside"):
        benchmark.make_plan(items, ["router"], ["E2E1_011"], "ABC")


def test_duplicate_detection_does_not_mutate_questions():
    original = {"question": "Ａ   b"}
    items = {("router", "R"): original, ("e2e", "E"): {"question": "a b"}}
    overlaps = benchmark.check_duplicates(items)
    assert overlaps["exact_count"] == 0 and overlaps["normalized_count"] == 1
    assert overlaps["cross_dataset_pairs"][0] == {"router_question_id": "R", "e2e_question_id": "E", "exact": False}
    assert items["router", "R"] is original


@pytest.fixture
def fake_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("GAMEOPS_OLLAMA_BASE_URL", ENDPOINT)
    monkeypatch.setattr(benchmark, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(benchmark, "load_answer_tokenizer", lambda: SimpleNamespace(
        model_digest=benchmark.MODEL_DIGEST, runner="mlx", tokenizer=object()))
    monkeypatch.setattr(benchmark, "count_answer_input_tokens", lambda tokenizer, messages: 21)
    real_client = httpx.Client
    sent = []
    state = {"context": 8192, "version": benchmark.OLLAMA_VERSION, "loaded": False, "responses": []}
    row = {"name": MODEL, "digest": benchmark.MODEL_DIGEST, "runner": "mlx"}

    def respond(request):
        sent.append(request)
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": state["version"]})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [row]})
        if path == "/api/ps":
            models = [{**row, "context_length": state["context"]}] if state["loaded"] else []
            return httpx.Response(200, json={"models": models})
        if path == "/api/chat":
            assert json.loads(request.content)["messages"] == []
            state["loaded"] = True
            return httpx.Response(200, json={"done_reason": "load", "eval_count": 0})
        assert path == "/v1/chat/completions"
        response = state["responses"].pop(0)
        if callable(response):
            return response()
        return response

    def client(*args, **kwargs):
        return real_client(*args, **kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(benchmark, "HTTPClient", client)
    return state, sent


def test_runtime_preflight_loads_without_completions(fake_runtime):
    state, requests = fake_runtime
    output, status = benchmark.run_benchmark(benchmark.parse_args(["--runtime-preflight"]))
    assert status == "completed" and state["loaded"]
    assert [request.url.path for request in requests if request.method == "POST"] == ["/api/chat"]
    assert read(output, "preflight.json")["runtime_before"]["context_window"] == 8192


def test_live_records_raw_and_normalized_outputs_and_continues_after_response_error(fake_runtime):
    state, requests = fake_runtime
    items, _ = benchmark.load_datasets()
    question = items["e2e", "E2E1_011"]["question"]
    state["responses"] = [
        httpx.Response(503, json={"error": {"message": "busy"}}),
        httpx.Response(200, json=completion(json.dumps({"route": "both", "sql_question": " ", "rag_question": "x"}))),
        httpx.Response(200, json=completion(json.dumps({**RAG, "sql_question": "부가 조회"}))),
    ]
    args = benchmark.parse_args(["--live", "--dataset", "e2e", "--question-id", "E2E1_011"])
    output, status = benchmark.run_benchmark(args)
    rows = read(output, "results.json")
    summary = read(output, "summary.json")
    assert status == "completed"
    assert [json.loads(line) for line in (output / "results.jsonl").read_text().splitlines()] == rows
    assert [row["generation_request_number"] for row in rows] == [1, 2, 3]
    assert [row["error_kind"] for row in rows] == ["sdk", "router_response", None]
    assert [row["final_outcome"] for row in rows] == ["failed", "invalid", "rag"]
    assert rows[2]["raw_sql_question"] == "부가 조회"
    assert rows[2]["router_result"] == {"route": "rag", "sql_question": None, "rag_question": question}
    assert rows[2]["cost"]["cached_input_tokens"] == 4
    calls = [request for request in requests if request.url.path == "/v1/chat/completions"]
    assert len(calls) == 3 and all(json.loads(request.content)["messages"][1] ==
                                   {"role": "user", "content": question} for request in calls)
    for row, call in zip(rows, calls, strict=True):
        assert row["http"]["request"] == json.loads(call.content)
    matrices = summary["overall"]["confusion_matrix"]
    assert matrices["raw"]["rag"] == {"sql": 0, "rag": 1, "both": 1, "invalid": 0, "failed": 1, "unattempted": 0}
    assert matrices["final"]["rag"]["invalid"] == 1 and matrices["final"]["rag"]["failed"] == 1
    assert summary["overall"]["route_accuracy"]["end_to_end_route_accuracy"]["value"] == pytest.approx(1 / 3)
    assert summary["overall"]["route_accuracy"]["conditional_final_route_accuracy"]["value"] == 1
    assert len(summary["focus_comparison"]["E2E1_011"]) == 3


def test_runtime_drift_aborts_and_retains_journal(fake_runtime):
    state, _ = fake_runtime

    def change_context():
        state["context"] = 4096
        return httpx.Response(200, json=completion(json.dumps(SQL)))

    state["responses"] = [change_context]
    args = benchmark.parse_args(["--live", "--dataset", "router", "--group", "A"])
    output, status = benchmark.run_benchmark(args)
    assert status == "failed"
    assert len(read(output, "results.json")) == 1
    assert read(output, "summary.json")["overall"]["unattempted"] == 59
    assert read(output, "preflight.json")["runtime_status"] == "failed"


def test_live_rejects_runtime_version_mismatch_before_model_load(fake_runtime):
    state, requests = fake_runtime
    state["version"] = "0.40.19"
    output, status = benchmark.run_benchmark(benchmark.parse_args(["--live"]))
    assert status == "failed"
    assert all(request.method == "GET" for request in requests)
    assert read(output, "summary.json")["overall"]["generation_requests"] == 0


def test_wrong_completion_payload_is_blocked_and_logged(monkeypatch, fake_runtime):
    original = benchmark.classify_route

    def use_wrong_question(client, question, **kwargs):
        return original(client, "unexpected question", **kwargs)

    monkeypatch.setattr(benchmark, "classify_route", use_wrong_question)
    _, requests = fake_runtime
    args = benchmark.parse_args(["--live", "--question-id", "E2E1_011"])
    output, status = benchmark.run_benchmark(args)
    assert status == "failed"
    assert all(request.url.path != "/v1/chat/completions" for request in requests)
    row = read(output, "results.json")[0]
    assert row["generation_request_count"] == 0
    assert row["error_kind"] == "integrity" and len(row["blocked_http_requests"]) == 1


def test_interrupted_generation_is_journaled(fake_runtime):
    state, _ = fake_runtime

    def interrupt():
        raise KeyboardInterrupt("test interrupt")

    state["responses"] = [interrupt]
    args = benchmark.parse_args(["--live", "--question-id", "E2E1_011"])
    output, status = benchmark.run_benchmark(args)
    assert status == "interrupted"
    rows = read(output, "results.json")
    assert len(rows) == 1 and rows[0]["error_kind"] == "interrupted"
    assert read(output, "summary.json")["overall"]["generation_requests"] == 1
    assert read(output, "summary.json")["overall"]["unattempted"] == 2
