"""Phase 6-2 regression tests with the real Graph and controlled dependencies."""

from contextlib import ExitStack, nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import numpy as np
from openai import OpenAI
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from tokenizers import Tokenizer, models, pre_tokenizers

import try_end_to_end_benchmark as runner
from scripts import end_to_end_preflight as env
from scripts.end_to_end_metrics import check_provenance, compare_sql_result, evaluate_item, summarize
from scripts.end_to_end_trace import GraphTrace, ObservedTransport, execute_question, observe_graph
from src.agent.context_budget import AnswerTokenizer
from src.rag.document import RAGDocument
from src.rag.search_service import RAGSearchService
from src.sql_tool.sql_executor import SQLExecutionResult

STATES = {
    "model": env.MODEL, "model_digest": env.MODEL_DIGEST, "runner": "mlx",
    "server_version": "0.40.19", "context_window": 8192,
}
EXECUTED = "SELECT session_id FROM ops.v_session_details"
DOC = "policy-payment-refund-v1"


@pytest.fixture(scope="module")
def contracts():
    questions, validation, manifest = env.load_contracts()
    return {item["question_id"]: item for item in questions}, validation, manifest


@pytest.fixture
def tokenizer():
    local = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    local.pre_tokenizer = pre_tokenizers.Whitespace()
    return AnswerTokenizer(local, env.MODEL_DIGEST, "manifest", "tokenizer", 1, "gemma4", "mlx")


def docs(keys, *, long_tail=False):
    return [
        RAGDocument("knowledge_document", index + 1, f"근거 {index}",
                    "두 번째 문서 세부 사항 " * 1900 if long_tail and index == 1 else "정책 본문",
                    datetime(2026, 9, 1, tzinfo=timezone.utc),
                    {"document_type": "operation_policy", "effective_at": None, "game_version_id": None,
                     "platform": None, "stage_id": None}, key)
        for index, key in enumerate(keys)
    ]


def responses(trace, completions):
    def dispatch(request):
        if request.url.path == "/api/chat":
            assert json.loads(request.content)["messages"] == []
            payload = {"done": True, "done_reason": "load"}
        elif request.url.path == "/api/version":
            payload = {"version": STATES["server_version"]}
        elif request.url.path == "/api/ps":
            payload = {"models": [{"name": env.MODEL, "digest": env.MODEL_DIGEST, "runner": "mlx",
                                   "context_length": 8192}]}
        else:
            assert request.url.path == "/v1/chat/completions"
            assert all(type(value) in (int, float) for value in request.extensions["timeout"].values())
            assert completions, "an extra generation was attempted"
            content, reason, status = completions.pop(0)
            if status != 200:
                return httpx.Response(status, json={"error": "controlled completion failure"})
            payload = {
                "id": "controlled", "model": env.MODEL, "created": 1, "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                             "finish_reason": reason}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 5, "total_tokens": 305},
            }
        return httpx.Response(200, json=payload)

    return ObservedTransport(trace, httpx.MockTransport(dispatch), can_generate=True)


def completion_inputs(route, sql, answer_content="제어된 답변", finish="stop", answer_http=200):
    output = [(json.dumps({"route": route, "sql_question": "실제 SQL 하위 질문",
                           "rag_question": "실제 RAG 하위 질문"}), "stop", 200)]
    if route in {"sql", "both"}:
        output.append((json.dumps({"sql": sql}), "stop", 200))
    output.append((answer_content, finish, answer_http))
    return output


def service_for(documents):
    n = len(documents)
    vectors = np.array([[index, 1] for index in reversed(range(n))], dtype=float).reshape(n, 2)
    embedding = Mock()
    embedding.encode_query.return_value = np.array([1., 0.])
    ranker = Mock()
    ranker.predict.return_value = np.array(list(reversed(range(n)))[:3], dtype=float)
    return RAGSearchService(documents, vectors, embedding, ranker)


