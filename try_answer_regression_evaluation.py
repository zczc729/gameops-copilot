"""Replay fixed Answer inputs through production generation. Offline by default."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
from uuid import uuid4

import httpx
from openai import APIError, OpenAI

from scripts.end_to_end_trace import GraphTrace, ObservedTransport
from scripts.evidence_processing_sources import legacy_evidence, sha, sql_fingerprint
from src.agent.answer import AnswerResponseError, build_answer_messages, generate_answer
from src.agent.answer_context import (
    PreparedAnswerContext, PreparedRAGEvidence, PreparedSQLEvidence,
    format_selected_rag_evidence, prepare_answer_context,
)
from src.agent.answer_provenance import render_answer_with_provenance
from src.agent.context_budget import (
    calculate_input_token_budget, count_answer_input_tokens, fit_answer_evidence_budget,
    load_answer_tokenizer, verify_answer_runtime,
)
from src.agent.evidence_processor import process_answer_evidence
from src.agent.evidence_validator import validate_answer_evidence
from src.agent.prompts.answer import get_answer_prompt
from src.rag.document import RAGDocument
from src.sql_tool.sql_executor import SQLExecutionResult
from try_end_to_end_benchmark import _json, now, write_json
from try_evidence_processing_ablation import restore_cell
from try_router_regression_benchmark import append_attempt
from try_router_response_format_poc import (
    CONTEXT_WINDOW, DATA, MODEL, MODEL_DIGEST, OLLAMA_VERSION, error_record, measurement,
)

OUTPUT = DATA / "answer_regression_evaluation"
A_DATA = DATA / "answer_generation_questions_v1.json"
A_BASE = DATA / "answer_evaluation/20261127_134722_218656/gemma4_e4b_v2.json"
A_EVIDENCE = DATA / "evidence_processing_evaluation/20261202_161650_259689/preflight.json"
B_DATA = DATA / "end_to_end_questions_v1.json"
B_SOURCE = DATA / "end_to_end_evaluation/20261207_102031_898a6dc4e3f8"
BASE_URL = "http://127.0.0.1:11435/v1"
PROMPTS = ("v2", "v5")
SETTINGS = {"model": MODEL, "temperature": 0, "reasoning_effort": "none", "max_tokens": 2048}
INPUT_BUDGET = 6080

# Four cases per existing category. Fixed before any V5 generation.
A_SELECTION = {
    "001": "단일 SQL 집계 및 기준선 정상 동작",
    "006": "NULL과 연결 환불 부재의 구분, 과거 V2 근거 오류",
    "007": "복수 지표, 초 단위, 소수 정밀도",
    "010": "자정 통과, KST 날짜, 지속 시간",
    "011": "정책 적용과 누적 환불 계산",
    "015": "환불 사유 코드·조건, 문서 인용",
    "018": "적용일·적용 시각·게시 시각 구분",
    "019": "수정판 배포와 게시 시각, 과거 V2 시간 오류 및 full 라벨 보정",
    "021": "SQL 건수와 RAG 정책 결합",
    "024": "전후 복수 지표, 과거 V2 누락",
    "026": "수치·분모·운영 문서와 인과 제한",
    "029": "문서가 다룬 장애 범위와 잔존 SQL 기록 구분",
    "032": "SQL 검증 실패와 RAG 성공, 과거 V2 통과",
    "034": "SQL 성공과 RAG 근거 없음",
    "038": "한 날만 제공된 동일 출처 복수 요구, 과거 V2 통과",
    "040": "동일 SQL 출처 복수 지표 중 일부 확인 불가",
    "041": "SQL 생성 거부",
    "044": "SQL 검증 실패와 근거 없는 집계 방지",
    "048": "관련 없는 문서의 검색 성공",
    "050": "SQL 실패와 관련 없는 성공 검색",
    "051": "Executor 잘림, 확인 가능한 첫 세 행과 전체 평균 유보",
    "053": "Context 잘림, 과거 V2 출력 한도 실패",
    "055": "RAG 잘림, 포함 문서와 제외 문서의 배포 시각 구분",
    "059": "SQL·RAG 동시 잘림, 전체 비율과 전투 조정·후속 공지의 부분 답변",
}
CELL_TYPES = {"date": date.fromisoformat, "datetime": datetime.fromisoformat,
              "decimal": Decimal}


def read(path):
    return json.loads(path.read_bytes())


def index(rows):
    return {row["question_id"]: row for row in rows}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def restore_typed(value):
    """Decode the existing E2E JSON serializer's date and decimal tags."""
    if isinstance(value, list):
        return [restore_typed(item) for item in value]
    if isinstance(value, dict):
        if value.keys() == {"type", "value"} and value["type"] in CELL_TYPES:
            return CELL_TYPES[value["type"]](value["value"])
        return {key: restore_typed(item) for key, item in value.items()}
    return value


