"""Fixed-Evidence V2/V4 audit and mock-only generation coverage."""

import json
import sys
from unittest.mock import Mock

import httpx
import pytest
from openai import OpenAI

import try_answer_prompt_context_benchmark as runner
from scripts.evidence_processing_sources import canonical, sha
from src.agent.answer import build_answer_messages
from src.agent.context_budget import (
    calculate_input_token_budget,
    count_answer_input_tokens,
    load_answer_tokenizer,
)


@pytest.fixture(scope="module")
def tokenizer():
    try:
        return load_answer_tokenizer()
    except FileNotFoundError as exc:
        pytest.skip(f"requires installed Gemma tokenizer: {exc.filename}")


@pytest.fixture(scope="module")
def prepared(tokenizer):
    return runner.prepare(tokenizer, runner.source_hashes())


@pytest.fixture
def expected_over_budget(monkeypatch, prepared, over_budget):
    if not over_budget:
        return []

    preflight, _ = prepared
    question = preflight["questions"]["AG1_053"]
    variant = question["variants"]["D"]
    job = next(job for job in preflight["execution_plan"]
               if (job["question_id"], job["group"]) == ("AG1_053", "D"))
    target = build_answer_messages(
        question["evaluation_contract"]["question"], variant["context"], "v4",
    )
    tokens = preflight["input_budget"] + 1

    def count_with_overflow(encoder, messages):
        if messages == target:
            return tokens
        return count_answer_input_tokens(encoder, messages)

    monkeypatch.setattr(runner, "count_answer_input_tokens", count_with_overflow)
    return [{
        **job,
        "local_input_tokens": tokens,
        "remaining_input_tokens": -1,
        "input_token_delta_from_v2": tokens - question["variants"]["B"]["local_input_tokens"],
        "input_budget_exceeded": True,
    }]


def test_fixed_sample_reuses_36_responses_and_historical_judgments(prepared):
    preflight, rows = prepared
    ids = preflight["question_ids"]
    assert len(ids) == 18 and ids == sorted(set(ids)) == runner.ablation.IDS
    assert preflight["production_validator_pass_count"] == 18
    assert preflight["historical_semantic_review"]["overall_pass"] == {
        "A": {"passed": 8, "total": 18}, "B": {"passed": 4, "total": 18},
    }
    exclusions = preflight["historical_semantic_review"]["excluded_wrong_run_files"]
    assert len(exclusions) >= 4
    assert preflight["archived_response_matches"] == {"A": 18, "B": 18}
    assert len(rows) == 36
    assert all(row["generation_source"]["run_id"] == runner.ablation.SOURCE.name
               and not row["llm_called_this_run"] and row["raw_answer_sha256"] == sha(row["raw_answer"])
               for row in rows)
    failures = {(row["question_id"], row["group"], row["finish_reason"])
                for row in rows if not row["generation_success"]}
    assert failures == {("AG1_053", "A", "length"), ("AG1_053", "B", "length")}
    assert all(row["semantic_review"]["overall_pass"] is None for row in rows)
    assert set(preflight["prompt_check"]["historical_hash_matches"]) == {"v1", "v2", "v3"}


def test_full_message_measurement_and_pair_controls(prepared, tokenizer):
    preflight, _ = prepared
    final_run_path = runner.OUTPUT / "20261203_134439_472651"
    final_run = runner.read_json(final_run_path / "run.json")
    final_preflight = runner.read_json(final_run_path / "preflight.json")
    assert final_run["run_id"] == final_run_path.name and final_run["mode"] == "live"
    budget = calculate_input_token_budget(final_run["context_window"])
    assert budget == final_run["input_budget"] == preflight["input_budget"] == 6080
    assert preflight["context_utf8_and_sha256_matches"] == {"AC": 18, "BD": 18}
    assert preflight["user_message_utf8_and_sha256_matches"] == {"AC": 18, "BD": 18}
    for question in preflight["questions"].values():
        text = question["evaluation_contract"]["question"]
        variants = question["variants"]
        for archived, new in ("AC", "BD"):
            old, proposed = variants[archived], variants[new]
            assert old["context"].encode() == proposed["context"].encode()
            assert old["context_sha256"] == proposed["context_sha256"] == sha(old["context"])
            old_messages = build_answer_messages(text, old["context"], "v2")
            new_messages = build_answer_messages(text, proposed["context"], "v4")
            assert old_messages[1] == new_messages[1]
            assert old_messages[0] != new_messages[0]
            assert proposed["user_message_sha256"] == sha(new_messages[1]["content"])
            assert proposed["request_sha256"] != old["request_sha256"]
            tokens = count_answer_input_tokens(tokenizer.tokenizer, new_messages)
            assert proposed["local_input_tokens"] == tokens
            assert proposed["remaining_input_tokens"] == budget - tokens
            assert tokens <= budget and proposed["input_budget_exceeded"] is False
    assert preflight["input_budget_fit_count"] == final_preflight["input_budget_fit_count"] == 36
    assert preflight["over_budget"] == final_preflight["over_budget"] == []
    assert preflight["execution_plan"] == final_preflight["execution_plan"]
    assert sha(canonical(preflight["execution_plan"])) == final_run["execution_plan_sha256"]
    largest_d = preflight["max_input_by_group"]["D"]
    assert (largest_d["question_id"], largest_d["local_input_tokens"],
            largest_d["remaining_input_tokens"]) == ("AG1_053", 5985, 95)