def db_stub(engine, monkeypatch, columns, rows, *, fails=False):
    connection = Mock()
    connection.begin.return_value = nullcontext()
    run_sql = connection.execution_options.return_value.exec_driver_sql
    if fails:
        run_sql.side_effect = SQLAlchemyError("controlled SQL dispatch failure")
    run_sql.return_value.keys.return_value = columns
    run_sql.return_value.mappings.return_value.fetchmany.return_value = rows
    connect = Mock(return_value=nullcontext(connection))
    monkeypatch.setattr(engine, "connect", connect)
    return run_sql


def invoke(monkeypatch, tokenizer, contracts, item_id, route, *, sql=EXECUTED,
           columns=None, rows=None, keys=(), long_tail=False, db_error=False, **answer_settings):
    items, validation, _ = contracts
    item = items[item_id]
    trace = GraphTrace()
    completions = completion_inputs(route, sql, **answer_settings)
    service = service_for(docs(keys, long_tail=long_tail))
    with ExitStack() as stack:
        engine = create_engine("sqlite://")
        stack.callback(engine.dispose)
        dispatch = db_stub(engine, monkeypatch, columns or ["session_id"], rows or [], fails=db_error)
        native = stack.enter_context(httpx.Client(base_url="http://controlled", transport=responses(trace, completions)))
        http = stack.enter_context(httpx.Client(transport=responses(trace, completions)))
        client = stack.enter_context(OpenAI(base_url="http://controlled/v1", api_key="fake",
                                           max_retries=0, http_client=http))
        graph = stack.enter_context(observe_graph(trace, service, engine, tokenizer, client, native, STATES))
        result = evaluate_item(item, execute_question(graph, trace, item["question"], tokenizer), validation)
    assert not completions
    return result, dispatch


@pytest.mark.parametrize(("item_id", "route", "sql_count", "rag_count"), [
    ("E2E1_009", "sql", 1, 0), ("E2E1_012", "rag", 0, 1), ("E2E1_028", "both", 1, 1),
])
def test_real_graph_paths_record_actual_http_and_no_gold(monkeypatch, tokenizer, contracts, item_id, route, sql_count, rag_count):
    failure_canary = "gold metadata sentinel never sent"
    item = contracts[0][item_id]
    monkeypatch.setitem(item, "required_facts", [failure_canary])
    case, dispatch = invoke(monkeypatch, tokenizer, contracts, item_id, route, keys=(DOC,))
    actual = case["actual"]
    assert case["graph_completed"] and case["semantic_evaluation"]["status"] == "pending"
    assert case["automatic"]["route_match"]
    assert actual["calls"] == {"router_generation": 1, "text_to_sql_generation": sql_count,
                               "answer_generation": 1, "generation": 2 + sql_count,
                               "provenance_generation": 0, "model_load_requests": 1,
                               "rag_query_embedding": rag_count, "rag_reranker": rag_count}
    requests = [r["request"] for r in actual["requests"] if r["kind"] == "generation"]
    assert requests[0]["messages"][1]["content"] == item["question"]
    assert failure_canary not in json.dumps(requests) and item_id not in json.dumps(requests)
    assert actual["answer"]["request"]["messages"][1]["content"].endswith(actual["evidence"]["answer_context"])
    assert actual["evidence"]["server_input_tokens"] == 300
    assert actual["evidence"]["local_input_tokens"] > 0
    assert actual["operation_seconds"]["answer_generation"] >= actual["answer"]["inference_http_seconds"]
    assert dispatch.call_count == sql_count
    if route == "both":
        assert actual["sql"]["question"] == "실제 SQL 하위 질문"
        assert actual["rag"]["question"] == "실제 RAG 하위 질문"
    if rag_count:
        assert actual["rag"]["dense_candidates"] == [{"source_key": DOC, "rank": 1, "score": 0.0}]
        assert actual["rag"]["reranked_candidates"] == [{"source_key": DOC, "rank": 1, "score": 0.0}]
    assert case["automatic"]["provenance"]["status"] == "pass"