def state_for(item, route, generation, execution, result, documents):
    return {
        "question": item["question"], "route": route, "sql_generation_status": generation,
        "sql_execution_status": execution, "sql_result": result, "rag_documents": documents,
    }


def archived_a_document(row):
    content = row["content"]
    require(sha(content) == row["content_sha256"], f"RAG content differs for {row['source_key']}")
    metadata = row["metadata"].copy()
    if row["python_metadata_types"].get("effective_at") == "datetime":
        metadata["effective_at"] = datetime.fromisoformat(metadata["effective_at"])
    return RAGDocument(row["source_type"], row["source_id"], row["title"], content,
                       datetime.fromisoformat(row["created_at"]), metadata, row["source_key"])


def recover_a(item, audit, baseline):
    qid, context = item["question_id"], item["context"]
    require(all(baseline[key] == value for key, value in item.items())
            and sha(context) == audit["legacy_context_sha256"], f"{qid} archive differs")
    sql_text, payload, rag_text = legacy_evidence(item)
    sql_meta, rag_meta = item["metadata"]["sql"], item["metadata"]["rag"]
    docs = {row["source_id"]: archived_a_document(row) for row in audit["rag"]["documents"]
            if row["verified"]}
    included = [docs[row["source_id"]] for row in rag_meta["documents"] if row["included"]]
    if included:
        require(format_selected_rag_evidence(included, rag_meta["retrieved_count"]) == rag_text,
                f"{qid} archived RAG rendering differs")
    result = None
    typed_payload = payload
    if payload is not None:
        sql = audit["sql"]
        require(sql["verified"] and sql["executed_sql"] == sql_meta["validated_query"],
                f"{qid} archived SQL not verified")
        types = sql["python_cell_types"]
        rows = [{column: restore_cell(value, types[column]) for column, value in row.items()}
                for row in sql["rows"]]
        result = SQLExecutionResult(sql["columns"], rows, sql["executor_truncated"], sql["executed_sql"])
        require(sql_fingerprint(result) == sql_meta["result_sha256"], f"{qid} archived SQL fingerprint differs")
        typed_payload = {**payload, "rows": rows[:payload["included_row_count"]]}
    visible = prepare_from_archive(
        context, sql_text, sql_meta["context_status"], typed_payload,
        result.executed_sql if result else None, rag_text, rag_meta["context_status"],
        included, rag_meta["retrieved_count"],
    )
    state = None
    if audit["source_verified"]:
        state = state_for(item, item["route"], sql_meta["generation_status"],
                          sql_meta["execution_status"], result, list(docs.values()))
        restored = prepare_answer_context(
            state, included_row_count=len(typed_payload["rows"]) if typed_payload else 0,
            included_document_count=len(included),
        )
        require(restored == visible, f"{qid} archived A evidence differs from state rendering")
    return state, process_answer_evidence(visible), {
        "mode": "frozen_dataset_context", "historical_context_match": True,
        "state_issues": audit["source_errors"], "source_scope": item["metadata"],
        "historical_answer": baseline["generated_answer"], "historical_error": baseline["error"],
    }


