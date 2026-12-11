"""Compare SQL prompts on the nine recorded Phase 6-5 SQL inputs."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
from statistics import mean
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import event

from scripts import end_to_end_preflight as env
from scripts.end_to_end_metrics import compare_sql_result
from scripts.end_to_end_trace import GraphTrace, ObservedTransport, last
from src.agent.context_budget import count_answer_input_tokens, load_answer_tokenizer
from src.agent.llm_client import create_llm_client
from src.agent.prompts.text_to_sql import DEFAULT_PROMPT_VERSION, get_text_to_sql_prompt
from src.agent.schema_context import get_schema_context
from src.agent.text_to_sql import SQLGenerationRejectedError, generate_sql
from src.sql_tool import sql_executor
from src.sql_tool.evaluation_metrics import compare_query_results
from src.sql_tool.reader_engine import create_sql_reader_engine
from try_end_to_end_benchmark import _json, now, write_json
from try_router_regression_benchmark import prepare_runtime

SOURCE_ID = "20261207_102031_898a6dc4e3f8"
SOURCE = env.DATA / "end_to_end_evaluation" / SOURCE_ID
OUTPUT = env.DATA / "text_to_sql_regression_e2e"
IDS = tuple(f"E2E1_{i:03d}" for i in (1, 4, 7, 21, 25, 26, 27, 28, 30))
GROUPS = {"A": "v2", "B": "v3"}
BASE_URL = "http://127.0.0.1:11435/v1"
SETTINGS = {"model": env.MODEL, "temperature": 0, "reasoning_effort": "none",
            "max_tokens": 1024, "response_format": {"type": "json_object"}}
INPUT_NOTES = {
    "E2E1_001": "원본·Gold·실제 입력 동일. Android 1.1.0은 시작일의 설명이며 필터가 아니다.",
    "E2E1_004": "원본·Gold·실제 입력 동일. 복합 논리와 건수/동률 정렬을 모두 평가한다.",
    "E2E1_007": "원본·Gold·실제 입력 동일. 사용자당 1행인 결제 요약 뷰를 평가한다.",
    "E2E1_021": "실제 입력에서 초 단위가 빠졌다. Gold SQL의 초 단위는 유효한 기본 해석이다. "
                "정확히 변환하고 다른 단위를 명시한 SQL의 입력 충족과 Gold 초 단위 충족은 독립 판정한다.",
    "E2E1_025": "실제 입력은 문장만 바뀌었다. 공지와 인과 해석은 SQL 범위 밖이다.",
    "E2E1_026": "실제 입력은 승인 상태의 표기만 단순화했다. 수수료 정책은 SQL 범위 밖이다.",
    "E2E1_027": "실제 입력과 Gold SQL 하위 질문이 같다. 배포·공지 시각은 SQL 범위 밖이다.",
    "E2E1_028": "실제 입력은 연도를 생략했다. 첫 응답 시각이 없어 연도 해석과 관계없이 생성 거부가 옳다.",
    "E2E1_030": "실제 입력과 Gold SQL 하위 질문이 같다. 취소 정책은 SQL 범위 밖이다.",
}


def load_inputs(questions):
    source = json.loads((SOURCE / "results.json").read_bytes())
    saved = {row["question_id"]: row for row in source}
    env.require(len(saved) == len(source), "Duplicate question IDs in the source run.")
    inputs = {}
    for question in questions:
        question_id = question["question_id"]
        if question_id not in IDS:
            continue
        row = saved[question_id]
        actual = row["actual"]
        calls = [call for call in actual["requests"]
                 if call["stage"] == "sql_generation" and call["kind"] == "generation"]
        env.require(len(calls) == 1 and row["run_id"] == SOURCE_ID, f"{question_id}: source request mismatch.")
        messages = calls[0]["request"]["messages"]
        text = [message["content"] for message in messages if message["role"] == "user"]
        env.require(text == [actual["sql"]["question"]] and isinstance(text[0], str) and text[0].strip(),
                    f"{question_id}: SQL question differs from the recorded model request.")
        env.require(row["question"] == question["question"]
                    and all(row["expected"][key] == question[key] for key in
                            ("expected_sql_question", "gold_sql", "expected_sql_result", "expected_sql_contract")),
                    f"{question_id}: dataset differs from the source run.")
        inputs[question_id] = {
            "question_id": question_id, "actual_input": text[0], "source_user_question": question["question"],
            "gold_sql_question": question["expected_sql_question"], "gold_sql": question["gold_sql"],
            "reference_sql": question["gold_sql"], "expected_result": question["expected_sql_result"],
            "contract": question["expected_sql_contract"], "answerability": question["answerability"],
            "expected_rejection": question["expected_sql_contract"]["expected_generation_status"] == "rejected",
            "previous_generated_sql": actual["sql"]["generated_sql"],
            "previous_generation_status": actual["sql"]["generation_status"],
            "input_scope_note": INPUT_NOTES[question_id],
        }
    env.require(tuple(inputs) == IDS, "Missing or misordered focused questions.")
    return inputs


def expected_request(item, prompt):
    return {**SETTINGS, "messages": [{"role": "system", "content": prompt},
                                    {"role": "user", "content": item["actual_input"]}]}


class SQLTransport(ObservedTransport):
    expected = None

    def handle_request(self, request):
        env.require(request.method == "POST" and str(request.url) == f"{BASE_URL}/chat/completions"
                    and self.expected is not None and not self.trace.requests
                    and json.loads(request.read()) == self.expected,
                    "Unexpected SQL completion request or repeated send.")
        return super().handle_request(request)


def run_attempt(engine, client, transport, step, item, schema, prompt, input_tokens, reference):
    trace = transport.trace
    trace.reset()
    transport.expected = expected_request(item, prompt)
    row = {**step, "actual_input": item["actual_input"], "reference_sql": item["reference_sql"],
           "request": None, "raw_response": None, "raw_content": None, "finish_reason": None,
           "input_tokens": None, "output_tokens": None, "local_input_tokens": input_tokens,
           "generated_sql": None, "explicit_rejection": None, "generation_error": None,
           "validator": None, "executor": None, "actual_executed_sql": None,
           "execution_result": None, "truncated": None, "reference_comparison": None,
           "semantic_evaluation": {"status": "pending_independent_review"}}
    started = perf_counter()
    try:
        row["generated_sql"] = generate_sql(client, item["actual_input"], schema, prompt_version=step["prompt_version"])
        row.update(generation_status="success", explicit_rejection=False)
    except SQLGenerationRejectedError as error:
        row.update(generation_status="rejected", explicit_rejection=True, generation_error=env.error_record(error))
    except Exception as error:
        row.update(generation_status="failed", generation_error=env.error_record(error))
    finally:
        row["generation_seconds"] = perf_counter() - started
        transport.expected = None
    if trace.requests:
        observed = trace.requests[0]
        response = observed.get("response") or {}
        choices = response.get("choices") or []
        choice = choices[0] if isinstance(choices, list) and isinstance(choices[0] if choices else None, dict) else {}
        usage = response.get("usage") or {}
        usage = usage if isinstance(usage, dict) else {}
        message = choice.get("message") or {}
        row.update(http=observed, request=observed["request"], raw_response=observed.get("response"),
                   raw_content=message.get("content") if isinstance(message, dict) else None,
                   finish_reason=choice.get("finish_reason"),
                   input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"))
    if row["generated_sql"] is not None:
        execute_generated(engine, trace, row, item, reference)
    if item["expected_rejection"]:
        row["rejection_correct"] = row["generation_status"] == "rejected"
    return row


def execute_generated(engine, trace, row, item, reference):
    def record_select(conn, cursor, statement, parameters, context, executemany):
        if statement == last(trace, "validator").get("normalized_sql"):
            row["actual_executed_sql"] = statement

    validate = trace.observe("validator", sql_executor.validate_sql,
                             after=lambda value: {"normalized_sql": value})
    execute = trace.observe("executor", sql_executor.execute_read_query)
    with ExitStack() as stack:
        stack.enter_context(patch.object(sql_executor, "validate_sql", validate))
        event.listen(engine, "before_cursor_execute", record_select)
        stack.callback(event.remove, engine, "before_cursor_execute", record_select)
        try:
            actual = execute(engine, row["generated_sql"])
        except (ValueError, sql_executor.SQLExecutionError):
            actual = None
    row["validator"] = last(trace, "validator")
    if row["validator"]["status"] == "success":
        row["executor"] = last(trace, "executor")
        row["executor"]["seconds_excluding_validator"] = row["executor"]["seconds"] - row["validator"]["seconds"]
    if actual is None:
        return
    env.require(row["actual_executed_sql"] == actual.executed_sql, "Dispatched SQL differs from the Executor record.")
    row.update(execution_result=actual, truncated=actual.truncated)
    if reference is not None:
        comparison = compare_sql_result(item["expected_result"], actual, item["contract"], item["reference_sql"])
        comparison["positional_match"] = not actual.truncated and compare_query_results(
            reference.rows, reference.columns, actual.rows, actual.columns,
            order_sensitive=item["contract"]["order_sensitive_result"],
        )
        row["reference_comparison"] = comparison


def verify_references(engine, inputs, report):
    references = {}
    for question_id, item in inputs.items():
        if item["expected_rejection"]:
            env.require(item["reference_sql"] is None and item["expected_result"] is None,
                        f"{question_id}: rejection item unexpectedly has a reference result.")
            continue
        try:
            result = sql_executor.execute_read_query(engine, item["reference_sql"])
            comparison = compare_sql_result(item["expected_result"], result, item["contract"], item["gold_sql"])
            report[question_id] = {"result": result, "comparison": comparison}
            env.require(not result.truncated and result.columns == item["expected_result"]["columns"]
                        and comparison["status"] == "match", f"{question_id}: archived Gold result differs.")
        except Exception as error:
            report.setdefault(question_id, {})["error"] = env.error_record(error)
            raise
        references[question_id] = result
    return references


def run_live(run, preflight, inputs, manifest, schema, prompts, persist, rows, journal):
    trace = GraphTrace()
    with ExitStack() as stack:
        engine = create_sql_reader_engine()
        stack.callback(engine.dispose)
        snapshot = env.verify_snapshot(manifest)
        preflight["db_before"] = snapshot
        preflight["reader_before"] = env.verify_reader(engine, "sql", snapshot, manifest)
        references = verify_references(engine, inputs, preflight.setdefault("reference_checks", {}))
        tokenizer = load_answer_tokenizer()
        native_trace = GraphTrace()
        preflight["native_requests"] = native_trace.requests
        native = stack.enter_context(httpx.Client(base_url=BASE_URL.removesuffix("/v1"), timeout=120,
                                                   trust_env=False, transport=ObservedTransport(native_trace)))
        runtime = prepare_runtime(native, tokenizer, preflight)
        preflight["runtime_before"] = runtime
        preflight["runtime_checkpoints"] = []
        budget = env.CONTEXT_WINDOW - SETTINGS["max_tokens"] - 64
        token_counts = {key: count_answer_input_tokens(tokenizer.tokenizer, expected_request(item, prompts[group])["messages"])
                        for item in inputs.values() for group in GROUPS
                        for key in [(item["question_id"], group)]}
        env.require(max(token_counts.values()) <= budget, "SQL messages exceed the preflight input budget.")
        preflight["input_budget"] = budget
        preflight["status"] = "pass"
        persist()

        transport = SQLTransport(trace, can_generate=True)
        http = stack.enter_context(httpx.Client(transport=transport, timeout=120, trust_env=False))
        base_client = stack.enter_context(create_llm_client(base_url=BASE_URL))
        client = base_client.with_options(max_retries=0, http_client=http)
        for step in run["plan"]:
            question_id, group = step["question_id"], step["group"]
            row = run_attempt(engine, client, transport, step, inputs[question_id], schema, prompts[group],
                              token_counts[question_id, group], references.get(question_id))
            journal.write(_json(row) + "\n")
            journal.flush()
            rows.append(row)
            print(f"{step['sequence']}/18 {question_id} {group} {row['generation_status']}", flush=True)
            env.require(row["request"] is not None, "Production request did not reach the verified transport.")
            if step["sequence"] % 2 == 0:
                observed = env.read_runtime(native, tokenizer, {})
                preflight["runtime_checkpoints"].append({"sequence": step["sequence"], "runtime": observed})
                env.require(all(observed[key] == runtime[key] for key in
                                ("model", "model_digest", "runner", "server_version", "context_window")),
                            "Runtime changed during the focused evaluation.")
                persist()
        after = env.verify_snapshot(manifest)
        preflight["db_after"] = after
        preflight["reader_after"] = env.verify_reader(engine, "sql", after, manifest)
        env.require(after == snapshot, "Official DB audit differs from the initial fingerprint.")


def summarize(run, rows):
    groups = {}
    for group in GROUPS:
        attempts = [row for row in rows if row["group"] == group]
        if not attempts:
            continue
        latencies = sorted(row["generation_seconds"] for row in attempts)
        groups[group] = {
            "attempted": len(attempts),
            "generation_success": sum(row["generation_status"] == "success" for row in attempts),
            "validator_attempted": sum(row["validator"] is not None for row in attempts),
            "validator_passed": sum((row["validator"] or {}).get("status") == "success" for row in attempts),
            "execution_attempted": sum(row["executor"] is not None for row in attempts),
            "execution_success": sum((row["executor"] or {}).get("status") == "success" for row in attempts),
            "positional_matches": sum(bool((row["reference_comparison"] or {}).get("positional_match")) for row in attempts),
            "correct_rejections": sum(row.get("rejection_correct") is True for row in attempts),
            "mean_generation_seconds": mean(latencies),
            "p95_generation_seconds": latencies[-1],  # At most nine observations, nearest rank.
            **{f"mean_{field}": mean(values) if values else None
               for field in ("input_tokens", "output_tokens")
               for values in [[row[field] for row in attempts if row[field] is not None]]},
        }
    return {"status": run["status"], "planned_live_requests": len(run.get("plan", [])),
            "physical_completion_requests": sum(row["request"] is not None for row in rows),
            "sdk_max_retries": 0, "attempted": len(rows), "groups": groups,
            "semantic_review": "separate_independent_review"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Run the 18 sequential local SQL completions.")
    args = parser.parse_args()
    run_id = now()[:19].replace("-", "").replace(":", "").replace("T", "_") + "_" + uuid4().hex[:12]
    destination = OUTPUT / run_id
    destination.mkdir(parents=True)
    run = {"run_id": run_id, "mode": "live" if args.live else "offline_preflight", "started_at": now(),
           "status": "started", "source_run_id": SOURCE_ID, "snapshot_id": env.SNAPSHOT_ID,
           "runtime_contract": {"base_url": BASE_URL, "ollama_version": "0.40.21", "runner": "mlx",
                                "context_window": env.CONTEXT_WINDOW, "model_digest": env.MODEL_DIGEST,
                                "sdk_max_retries": 0, "concurrent_completions": 1, **SETTINGS}}
    preflight = {"status": "started"}
    rows = []

    def persist():
        write_json(destination / "run.json", run)
        write_json(destination / "preflight.json", preflight)

    persist()
    print(destination.relative_to(env.ROOT), flush=True)
    with (destination / "results.jsonl").open("x", encoding="utf-8") as journal:
        try:
            questions, _, manifest = env.load_contracts()
            inputs = load_inputs(questions)
            schema = get_schema_context()
            env.require(DEFAULT_PROMPT_VERSION == "v2", "Unexpected production Text-to-SQL default.")
            prompts = {group: get_text_to_sql_prompt(schema, version) for group, version in GROUPS.items()}
            pairs = [(question_id, group) for index, question_id in enumerate(IDS)
                     for group in (("A", "B") if index % 2 == 0 else ("B", "A"))]
            run.update(plan=[{"sequence": index, "question_id": question_id, "group": group,
                              "prompt_version": GROUPS[group]}
                             for index, (question_id, group) in enumerate(pairs, 1)],
                       source_sha256={str(path.relative_to(env.ROOT)): env.digest(path.read_bytes())
                                      for path in (env.DATASET, env.VALIDATION, env.MANIFEST,
                                                   *(SOURCE / name for name in ("run.json", "preflight.json", "results.json",
                                                                                "summary.json", "scored_results.json", "semantic_summary.json")),
                                                   Path(__file__).resolve())},
                       schema_sha256=env.digest(schema),
                       system_prompt_sha256={group: env.digest(prompt) for group, prompt in prompts.items()})
            preflight.update(inputs=list(inputs.values()), offline_status="pass")
            persist()
            if args.live:
                run_live(run, preflight, inputs, manifest, schema, prompts, persist, rows, journal)
            else:
                preflight["status"] = "offline_pass"
            run["status"] = "completed"
        except (Exception, KeyboardInterrupt) as error:
            preflight.update(status="failed", blocking_error=env.error_record(error))
            run["status"] = "aborted"
        finally:
            run["ended_at"] = now()
            write_json(destination / "results.json", rows)
            write_json(destination / "summary.json", summarize(run, rows))
            persist()
    return 0 if run["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