@pytest.mark.parametrize(("sql", "db_error", "expected_status", "expected_dispatches"), [
    (None, False, "rejected", 0),
    ("SELECT * FROM ops.users", False, "validation_failed", 0),
    (EXECUTED, True, "execution_failed", 1),
])
def test_sql_failure_states(monkeypatch, tokenizer, contracts, sql, db_error, expected_status, expected_dispatches):
    case, dispatch = invoke(monkeypatch, tokenizer, contracts, "E2E1_010", "sql", sql=sql, db_error=db_error)
    assert case["graph_completed"]
    assert case["actual"]["sql"]["status"] == expected_status
    assert case["automatic"]["explicit_sql_rejection"] == (expected_status == "rejected")
    assert case["automatic"]["provenance"]["checks"]["no_view_when_sql_not_provided"]
    assert dispatch.call_count == expected_dispatches


def test_empty_result_is_success(monkeypatch, tokenizer, contracts):
    sql = "SELECT occurred_at, crash_code FROM ops.v_crash_event_details WHERE crash_event_id = 0"
    case, dispatch = invoke(monkeypatch, tokenizer, contracts, "E2E1_006", "sql", sql=sql,
                            columns=["occurred_at", "crash_code"])
    dispatch.assert_called_once()
    assert case["actual"]["sql"]["execution_status"] == "success"
    assert case["actual"]["sql"]["returned_row_count"] == 0
    assert case["automatic"]["sql_result"]["status"] == "match"
    assert case["automatic"]["provenance"]["checks"]["zero_row_view_display"]


def test_sql_decimal_null_alias_and_timezone():
    gold = "SELECT AVG(duration_seconds) AS avg_duration_seconds, started_day_kst, occurred_at FROM ops.v_session_details"
    actual = "SELECT AVG(x.duration_seconds) AS average, started_day_kst, occurred_at FROM ops.v_session_details AS x"
    expected = {"columns": ["avg_duration_seconds", "started_day_kst", "occurred_at"], "truncated": False,
                "rows": [{"avg_duration_seconds": "123.00000000000000000001", "started_day_kst": "2026-10-01",
                          "occurred_at": "2026-10-01T09:00:00+09:00"},
                         {"avg_duration_seconds": None, "started_day_kst": None, "occurred_at": None}]}
    rows = [{"average": Decimal("123.00000000000000000001"), "started_day_kst": date(2026, 10, 1),
             "occurred_at": datetime(2026, 10, 1, tzinfo=timezone.utc)},
            {"average": None, "started_day_kst": None, "occurred_at": None}]
    result = SQLExecutionResult(["average", "started_day_kst", "occurred_at"], rows, False, actual)
    contract = {"order_sensitive_result": True}
    compared = compare_sql_result(expected, result, contract, gold)
    assert compared["column_mapping"]["avg_duration_seconds"] == "average"
    assert compared["status"] == "match"
    rows[0]["average"] = Decimal("123.00000000000000000002")
    assert compare_sql_result(expected, result, contract, gold)["status"] == "mismatch"
    rows[0]["average"] = float(123)
    assert compare_sql_result(expected, result, contract, gold)["status"] == "mismatch"
    assert compare_sql_result(expected, replace(result, executed_sql=actual.replace("AVG", "MIN")),
                              contract, gold)["status"] == "review_required"


@pytest.mark.parametrize(("rows", "ordered", "status"), [
    ([2, 1, 1], False, "match"), ([2, 1, 1], True, "mismatch"), ([1, 2, 2], False, "mismatch"),
    ([1.0, 1, 2], False, "mismatch"), ([True, 1, 2], False, "mismatch"),
])
def test_sql_result_order_duplicates_and_types(rows, ordered, status):
    expected = {"columns": ["session_id"], "rows": [{"session_id": value} for value in [1, 1, 2]], "truncated": False}
    result = SQLExecutionResult(["session_id"], [{"session_id": value} for value in rows], False, EXECUTED)
    assert compare_sql_result(expected, result, {"order_sensitive_result": ordered}, EXECUTED)["status"] == status