def prepare_from_archive(context, sql_text, sql_status, payload, query,
                         rag_text, rag_status, documents, retrieved_count):
    return PreparedAnswerContext(
        PreparedSQLEvidence(sql_status or "not_requested", query, payload, sql_text),
        PreparedRAGEvidence(rag_status or "not_requested", documents, retrieved_count, rag_text),
        context,
    )


def recover_b(item, historical):
    actual = historical["actual"]
    answer, sql, rag, saved = (actual[key] for key in ("answer", "sql", "rag", "evidence"))
    context = saved["answer_context"]
    require(item["question"] == historical["question"]
            and answer["request"] == {**SETTINGS, "messages": build_answer_messages(item["question"], context, "v2")},
            f"{item['question_id']} historical request mismatch")
    result = SQLExecutionResult(**restore_typed(sql["result"])) if sql["result"] is not None else None
    if result is not None:
        require(sql["dispatched_sql"] == result.executed_sql, "Historical executed SQL differs")
    state = state_for(item, actual["router"]["route"], sql["generation_status"], sql["execution_status"],
                      result, [RAGDocument(**restore_typed(doc)) for doc in (rag["documents"] or [])])
    scope = saved["scope"]
    evidence = process_answer_evidence(prepare_answer_context(
        state, included_row_count=scope["included_rows"],
        included_document_count=scope["included_documents"],
    ))
    require(context == evidence.prepared.context
            and json.loads(_json(evidence)) == saved["processed"], f"{item['question_id']} historical evidence mismatch")
    return state, evidence, {
        "mode": "historical_request_message", "historical_context_match": True,
        "historical_processed_evidence_match": True, "historical_request": answer["request"],
        "sql_generation_status": sql["generation_status"], "sql_execution_status": sql["execution_status"],
        "historical_sql": sql["dispatched_sql"], "historical_scope": scope,
        "historical_model_message": answer["model_message_content"],
        "historical_raw_answer": answer["raw_answer"], "historical_final_answer": answer["final_answer"],
    }


def load_cases():
    a, b = read(A_DATA), index(read(B_DATA))
    archive = read(A_BASE)
    require(len(a) == 60 and len(b) == 30 and archive["dataset_sha256"] == sha(A_DATA.read_bytes())
            and archive["prompt_sha256"] == sha(get_answer_prompt("v2")), "Dataset or baseline mismatch")
    by_id, audits = index(archive["results"]), index(read(A_EVIDENCE)["questions"])
    cases = [("A", item, *recover_a(item, audits[item["question_id"]], by_id[item["question_id"]]))
             for item in a if item["question_id"].removeprefix("AG1_") in A_SELECTION]
    old_run = read(B_SOURCE / "run.json")
    old_preflight = read(B_SOURCE / "preflight.json")
    old_summary = read(B_SOURCE / "summary.json")
    old_semantic_summary = read(B_SOURCE / "semantic_summary.json")
    history = read(B_SOURCE / "results.json")
    review = read(B_SOURCE / "scored_results.json")
    require(len(history) == len(b) == len(review["questions"])
            and review["run_id"] == old_run["run_id"] == B_SOURCE.name
            and old_run["status"] == "completed"
            and old_preflight["generation_permitted"]
            and old_summary["attempted"] == len(history) and old_summary["answer_succeeded"] == 28
            and old_semantic_summary["run_id"] == old_run["run_id"],
            "Historical E2E artifacts mismatch")
    journal = [json.loads(line) for line in (B_SOURCE / "results.jsonl").read_text().splitlines()]
    require(journal == history, "Historical E2E JSON and JSONL disagree")
    cases.extend(("B", b[old["question_id"]], *recover_b(b[old["question_id"]], old))
                 for old in history if old["actual"]["answer"]["request"] is not None)
    require(len(cases) == 52 and Counter(item["category"] for ds, item, *_ in cases if ds == "A")
            == {name: 4 for name in ("sql", "rag", "both", "partial", "unanswerable", "truncated")},
            "Expected 24 selected A and 28 observed B inputs")
    excluded = {row["question_id"]: row["error"] for row in history if not row["actual"]["answer"]["request"]}
    return cases, excluded


