"""Regression checks for the paired benchmark and its lossless fixture formats."""

import json
from collections import Counter, defaultdict
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

import try_answer_context_format_benchmark as benchmark
from scripts.answer_context_format_fixtures import DATASET, build_fixtures, load_verified_dataset, verify_context
from src.agent.answer_context_format import FORMATS


@pytest.fixture(scope="module")
def questions():
    return load_verified_dataset(DATASET.read_bytes())


def test_fixture_edges_and_source_types(questions):
    cases = build_fixtures()
    assert len(questions) == 12
    assert set(Counter(question["category"] for question in questions).values()) == {2}
    assert all(list(question["contexts"]) == list(FORMATS) for question in questions)
    assert isinstance(cases[0][1].sql_payload["rows"][0]["avg_seconds"], Decimal)
    assert cases[2][1].sql_payload["rows"][0]["play_s"] == cases[2][1].sql_payload["rows"][1]["play_s"]
    assert cases[2][1].sql_payload["rows"][0]["session_id"] != cases[2][1].sql_payload["rows"][1]["session_id"]
    assert cases[6][1].sql_payload["columns"] == ["original", "d0", "derived"]
    zero_and_null = questions[8]["expected_value_references"]
    assert [(ref["derived_value"], ref["provided"]) for ref in zero_and_null[:4]] == [
        (None, False), (None, False), ("0.000000", True), ("0.000000", True),
    ]
    (omitted,) = [ref for ref in questions[9]["expected_value_references"] if not ref["provided"]]
    assert (omitted["row_identifier"], omitted["derived_value"], omitted["omission_reason"]) == (
        {"sid": 1002}, "120.000000", "derived_context_budget",
    )
    cut = cases[10][1].sql_payload
    assert (cut["truncated"], cut["context_truncated"], cut["original_row_count"], cut["included_row_count"]) == (
        True, True, 3, 2,
    )
    rag = cases[11][1].prepared.rag_evidence
    assert rag.retrieved_document_count == 3 and len(rag.documents) == 2
    assert all(doc.content in rag.context for doc in rag.documents)
    assert [doc.metadata["effective_at"].isoformat() for doc in rag.documents] == [
        "2026-09-26T10:00:00+09:00", "2026-09-28T18:00:00+09:00",
    ]


@pytest.mark.parametrize("fmt", FORMATS)
def test_validation_rejects_changed_derived_value(fmt):
    question, evidence = build_fixtures()[4]
    context = question["contexts"][fmt]
    assert '"150.0000"' in context
    with pytest.raises(ValueError, match="Calculation value, unit or evidence link changed"):
        verify_context(context.replace('"150.0000"', '"105.0000"', 1), fmt, evidence)


def test_williams_plan(questions):
    plan = benchmark.plan_generations(questions)
    assert [job["execution_order"] for job in plan] == list(range(1, 61))
    positions = Counter((job["context_format"], job["format_position"]) for job in plan)
    assert len(positions) == 25 and set(positions.values()) == {2, 3}
    pairs = defaultdict(list)
    for job in plan:
        pairs[job["question_id"]].append(job["context_format"])
    assert all(set(fmts) == set(FORMATS) for fmts in pairs.values())
    carryover = Counter(pair for fmts in pairs.values() for pair in zip(fmts, fmts[1:]))
    assert len(carryover) == 20 and set(carryover.values()) == {2, 3}


@pytest.fixture(scope="module")
def measured_plan(questions):
    # CI does not need a local model. The CLI --check measures with the actual Gemma tokenizer.
    tokenizer = SimpleNamespace(encode=lambda *_args, **_kwargs: SimpleNamespace(ids=[1, 2]))
    return benchmark.measure_plan(questions, benchmark.plan_generations(questions), tokenizer)