def test_coincidental_sql_result_keeps_semantic_review(monkeypatch, tokenizer, contracts):
    item = contracts[0]["E2E1_002"]
    expected = item["expected_sql_result"]
    case, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_002", "sql",
                     sql=item["gold_sql"].replace("2026-10-02", "2026-10-03"),
                     columns=expected["columns"], rows=expected["rows"])
    check = case["automatic"]["sql_result"]
    assert check["status"] == "match" and check["semantic_status"] == "pending"
    assert case["automatic"]["special"]["result_match_does_not_establish_date_filter_semantics"]


def test_rag_search_miss_context_miss_and_no_required_documents(monkeypatch, tokenizer, contracts):
    absent, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_012", "rag", keys=("irrelevant",))
    clipped, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_012", "rag",
                        keys=("irrelevant", DOC), long_tail=True)
    unsupported, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_019", "rag", keys=("irrelevant",))
    assert absent["automatic"]["rag"]["retrieval"]["recall"] == 0
    assert clipped["automatic"]["rag"]["retrieval"]["recall"] == 1
    assert clipped["automatic"]["rag"]["context"]["recall"] == 0
    assert clipped["automatic"]["rag"]["retrieved_then_omitted"] == [DOC]
    assert unsupported["automatic"]["rag"]["status"] == "no_required_sources"
    assert unsupported["semantic_evaluation"]["status"] == "pending"
    summary = summarize([absent, clipped, unsupported],
                        [contracts[0]["E2E1_012"], contracts[0]["E2E1_012"], contracts[0]["E2E1_019"]],
                        mode="controlled", status="completed")
    rag = summary["rag"]["by_actual_stage_attempt"]
    assert rag["retrieval"]["micro_recall"] == {"numerator": 1, "denominator": 2, "value": 0.5}
    assert rag["context"]["micro_recall"]["numerator"] == 0


def test_gold_export_count_is_not_used_for_actual_provenance(monkeypatch, tokenizer, contracts):
    rows = [{"session_id": i, "end_reason": "상세 원인 확인 " * 35} for i in range(501)]
    cut, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_009", "sql", rows=rows,
                    sql="SELECT session_id, end_reason FROM ops.v_session_details",
                    columns=["session_id", "end_reason"],
                    answer_content="원문 🎮 é\n\n```text\n코드")
    case = cut["automatic"]
    assert case["provenance"]["status"] == "pass"
    assert case["provenance"]["checks"]["raw_utf8_preserved"]
    assert case["special"]["export"]["gold_uncapped_rows"] == 838
    assert case["special"]["export"]["actual_returned_rows"] == 500
    assert 0 < case["special"]["export"]["actual_included_rows"] < 500
    assert case["special"]["export"]["actual_executor_truncated"]
    assert case["provenance"]["checks"]["row_count_display"]
    actual = cut["actual"]
    actual["answer"]["final_answer"] = actual["answer"]["final_answer"].replace("500개 행", "838개 행")
    assert check_provenance(actual, actual["evidence"]["scope"])["status"] == "fail"

    limited, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_009", "sql",
                        sql=EXECUTED + " LIMIT 1", rows=[{"session_id": 1}])
    export = limited["automatic"]["special"]["export"]
    assert export["actual_query_has_outer_limit"] and not export["actual_executor_truncated"]
    assert limited["automatic"]["provenance"]["expected_limitations"] == []