def count(tokenizer, item, context, version):
    return count_answer_input_tokens(tokenizer, build_answer_messages(item["question"], context, version))


def scope(evidence):
    sql, rag = evidence.prepared.sql_evidence, evidence.prepared.rag_evidence
    return {
        "context_sha256": sha(evidence.prepared.context),
        "sql_status": sql.status, "sql_query": sql.query, "sql_payload": sql.payload,
        "sql_rows": len(sql.payload["rows"]) if sql.payload else 0,
        "executor_truncated": sql.payload["truncated"] if sql.payload else None,
        "sql_context_truncated": sql.payload["context_truncated"] if sql.payload else None,
        "rag_status": rag.status, "rag_documents": [asdict(doc) for doc in rag.documents],
        "rag_count": len(rag.documents), "retrieved_count": rag.retrieved_document_count,
        "rag_context_truncated": len(rag.documents) < rag.retrieved_document_count
        if rag.retrieved_document_count is not None else None,
    }


def validate(state, evidence, tokenizer, version):
    result = validate_answer_evidence(state, evidence, evidence.prepared.context, tokenizer,
                                      INPUT_BUDGET, prompt_version=version, legacy_context=True)
    require(result.valid, f"Evidence validation failed: {result.errors}")
    return asdict(result)


def prepare_case(tokenizer, item, state, original, history):
    original_context = original.prepared.context
    original_counts = {ver: count(tokenizer, item, original_context, ver) for ver in PROMPTS}
    operational, candidates = {}, {}
    if state is not None:
        for ver in PROMPTS:
            evidence = fit_answer_evidence_budget(state, tokenizer, INPUT_BUDGET,
                                                  prompt_version=ver, legacy_context=True)
            if evidence is not None:
                validate(state, evidence, tokenizer, ver)
                operational[ver] = {
                    **scope(evidence), "status": "fit",
                    "input_tokens": count(tokenizer, item, evidence.prepared.context, ver),
                }
            else:
                operational[ver] = {"status": "minimum_evidence_exceeds_budget"}
            candidates[ver] = evidence
    else:
        operational = {ver: {"status": "original_state_unavailable"} for ver in PROMPTS}

    common = original
    if max(original_counts.values()) > INPUT_BUDGET:
        # Fit only the stricter arm, using solely the archived delivered prefixes.
        # Do not admit an originally omitted row or document into the isolated replay.
        stricter = max(original_counts, key=original_counts.get)
        maximum = candidates.get(stricter)
        common = None
        if maximum is not None:
            fitted_scope, original_scope = scope(maximum), scope(original)
            common = process_answer_evidence(prepare_answer_context(
                state, included_row_count=min(fitted_scope["sql_rows"], original_scope["sql_rows"]),
                included_document_count=min(fitted_scope["rag_count"], original_scope["rag_count"]),
            ))
    audit = {
        **history, "original_context": original_context, "original": scope(original),
        "original_input_tokens": original_counts, "operational_budget": operational,
        "original_processed_evidence": original, "common": None, "common_input_tokens": {},
    }
    if common is None:
        return None, {**audit, "status": "unavailable", "reason": "common_context_cannot_be_verified"}
    context = common.prepared.context
    tokens = {ver: count(tokenizer, item, context, ver) for ver in PROMPTS}
    if max(tokens.values()) > INPUT_BUDGET:
        return None, {**audit, "status": "unavailable", "reason": "common_prefix_exceeds_budget"}
    validations = {ver: validate(state, common, tokenizer, ver) for ver in PROMPTS} if state is not None else {}
    return common, {**audit, "status": "ready", "common": scope(common),
                    "common_context": context, "common_input_tokens": tokens,
                    "additional_truncation": context != original_context,
                    "validation": validations,
                    "validation_scope": "original_state" if state is not None else "archived_visible_prefix_and_token_count"}