def test_sdk_mock_persistence_and_summary(questions, measured_plan, tmp_path):
    transport = benchmark.mock_transport(questions, measured_plan)
    folder = tmp_path / "mock"
    with OpenAI(base_url="http://127.0.0.1:11434/v1", api_key="mock", max_retries=0,
                http_client=httpx.Client(transport=transport)) as client:
        benchmark.execute_run(client, questions, measured_plan, {"mode": "mock", "plan": measured_plan}, folder)
    manifest = json.loads((folder / "run.json").read_bytes())
    results = json.loads((folder / "results.json").read_bytes())
    summary = json.loads((folder / "summary.json").read_bytes())
    assert (manifest["status"], manifest["result_count"]) == ("completed", 60)
    assert len(results) == 60 and sum(result["error"] is None for result in results) == 58
    assert results[0]["answer"] == "모의 응답" and results[0]["first_measured_response"] is True
    assert results[1]["error"].startswith("InternalServerError:") and results[1]["prompt_tokens"] is None
    assert results[2]["finish_reason"] == "length" and results[2]["completion_tokens"] == 5
    assert results[2]["answer"] is None
    assert results[2]["error"] == "AnswerResponseError: LLM answer exceeded the output token limit."
    assert results[3]["prompt_tokens"] is results[3]["completion_tokens"] is None
    assert all(row["evaluation"][key] is None for row in results for key in benchmark.SCORES)
    assert len(summary["paired_by_question"]) == 12
    assert all(data["overall_pass_rate_all_attempts"] is None for data in summary["by_format"].values())

    results[0]["evaluation"].update(numeric_accuracy=True, row_column_confusion=False, overall_pass=True)
    updated = benchmark.summarize(measured_plan, results)["by_format"]["format_a"]["semantic_scores"]
    assert updated["numeric_accuracy"]["rate"] == 1 and updated["row_column_confusion"]["rate"] == 0
    assert updated["hallucination"]["rate"] is None


def test_interruption_preserves_completed_items(questions, measured_plan, tmp_path, monkeypatch):
    transport = benchmark.mock_transport(questions, measured_plan)
    real = benchmark.run_generation

    def interrupt(client, entry, job):
        if job["execution_order"] == 2:
            raise KeyboardInterrupt()
        return real(client, entry, job)

    folder = tmp_path / "interrupted"
    monkeypatch.setattr(benchmark, "run_generation", interrupt)
    with OpenAI(base_url="http://127.0.0.1:11434/v1", api_key="mock", max_retries=0,
                http_client=httpx.Client(transport=transport)) as client, pytest.raises(KeyboardInterrupt):
        benchmark.execute_run(client, questions, measured_plan, {}, folder)
    assert json.loads((folder / "run.json").read_bytes())["status"] == "interrupted"
    assert len(json.loads((folder / "results.json").read_bytes())) == 1
    paired = json.loads((folder / "summary.json").read_bytes())["paired_by_question"]
    assert paired["ACF1_001"]["format_b"]["completed"] is False


@pytest.mark.parametrize("window, fits", [(4096, False), (8192, True)])
def test_server_guard_uses_allocated_window(window, fits):
    model = {"name": benchmark.MODEL, "digest": "mock-digest", "runner": "mlx", "context_length": window}
    ps_states = iter(([], [model]))

    def handle(request):
        path = request.url.path
        if path == "/api/chat":
            assert json.loads(request.content)["messages"] == []
            return httpx.Response(200, json={"done_reason": "load", "message": {"content": ""}})
        responses = {
            "/api/version": lambda: {"version": "0.40.19"},
            "/api/tags": lambda: {"models": [model]},
            "/api/ps": lambda: {"models": next(ps_states)},
            "/api/show": lambda: {"model_info": {"gemma4.context_length": 131072}},
        }
        return httpx.Response(200, json=responses[path]())

    with httpx.Client(base_url=benchmark.SERVER, transport=httpx.MockTransport(handle)) as client:
        state = benchmark.server_preflight(client, {"local_model_digest": "mock-digest"}, 6171, "30s")
    assert state["effective_context_window"] == window and state["fits"] is fits