@pytest.mark.parametrize(("settings", "status"), [
    ({"answer_content": ""}, "failed"),
    ({"finish": "length"}, "output_limit_exceeded"),
    ({"answer_http": 500}, "failed"),
])
def test_unsuccessful_answers_remain_in_attempts(monkeypatch, tokenizer, contracts, settings, status):
    case, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_019", "rag", keys=(DOC,), **settings)
    assert not case["graph_completed"]
    assert case["actual"]["answer"]["status"] == status
    assert case["actual"]["calls"]["answer_generation"] == 1
    assert case["semantic_evaluation"]["include_in_overall_attempts"]
    assert case["automatic"]["provenance"]["status"] == "not_measured"


def test_summary_separates_expected_and_actual_stage_denominators(monkeypatch, tokenizer, contracts):
    sql_route, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_009", "rag", keys=(DOC,))
    rag_route, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_012", "sql")
    both, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_028", "both", sql=None, keys=(DOC,))
    summary = summarize([sql_route, rag_route, both], [contracts[0][key] for key in ("E2E1_009", "E2E1_012", "E2E1_028")],
                        mode="controlled", status="completed")
    assert summary["route"]["accuracy"] == {"numerator": 1, "denominator": 3, "value": 1 / 3}
    assert summary["route"]["confusion_matrix"]["sql"]["rag"] == 1
    assert summary["sql"]["by_actual_stage_attempt"]["sql_execution_success"]["numerator"] == 1
    assert summary["sql"]["by_expected_stage_among_attempted_questions"]["sql_execution_success"]["numerator"] == 0
    assert summary["sql"]["by_expected_stage_among_attempted_questions"]["sql_execution_success"]["denominator"] == 2
    assert summary["rag"]["by_expected_stage_among_attempted_questions"]["search_completed"]["numerator"] == 1
    assert summary["rag"]["by_actual_stage_attempt"]["search_completed"]["numerator"] == 2
    assert summary["semantic_denominator"] == 3


def test_input_hashes_fail_closed(tmp_path, monkeypatch):
    changed = tmp_path / "changed.json"
    changed.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(env, "DATASET", changed)
    with pytest.raises(env.IntegrityError, match="SHA-256 mismatch"):
        env.load_contracts()


def snapshot_fixture(manifest):
    source = manifest["source"]
    data = manifest["data_validation"]
    identities = {"role": source["owner_role"], "database": source["database"],
                  "version": source["server_version"], "system_identifier": source["system_identifier"],
                  "timezone": "Asia/Seoul", "read_only": "on"}
    sections = {key: dict(data[key]) for key in ("tables", "views", "sequences")}
    return {**identities, **sections, "inventory": {"r": sorted(data["tables"]), "v": sorted(data["views"]),
                                                    "S": sorted(data["sequences"])}}


@pytest.mark.parametrize("key", ["identity", "tables", "views", "sequences", "inventory"])
def test_snapshot_mismatch_blocks(contracts, monkeypatch, key):
    manifest = contracts[2]
    snapshot = snapshot_fixture(manifest)
    monkeypatch.setattr(env, "_read_snapshot", lambda _: (snapshot, "test"))
    assert env.verify_snapshot(manifest)["snapshot_id"] == env.SNAPSHOT_ID
    if key == "identity":
        snapshot["system_identifier"] = "altered"
    elif key == "inventory":
        snapshot[key]["v"].append("ops.extra_view")
    else:
        snapshot[key].clear()
    with pytest.raises(env.IntegrityError, match="mismatch"):
        env.verify_snapshot(manifest)