class AnswerTransport(ObservedTransport):
    """Check the actual wire request before forwarding it to the server."""

    def handle_request(self, request):
        require(request.method == "POST" and str(request.url) == f"{BASE_URL}/chat/completions"
                and not self.trace.requests and json.loads(request.read()) == self.expected,
                "Unexpected Answer generation request")
        return super().handle_request(request)


def attempt(client, transport, trace, step, item, evidence, audit, runtime):
    trace.reset()
    version = step["prompt_version"]
    context = evidence.prepared.context
    transport.expected = {**SETTINGS, "messages": build_answer_messages(item["question"], context, version)}
    raw_answer = final_answer = generation_error = provenance_error = None
    try:
        raw_answer = generate_answer(client, item["question"], context, model=MODEL, prompt_version=version)
    except (APIError, AnswerResponseError) as exc:
        generation_error = error_record(exc)
    require(len(trace.requests) == 1, "Production generate_answer did not send one request")
    http = trace.requests[0]
    payload = http.get("response", {})
    choices = payload.get("choices") or []
    choice = choices[0] if choices else {}
    raw_content = (choice.get("message") or {}).get("content")
    usage = payload.get("usage") or {}
    if raw_answer is not None:
        try:
            final_answer = render_answer_with_provenance(raw_answer, evidence)
        except ValueError as exc:
            provenance_error = error_record(exc)
    return {
        **step, "question": item["question"], "context": context, "context_sha256": sha(context),
        "request": http["request"], "http_status": http.get("http_status"),
        "response": payload, "raw_model_response": raw_content,
        "finish_reason": choice.get("finish_reason"), "response_valid": raw_answer is not None,
        "generation_error": generation_error, "input_tokens": usage.get("prompt_tokens"),
        "local_input_tokens": audit["common_input_tokens"][version],
        "output_tokens": usage.get("completion_tokens"), "inference_seconds": http.get("seconds"),
        "raw_answer": raw_answer, "final_answer": final_answer, "provenance_error": provenance_error,
        "evidence_scope": audit["common"], "runtime": runtime, "physical_generation_requests": 1,
    }


def summarize(run, rows):
    def group_stats(group):
        numeric_fields = ("inference_seconds", "input_tokens", "output_tokens", "answer_chars")
        values = [{**row, "answer_chars": len(row["raw_answer"]) if row["raw_answer"] is not None else None}
                  for row in group]
        return {
            "logical_rows": len(group), "physical_calls": sum(row["physical_generation_requests"] for row in group),
            "normal_responses": sum(row["response_valid"] for row in group),
            "finish_reasons": dict(Counter(row["finish_reason"] or "missing" for row in group)),
            "local_server_input_matches": sum(row["input_tokens"] == row["local_input_tokens"] for row in group),
            **{key: {**measurement([row[key] for row in values]),
                     "total": sum(known) if (known := [row[key] for row in values if row[key] is not None])
                     else None}
               for key in numeric_fields},
        }
    return {
        "run_id": run["run_id"], "status": run["status"], "planned_logical_generation_rows": 104,
        "logical_rows": len(rows), "physical_generation_requests": sum(row["physical_generation_requests"] for row in rows),
        "by_prompt": {ver: group_stats([r for r in rows if r["prompt_version"] == ver]) for ver in PROMPTS},
        "by_dataset": {ds: {ver: group_stats([r for r in rows if r["prompt_version"] == ver and r["dataset"] == ds])
                            for ver in PROMPTS} for ds in ("A", "B")},
    }