def test_execution_plan_reproducible_and_alternates(prepared):
    preflight, _ = prepared
    jobs = runner.execution_plan(preflight["question_ids"], preflight["questions"])
    assert jobs == runner.execution_plan(preflight["question_ids"], preflight["questions"])
    assert [item["execution_order"] for item in jobs] == list(range(1, 37))
    assert "".join(item["group"] for item in jobs) == "CDDC" * 9
    assert [item["question_id"] for item in jobs[::2]] == preflight["question_ids"]
    assert [item["request_sha256"] for item in jobs] == [
        item["request_sha256"] for item in preflight["execution_plan"]
    ]


@pytest.mark.parametrize("invalid_guard", ["status", "over_budget", "execution_plan"])
def test_execute_rejects_failed_preflight_before_generation(monkeypatch, invalid_guard):
    fitting_job = {"input_budget_exceeded": False}
    overflowing_job = {"input_budget_exceeded": True}
    preflight = {"status": "pass", "over_budget": [], "execution_plan": [fitting_job]}
    preflight[invalid_guard] = {
        "status": "pending_runtime",
        "over_budget": [overflowing_job],
        "execution_plan": [fitting_job, overflowing_job],
    }[invalid_guard]
    capture, check, save = Mock(), Mock(), Mock()
    monkeypatch.setattr(runner, "capture_generation", capture)
    with pytest.raises(ValueError, match="Preflight did not pass"):
        runner.execute(None, preflight, "mock", check, save)
    capture.assert_not_called()
    check.assert_not_called()
    save.assert_not_called()


def test_archived_response_tampering_is_rejected(monkeypatch, tokenizer):
    read = runner.read_json

    def tampered(path):
        data = read(path)
        if path == runner.comparison.ABLATION / "results.json":
            data[0]["raw_answer"] += " changed"
        return data

    monkeypatch.setattr(runner, "read_json", tampered)
    with pytest.raises(ValueError, match=r"Historical question, Context or response mismatch: AG1_006/A"):
        runner.prepare(tokenizer, runner.source_hashes())


def test_runtime_uses_empty_messages_and_checks_historical_window(prepared, tokenizer):
    preflight, _ = prepared
    expected = preflight["expected_runtime"]
    loads = []

    def handle(request):
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": expected["server_version"]})
        if request.url.path == "/api/chat":
            loads.append(json.loads(request.content))
            return httpx.Response(200, json={"done": True, "done_reason": "load", "message": {"content": ""}})
        assert request.url.path == "/api/ps"
        models = [{"name": expected["model"], "runner": expected["runner"], "digest": expected["model_digest"],
                   "context_length": 8192}] if loads else []
        return httpx.Response(200, json={"models": models})

    with httpx.Client(base_url="http://localhost:11500", transport=httpx.MockTransport(handle)) as native:
        report = {}
        runner.runtime_preflight(native, tokenizer, expected, report)
        assert report["status"] == "pass" and report["runtime"] == expected
        assert len(loads) == 1 and loads[0]["messages"] == []
        assert report["load_only"]["input_tokens"] == report["load_only"]["output_tokens"] == 0
        with pytest.raises(ValueError, match="runtime differs"):
            runner.check_runtime(native, tokenizer, {**expected, "context_window": 4096})