def indexed_documents():
    values = docs([f"key-{i}" for i in range(6)])
    zone = timezone(timedelta(hours=9))
    for document in values:
        document.created_at = document.created_at.astimezone(zone)
    expected = []
    for document in values:
        metadata = {**document.metadata, "document_id": document.source_id, "source_key": document.source_key,
                    "title": document.title, "created_at": document.created_at.isoformat()}
        expected.append({**metadata, "content_sha256": env.digest(document.content),
                         "metadata_sha256": env.digest(json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")))})
    return values, {"rag": {"documents": expected}}


def test_corpus_and_index_guard():
    values, manifest = indexed_documents()
    service = service_for(values)
    service.document_vectors = np.eye(6, 1024, dtype="float32")
    baseline = env.verify_index(service, manifest)
    service.document_vectors[[0, 1]] = service.document_vectors[[1, 0]]
    with pytest.raises(env.IntegrityError, match="index changed"):
        env.verify_index(service, manifest, baseline)
    values[0].content = "different"
    with pytest.raises(env.IntegrityError, match="corpus mismatch"):
        env.verify_index(service, manifest)


def test_offline_default_never_contacts_db_or_http(tmp_path, monkeypatch, tokenizer):
    monkeypatch.setattr(runner, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(env.context_budget, "load_answer_tokenizer", lambda: tokenizer)
    unexpected = Mock(side_effect=AssertionError("offline used the environment"))
    monkeypatch.setattr(env, "verify_snapshot", unexpected)
    monkeypatch.setattr(env, "build_rag_index", unexpected)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected)
    assert runner.run_benchmark(runner.parse_args([])) == 0
    unexpected.assert_not_called()
    output, = tmp_path.iterdir()
    preflight = json.loads((output / "preflight.json").read_text())
    assert preflight["generation_requests"] == 0 and not preflight["generation_permitted"]
    assert preflight["checks"]["snapshot"]["status"] == preflight["checks"]["runtime"]["status"] == "not_checked"
    assert preflight["warnings"][0] == {"question_id": "E2E1_001", "field": "required_facts",
                                       "dataset_count": 4, "validation_summary_count": 3,
                                       "grading_contract": "dataset_body"}
    assert preflight["warnings"][1]["validator"] == "allowed"
    assert (output / "results.jsonl").read_text() == ""
    assert json.loads((output / "results.json").read_text()) == []


@pytest.mark.parametrize("stop", ["continue", "integrity", "interrupt"])
def test_partial_live_with_controlled_transport_keeps_log_on_failure(tmp_path, monkeypatch, tokenizer, stop):
    monkeypatch.setattr(runner, "OUTPUT_ROOT", tmp_path)
    selected = ["E2E1_019", "E2E1_020"]
    graph_responses = completion_inputs("rag", None, answer_content="") + completion_inputs("rag", None)
    check = Mock(return_value={"status": "pass"})
    if stop == "integrity":
        check.side_effect = env.IntegrityError("snapshot changed")
    elif stop == "interrupt":
        check.side_effect = KeyboardInterrupt
    monkeypatch.setattr(runner, "ObservedTransport", lambda trace, **_: responses(trace, graph_responses))
    monkeypatch.setattr(runner, "_verify_integrity", check)

    def controlled_environment(mode, report, run, stack, manifest, trace):
        engine = create_engine("sqlite://")
        stack.callback(engine.dispose)
        native = stack.enter_context(httpx.Client(base_url="http://controlled", transport=responses(trace, graph_responses)))
        return {"sql": engine, "rag": engine, "service": service_for(docs([DOC])),
                "index": {}, "native": native, "tokenizer": tokenizer, "base": "http://controlled/v1"}, STATES

    monkeypatch.setattr(runner, "_prepare_environment", controlled_environment)
    return_code = runner.run_benchmark(runner.parse_args(
        ["--live", "--question-id", selected[0], "--question-id", selected[1]]))
    output, = tmp_path.iterdir()
    rows = [json.loads(line) for line in (output / "results.jsonl").read_text().splitlines()]
    assert rows == json.loads((output / "results.json").read_text())
    assert rows[0]["actual"]["answer"]["status"] == "failed"
    summary = json.loads((output / "summary.json").read_text())
    assert summary["scope"] == "partial_selection" and summary["targeted_question_count"] == 2
    assert summary["semantic_denominator"] == summary["attempted"] == (2 if stop == "continue" else 1)
    assert return_code == {"continue": 0, "integrity": 1, "interrupt": 130}[stop]


@pytest.mark.parametrize("fails_at", ["snapshot", "rag_corpus", "rag_index", "runtime"])
def test_live_preflight_failure_blocks_graph_and_completions(tmp_path, monkeypatch, tokenizer, fails_at):
    monkeypatch.setattr(runner, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(env.context_budget, "load_answer_tokenizer", lambda: tokenizer)
    monkeypatch.setattr(env, "verify_snapshot", lambda manifest: {"snapshot_id": env.SNAPSHOT_ID})
    monkeypatch.setattr(env, "verify_reader", lambda *args: {"reader": True})
    monkeypatch.setattr(env, "verify_corpus", lambda *args: [{"source_key": DOC}])
    monkeypatch.setattr(env, "build_rag_index", lambda *args: (
        object(), {"vectors_sha256": "fake", "initialization_seconds": 0.001, "document_embedding_calls": 1}
    ))
    monkeypatch.setattr(env, "read_runtime", lambda *_: dict(STATES))
    check = {
        "snapshot": "verify_snapshot", "rag_corpus": "verify_corpus",
        "rag_index": "build_rag_index", "runtime": "read_runtime",
    }[fails_at]
    monkeypatch.setattr(env, check, Mock(side_effect=env.IntegrityError("controlled mismatch")))
    live = Mock(side_effect=AssertionError("live Graph created after a blocked preflight"))
    network = Mock(side_effect=AssertionError("uncontrolled HTTP request"))
    monkeypatch.setattr(runner, "observe_graph", live)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", network)
    assert runner.run_benchmark(runner.parse_args(["--live", "--question-id", "E2E1_001"])) == 1
    live.assert_not_called()
    network.assert_not_called()
    output, = tmp_path.iterdir()
    preflight = json.loads((output / "preflight.json").read_text())
    assert preflight["status"] == "blocked" and not preflight["generation_permitted"]
    assert preflight["blocking_reasons"] == [fails_at]
    assert json.loads((output / "results.json").read_text()) == []


def test_http_transport_rejects_completion_outside_live():
    fake_http = Mock(side_effect=AssertionError("the blocked request reached the transport"))
    with httpx.Client(transport=ObservedTransport(GraphTrace(), httpx.MockTransport(fake_http))) as client:
        with pytest.raises(env.IntegrityError, match="outside authorized live"):
            client.post("http://controlled/v1/chat/completions", json={"messages": []})
    fake_http.assert_not_called()


def test_exists_support_is_traced_independently_of_prompt(monkeypatch, tokenizer, contracts):
    gold = contracts[0]["E2E1_029"]
    case, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_029", "both", sql=gold["gold_sql"],
                     columns=gold["expected_sql_result"]["columns"], rows=gold["expected_sql_result"]["rows"])
    assert case["actual"]["sql"]["validator_status"] == "success"
    assert case["automatic"]["special"]["correlated_exists"] == {
        "gold": "allowed_by_validator_outside_text_to_sql_v2_prompt", "actual_generated_exists": True,
        "actual_executed_exists": True, "actual_correlation_review": "pending",
    }


def test_context_recall_excludes_evidence_never_sent_to_answer(monkeypatch, tokenizer, contracts):
    from src.agent import answer_node
    from src.agent.evidence_validator import EvidenceValidationResult

    monkeypatch.setattr(answer_node, "validate_answer_evidence", lambda **_: EvidenceValidationResult(False, ["test failure"]))
    # No completion is available beyond Router. Any unexpected Answer request fails the test.
    monkeypatch.setattr(__import__(__name__), "completion_inputs",
                        lambda *_args, **_kwargs: [(json.dumps({"route": "rag", "sql_question": None,
                                                                 "rag_question": "실제 질문"}), "stop", 200)])
    case, _ = invoke(monkeypatch, tokenizer, contracts, "E2E1_012", "rag", keys=(DOC,))
    assert case["actual"]["evidence"]["processed"] is not None
    assert case["actual"]["evidence"]["answer_context"] is None
    assert case["automatic"]["rag"]["retrieval"]["recall"] == 1
    assert case["automatic"]["rag"]["context"]["recall"] == 0
    assert case["automatic"]["rag"]["retrieved_without_answer_request"] == [DOC]


@pytest.mark.parametrize("tampered", [False, True])
def test_index_links_actual_embedding_inputs_to_the_production_index(monkeypatch, tampered):
    from src.rag import service_factory

    documents, manifest = indexed_documents()
    model_config = SimpleNamespace(_name_or_path="test-model", _commit_hash="test-revision")
    embedding = Mock()
    embedding.__getitem__ = Mock(return_value=SimpleNamespace(auto_model=SimpleNamespace(config=model_config)))
    reranker = SimpleNamespace(model=SimpleNamespace(config=model_config))
    encode = Mock(return_value=np.eye(6, 1024, dtype="float32"))
    monkeypatch.setattr(service_factory, "embed_documents", encode)

    def factory(engine):
        vectors = service_factory.embed_documents(documents=documents, embedding_model=embedding, batch_size=2)
        return RAGSearchService(documents, vectors[::-1] if tampered else vectors, embedding, reranker)

    monkeypatch.setattr(service_factory, "create_rag_search_service", factory)
    if tampered:
        with pytest.raises(env.IntegrityError, match="embedding inputs"):
            env.build_rag_index(object(), manifest)
    else:
        _, result = env.build_rag_index(object(), manifest)
        assert result["document_embedding_calls"] == 1
        assert result["models"]["reranker"]["resolved_revision"] == "test-revision"
    encode.assert_called_once_with(documents, embedding, 2)


@pytest.mark.parametrize("version", ["0.40.19", "0.40.21", "0.40.20", "0.40.22"])
def test_preflight_checks_supported_ollama_versions_and_records_observed_version(tokenizer, version):
    calls = []

    def dispatch(request):
        calls.append(request.url.path)
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": version})
        assert request.url.path == "/api/ps"
        return httpx.Response(200, json={"models": [
            {"name": env.MODEL, "digest": env.MODEL_DIGEST, "runner": "mlx", "context_length": 8192},
        ]})

    observed = {}
    with httpx.Client(base_url="http://controlled", transport=httpx.MockTransport(dispatch)) as client:
        if version in ("0.40.19", "0.40.21"):
            assert env.read_runtime(client, tokenizer, observed) == observed
            assert observed["context_window"] == 8192
            assert calls == ["/api/version", "/api/version", "/api/ps"]
        else:
            with pytest.raises(env.IntegrityError, match="Expected Ollama"):
                env.read_runtime(client, tokenizer, observed)
            assert calls == ["/api/version"]
    assert observed["server_version"] == version
    assert observed["tokenizer"]["tokenizer_digest"] == tokenizer.tokenizer_digest


@pytest.mark.parametrize(
    ("loaded_change", "mismatched_version", "reason"),
    [
        ({"digest": "0" * 64}, False, "digest mismatch"),
        ({"runner": "llama.cpp"}, False, "runner mismatch"),
        ({"context_length": 4096}, False, "Expected 8192 runtime context"),
        ({}, True, "version changed during E2E preflight"),
    ],
)
def test_preflight_rejects_a_changed_runtime_on_ollama_04021(tokenizer, loaded_change, mismatched_version, reason):
    versions = iter(["0.40.21", "0.40.19" if mismatched_version else "0.40.21"])
    loaded = {"name": env.MODEL, "digest": env.MODEL_DIGEST, "runner": "mlx", "context_length": 8192}
    loaded.update(loaded_change)

    def dispatch(request):
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": next(versions)})
        assert request.url.path == "/api/ps"
        return httpx.Response(200, json={"models": [loaded]})

    with httpx.Client(base_url="http://controlled", transport=httpx.MockTransport(dispatch)) as client:
        with pytest.raises((RuntimeError, env.IntegrityError), match=reason):
            env.read_runtime(client, tokenizer, {})