def materialize(output, run):
    rows = [json.loads(line) for line in (output / "results.jsonl").read_text().splitlines()]
    keys = [(row["dataset"], row["question_id"], row["prompt_version"]) for row in rows]
    require(len(set(keys)) == len(keys), "Duplicate journal rows")
    require(all(all(row[k] == v for k, v in step.items()) for row, step in zip(rows, run["schedule"]))
            and len(rows) <= len(run["schedule"]), "Journal order differs from the frozen schedule")
    write_json(output / "results.json", rows)
    write_json(output / "summary.json", summarize(run, rows))


def observe_runtime(native, installed):
    runtime = asdict(verify_answer_runtime(native, installed))
    require(runtime == {"model": MODEL, "model_digest": MODEL_DIGEST, "server_version": OLLAMA_VERSION,
                        "runner": "mlx", "context_window": CONTEXT_WINDOW}, f"Unexpected runtime: {runtime}")
    return runtime


def run_live(output, preflight, prepared, schedule, installed):
    timeout = httpx.Timeout(300, connect=5)
    trace = GraphTrace()
    transport = AnswerTransport(trace, can_generate=True)
    with httpx.Client(base_url=BASE_URL.removesuffix("/v1"), timeout=timeout, trust_env=False) as native:
        initial = native.get("/api/ps")
        initial.raise_for_status()
        if not any(row["name"] == MODEL for row in initial.json()["models"]):
            load = native.post("/api/chat", json={"model": MODEL, "messages": [], "stream": False, "keep_alive": "30m"})
            load.raise_for_status()
            preflight["model_load"] = load.json()
            require(load.json().get("done_reason") == "load" and not load.json().get("eval_count"),
                    "Server did not confirm a model-only load")
        runtime = observe_runtime(native, installed)
        preflight.update(runtime=runtime, generation_permitted=True, runtime_checks=[])
        write_json(output / "preflight.json", preflight)
        reused = {}
        with OpenAI(base_url=BASE_URL, api_key="ollama", max_retries=0,
                    http_client=httpx.Client(transport=transport, timeout=timeout, trust_env=False)) as client:
            with (output / "results.jsonl").open("a", encoding="utf-8") as journal:
                for step in schedule:
                    item, evidence, audit = prepared[step["dataset"], step["question_id"]]
                    require(observe_runtime(native, installed) == runtime, "Runtime changed before generation")
                    key = (item["question"], evidence.prepared.context, step["prompt_version"])
                    cached = reused.get(key)
                    if cached is None:
                        row = attempt(client, transport, trace, step, item, evidence, audit, runtime)
                        reused[key] = row
                    else:
                        final = (render_answer_with_provenance(cached["raw_answer"], evidence)
                                 if cached["raw_answer"] is not None else None)
                        row = {**cached, **step, "reused_from_sequence": cached["sequence"],
                               "physical_generation_requests": 0, "inference_seconds": None,
                               "evidence_scope": audit["common"], "final_answer": final}
                    append_attempt(journal, json.loads(_json(row)))
                    preflight["runtime_checks"].append({"sequence": step["sequence"], "runtime": runtime})
                    print(step["sequence"], step["dataset"], step["question_id"], step["prompt_version"],
                          row["finish_reason"], flush=True)
                    require(row["input_tokens"] is None or row["input_tokens"] == row["local_input_tokens"],
                            "Ollama input usage differs from verified full messages")
        preflight["runtime_after"] = observe_runtime(native, installed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--live", action="store_true", help="Run the fixed A/B plan against local Ollama")
    options.add_argument("--analyze", type=Path, help="Rebuild JSON and summary from a saved JSONL journal")
    args = parser.parse_args()
    if args.analyze:
        materialize(args.analyze, read(args.analyze / "run.json"))
        return

    cases, excluded = load_cases()
    installed = load_answer_tokenizer()
    require(installed.model_digest == MODEL_DIGEST and installed.runner == "mlx", "Unexpected installed model")
    require(calculate_input_token_budget(CONTEXT_WINDOW) == INPUT_BUDGET, "Unexpected input budget")
    stamp = datetime.fromisoformat(now())
    run_id = f"{stamp:%Y%m%d_%H%M%S}_{uuid4().hex[:12]}"
    output = OUTPUT / run_id
    output.mkdir(parents=True)
    print(output, flush=True)
    sources = [A_DATA, A_BASE, A_EVIDENCE, B_DATA, *(B_SOURCE / name for name in
               ("preflight.json", "run.json", "results.jsonl", "results.json", "summary.json",
                "scored_results.json", "semantic_summary.json"))]
    run = {"run_id": run_id, "started_at": now(), "mode": "live" if args.live else "offline",
           "runner_sha256": sha(Path(__file__).read_bytes()),
           "base_url": BASE_URL, "status": "preparing",
           "source_sha256": {str(path.relative_to(DATA)): sha(path.read_bytes()) for path in sources},
           "settings": SETTINGS, "input_budget": INPUT_BUDGET, "context_window": CONTEXT_WINDOW,
           "headroom": 64, "sdk_max_retries": 0, "concurrency": 1, "context_format": "Legacy",
           "output_format": "free_text", "schedule": []}
    selection = {
        "method": "Six existing A categories, four each, normal baseline and known regressions; all observed B requests",
        "sample_is_statistical_holdout": False, "frozen_at": now(), "B_excluded": excluded,
        "selected": [{"dataset": ds, "question_id": item["question_id"], "category": item["category"],
                      "reason": (A_SELECTION[item["question_id"][-3:]] if ds == "A" else "Observed historical Answer request")}
                     for ds, item, *_ in cases],
    }
    tokenizer = installed.tokenizer
    preflight = {
        "local_tokenizer": {key: value for key, value in vars(installed).items() if key != "tokenizer"},
        "prompts": {ver: {"sha256": sha(get_answer_prompt(ver)), "system_tokens":
                         len(tokenizer.encode(get_answer_prompt(ver), add_special_tokens=False).ids)}
                    for ver in PROMPTS},
        "generation_permitted": False,
    }
    write_json(output / "selection.json", selection)
    write_json(output / "run.json", run)
    (output / "results.jsonl").touch()
    try:
        audit_rows, prepared, duplicate_inputs, seen = [], {}, [], {}
        for offset, (ds, item, state, original, history) in enumerate(cases):
            qid = item["question_id"]
            evidence, audit = prepare_case(tokenizer, item, state, original, history)
            audit_rows.append({"dataset": ds, "question_id": qid, "question": item["question"], **audit})
            if evidence is None:
                continue
            key = item["question"], evidence.prepared.context
            if key in seen:
                duplicate_inputs.append({"first": seen[key], "duplicate": [ds, qid]})
            else:
                seen[key] = [ds, qid]
            prepared[ds, qid] = item, evidence, audit
            for ver in (PROMPTS if offset % 2 == 0 else PROMPTS[::-1]):
                run["schedule"].append({"sequence": len(run["schedule"]) + 1, "dataset": ds,
                                        "question_id": qid, "prompt_version": ver})
        write_json(output / "context_audit.json", {"rows": audit_rows, "duplicate_inputs": duplicate_inputs})
        run["status"] = "prepared"
        write_json(output / "run.json", run)
        if args.live:
            run_live(output, preflight, prepared, run["schedule"], installed)
            run["status"] = "completed"
    except BaseException as exc:
        run.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed", error=error_record(exc))
        raise
    finally:
        run["ended_at"] = now()
        write_json(output / "preflight.json", preflight)
        write_json(output / "run.json", run)
        materialize(output, run)


if __name__ == "__main__":
    main()