def test_live_capture_saves_length_and_http_failures_then_continues(prepared):
    preflight, _ = prepared
    # Exercise the generation loop with three budget-fitting mock requests.
    jobs = preflight["execution_plan"][:3]
    sample = {**preflight, "status": "pass", "over_budget": [], "execution_plan": jobs}
    calls, checks, saved = [], [], []

    def handle(request):
        assert request.url.path == "/v1/chat/completions"
        job = jobs[len(calls)]
        question = preflight["questions"][job["question_id"]]
        variant = question["variants"][job["group"]]
        payload = json.loads(request.content)
        assert sha(canonical(payload)) == job["request_sha256"]
        assert payload["messages"] == build_answer_messages(
            question["evaluation_contract"]["question"], variant["context"], "v4",
        )
        if len(calls) == 1:
            response = httpx.Response(503, content=b'{"error":{"message":"busy"}}')
        else:
            finish = "length" if not calls else "stop"
            tokens = 2048 if finish == "length" else 21
            response = httpx.Response(200, json={
                "id": "mock", "object": "chat.completion", "created": 0, "model": "gemma4:e4b",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "  원문\n"},
                             "finish_reason": finish}],
                "usage": {"prompt_tokens": variant["local_input_tokens"], "completion_tokens": tokens,
                          "total_tokens": variant["local_input_tokens"] + tokens},
            })
        calls.append((request.content, response.content))
        return response

    with OpenAI(base_url="http://localhost:11500/v1", api_key="mock", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(handle))) as client:
        runner.execute(client, sample, "mock", lambda: checks.append(True), saved.append)
    assert len(saved) == len(calls) == 3 and len(checks) == 6
    assert [row["generation_success"] for row in saved] == [False, False, True]
    assert saved[0]["finish_reason"] == "length" and saved[0]["output_tokens"] == 2048
    assert saved[0]["raw_answer"] == saved[2]["raw_answer"] == "  원문\n"
    assert saved[0]["generated_answer"] is None and saved[2]["generated_answer"] == "원문"
    assert saved[1]["http_status"] == 503 and saved[1]["usage"] is None
    assert saved[2]["usage"]["total_tokens"] == saved[2]["local_input_tokens"] + 21
    for row, job, (request_bytes, response_bytes) in zip(saved, jobs, calls, strict=True):
        assert row["actual_request_sha256"] == job["request_sha256"]
        assert row["request_wire_sha256"] == sha(request_bytes)
        assert row["raw_http_response"].encode() == response_bytes
        assert row["raw_http_response_sha256"] == sha(response_bytes)
        assert row["answer_generation_ms"] >= 0
        assert row["generation_source"]["execution_order"] == job["execution_order"]
    stats = runner.group_stats(saved, 3)
    assert stats["output_limit_count"] == 1 and stats["output_tokens_total"] == 2069
    assert stats["statistics"]["output_tokens"]["median"] == 1034.5


@pytest.mark.parametrize(("live", "over_budget", "expected_status"), [
    (False, True, "blocked"), (True, True, "blocked"), (False, False, "preflight_completed"),
])
def test_cli_saves_new_run_without_opening_generation_client(
    tmp_path, monkeypatch, prepared, tokenizer, live, over_budget, expected_status, expected_over_budget,
):
    preflight, _ = prepared
    exceeded = expected_over_budget
    reports = []

    def mock_runtime(native, tokenizer, expected, report):
        assert native.base_url == "http://127.0.0.1:11500"
        reports.append(expected)
        report.update(runtime=expected, status="pass")

    monkeypatch.setattr(runner, "OUTPUT", tmp_path)
    monkeypatch.setattr(runner, "load_answer_tokenizer", lambda: tokenizer)
    monkeypatch.setattr(runner, "runtime_preflight", mock_runtime)
    monkeypatch.setattr(runner, "OpenAI", lambda **_: pytest.fail("generation client opened"))
    monkeypatch.setattr(sys, "argv", ["benchmark", "--ollama-port", "11500"] + (["--live"] if live else []))
    assert runner.main() == int(live)
    output, = tmp_path.iterdir()
    assert {file.name for file in output.iterdir()} == {
        "run.json", "preflight.json", "results.json", "summary.json",
    }
    run = runner.read_json(output / "run.json")
    summary = runner.read_json(output / "summary.json")
    saved_preflight = runner.read_json(output / "preflight.json")
    assert reports == [preflight["expected_runtime"]]
    assert run["source_sha256_unchanged"] and run["status"] == summary["status"] == expected_status
    assert saved_preflight["status"] == summary["preflight_status"] == (
        "blocked" if over_budget else "pass"
    )
    assert saved_preflight["generation_eligible"] is (not over_budget)
    assert saved_preflight["over_budget"] == summary["over_budget"] == exceeded
    assert saved_preflight["input_budget_fit_count"] == summary["input_budget_fit_count"] == 36 - len(exceeded)
    assert [job for job in saved_preflight["execution_plan"] if job["input_budget_exceeded"]] == exceeded
    if over_budget:
        assert "Fixed input budget exceeded" in run["error"]
        assert run["error"] == saved_preflight["error"] == summary["error"]
    assert summary["new_model_calls"] == 0 and run["result_count"] == 36
    assert summary["groups"]["A"]["reused"] == 18 and summary["groups"]["C"]["recorded"] == 0
    assert len(runner.read_json(output / "results.json")) == 36


def test_only_the_verified_context_budget_revision_matches_the_archive(monkeypatch):
    path = "src/agent/context_budget.py"
    historical_hash, current_hash = runner.ablation.OLLAMA_04021_COMPATIBLE_CONTEXT_BUDGET

    assert runner.ablation.matches_evaluation_a_implementation(path, historical_hash)
    assert not runner.ablation.matches_evaluation_a_implementation(path, "f" * 64)

    monkeypatch.setattr(runner.ablation, "sha", lambda _: current_hash)
    assert not runner.ablation.matches_evaluation_a_implementation("src/agent/answer.py", historical_hash)
    monkeypatch.setattr(runner.ablation, "sha", lambda _: "e" * 64)
    assert not runner.ablation.matches_evaluation_a_implementation(path, historical_hash)
