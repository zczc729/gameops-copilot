"""Preflight and optional Structured Answer generation on 12 fixed Legacy inputs."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import platform
import time
from types import SimpleNamespace

import httpx
from openai import APIStatusError, OpenAI
from pydantic import ValidationError

from scripts.evidence_processing_sources import canonical, legacy_evidence, sha
from src.agent.answer import build_answer_messages
from src.agent.answer_context import prepare_answer_context
from src.agent.context_budget import (
    INPUT_HEADROOM_TOKENS,
    calculate_input_token_budget,
    count_answer_input_tokens,
    load_answer_tokenizer,
    verify_answer_runtime,
)
from src.agent.prompts.answer import get_answer_prompt
from src.agent.prompts.structured_answer import (
    DEFAULT_PROMPT_VERSION,
    STRUCTURED_ANSWER_PROMPTS,
    get_structured_answer_prompt,
)
from src.agent.structured_answer import SQLValueClaim, StructuredAnswer
from src.agent.structured_answer_generation import (
    build_structured_answer_messages,
    generate_structured_answer,
)
from try_evidence_processing_ablation import SOURCE as LEGACY, require, restore_state
from try_evidence_processing_benchmark import (
    DATASET, EVAL, ROOT, SEOUL, SNAPSHOT, elapsed_ms, now, read_json, write_json,
)


MODEL = "gemma4:e4b"
SETTINGS = {"temperature": 0, "reasoning_effort": "none", "max_tokens": 2048}
LEGACY_PROMPT = "v2"
LEGACY_GROUP = "legacy_baseline"
FINAL = EVAL / "evidence_processing_final_comparison/20261202_193759_553556"
SELECTION = EVAL / "structured_answer_poc_questions_v1.json"
OUTPUT = EVAL / "structured_answer_poc"
RUBRIC = (
    "question", "route", "category", "answerability", "expected_answer",
    "required_facts", "required_citations", "required_limitations", "forbidden_claims",
)
LEGACY_METRICS = (
    "raw_answer", "generated_answer", "generation_success", "finish_reason", "error",
    "server_input_tokens", "output_tokens", "answer_generation_ms",
)


def structured_request(entry, prompt_version, schema):
    return {
        "model": MODEL, **SETTINGS,
        "messages": build_structured_answer_messages(entry["question"], entry["context"], prompt_version),
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "structured_answer", "strict": True, "schema": schema},
        },
    }


def fixed_cases(selection, archive_run, tokenizer, prompt_version, schema):
    require(sha(DATASET.read_bytes()) == selection["dataset_sha256"], "Dataset hash differs.")
    source = selection["legacy_review_source"]
    review_audit = read_json(FINAL / "preflight.json")["semantic_source_audit"]["verified"]
    require(source["run_id"] == archive_run["run_id"] == LEGACY.name
            and source["sha256"] == review_audit[LEGACY.name]["sha256"]["scored_results.json"]
            and source["raw_results_sha256"] == sha((LEGACY / "results.json").read_bytes()),
            "Legacy review or original results provenance differs.")
    prompt_hash = sha(get_answer_prompt(LEGACY_PROMPT))
    require(archive_run["model"] == MODEL and archive_run["generation_settings"] == SETTINGS
            and archive_run["prompt_version"] == LEGACY_PROMPT
            and archive_run["system_prompt_sha256"] == prompt_hash
            and archive_run["runtime"]["model_digest"] == tokenizer.model_digest,
            "Legacy model, digest, prompt or generation settings differ.")

    entries = {row["question_id"]: row for row in read_json(DATASET)}
    audits = {row["question_id"]: row for row in read_json(LEGACY / "preflight.json")["questions"]}
    final_rows = {row["question_id"]: row for row in read_json(FINAL / "results.json") if row["group"] == "A"}
    snapshot_docs = {row["document_id"]: row for row in read_json(SNAPSHOT)["rag"]["documents"]}
    raw_rows = read_json(LEGACY / "results.json")
    identifiers = [row["question_id"] for row in selection["questions"]]
    require(len(set(identifiers)) == len(identifiers) == 12, "Expected 12 distinct fixed questions.")

    cases = []
    for selected in selection["questions"]:
        ident = selected["question_id"]
        entry, audit, final = entries[ident], audits[ident], final_rows[ident]
        review = selected["legacy_semantic_review"]
        legacy = raw_rows[review["source_result_index"]]
        context = entry["context"]
        counts = audit["legacy_counts"]
        state = restore_state(entry, audit, snapshot_docs)
        prepared = prepare_answer_context(state, counts["sql_rows"], counts["rag_documents"])
        sql, rag = prepared.sql_evidence, prepared.rag_evidence
        _, sql_payload, _ = legacy_evidence(entry)
        document_ids = [document.source_id for document in rag.documents]
        legacy_request = {
            "model": MODEL, **SETTINGS,
            "messages": build_answer_messages(entry["question"], context, LEGACY_PROMPT),
        }
        request_hash = sha(canonical(legacy_request))
        legacy_local = count_answer_input_tokens(tokenizer.tokenizer, legacy_request["messages"])
        request = structured_request(entry, prompt_version, schema)
        structured_local = count_answer_input_tokens(tokenizer.tokenizer, request["messages"])
        require(
            legacy["question_id"] == ident and legacy["evaluation_group"] == LEGACY_GROUP
            and all(legacy[key] == entry[key] for key in RUBRIC)
            and all(final[key] == legacy[key] for key in LEGACY_METRICS)
            and final["generation_source"]["run_id"] == LEGACY.name
            and final["generation_source"]["execution_order"] == legacy["execution_order"]
            and sha(legacy["raw_answer"]) == final["raw_answer_sha256"] == selected["legacy_raw_answer_sha256"]
            and sha(entry["question"]) == selected["question_sha256"]
            and prepared.context == context == legacy["context"] == final["context"]
            and sha(context) == audit["legacy_context_sha256"] == selected["context_sha256"] == final["context_sha256"]
            and audit["source_verified"] and not audit["source_errors"]
            and counts == legacy["included_counts"] == final["included_counts"]
            and document_ids == legacy["included_document_ids"] == final["included_document_ids"]
            and (sql.status, rag.status) == (final["sql_status"], final["rag_status"])
            and request_hash == final["request_sha256"]
            and legacy_local == legacy["server_input_tokens"] == final["local_input_tokens"]
            and request["messages"][1] == legacy_request["messages"][1],
            f"Archived Legacy request, review, or evidence differs for {ident}.",
        )
        cases.append({
            **selected,
            **{key: entry[key] for key in RUBRIC},
            "context": context,
            "evidence": {
                "sql_status": sql.status,
                "sql_query": sql.query,
                "sql_result": sql_payload,
                "rag_status": rag.status,
                "rag_retrieved_count": rag.retrieved_document_count,
                "rag_context_truncated": final["evidence_context_truncated"]["rag"],
                "rag_documents": [
                    {"document_number": number, "source_id": doc.source_id, "source_key": doc.source_key,
                     "title": doc.title, "content": doc.content}
                    for number, doc in enumerate(rag.documents, start=1)
                ],
                "included_counts": counts,
                "original_counts": audit["original_counts"],
            },
            "legacy": {
                **{key: legacy[key] for key in LEGACY_METRICS},
                "local_input_tokens": legacy_local,
                "request_sha256": request_hash,
            },
            "structured_request_sha256": sha(canonical(request)),
            "structured_local_input_tokens": structured_local,
            "structured_minus_legacy_local_input_tokens": structured_local - legacy_local,
        })
    return cases


def native_json(client, method, endpoint, **kwargs):
    response = client.request(method, endpoint, **kwargs)
    response.raise_for_status()
    return response.json()


def measure_runtime(native, tokenizer, report):
    report["server_version"] = native_json(native, "GET", "/api/version")["version"]
    tags = native_json(native, "GET", "/api/tags")["models"]
    installed = next((row for row in tags if row["name"] == MODEL), None)
    require(installed is not None, f"Ollama does not have {MODEL} installed.")
    report["installed_model_digest"] = installed["digest"].removeprefix("sha256:")
    require(report["installed_model_digest"] == tokenizer.model_digest, "Installed model digest differs.")
    loaded = native_json(native, "GET", "/api/ps")["models"]
    report["initial_loaded_models"] = [row["name"] for row in loaded]
    if MODEL not in report["initial_loaded_models"]:
        require(not loaded, "A different model is loaded on this Ollama server.")
        load = native_json(native, "POST", "/api/chat", json={"model": MODEL, "messages": [], "stream": False})
        report["load_only"] = {
            "done": load.get("done"), "done_reason": load.get("done_reason"),
            "generation_count": load.get("eval_count", 0),
        }
        require(report["load_only"] == {"done": True, "done_reason": "load", "generation_count": 0}
                and load.get("message", {}).get("content") == "", "Ollama did not confirm load-only execution.")
    return verify_answer_runtime(native, tokenizer)


def inspect_references(answer, evidence):
    sql = evidence["sql_result"]
    sql_available = evidence["sql_status"] == "success" and sql is not None
    rows, columns = (sql["rows"], sql["columns"]) if sql_available else ([], [])
    complete_empty = sql_available and not (rows or sql["truncated"] or sql["context_truncated"])
    documents = {doc["document_number"]: doc for doc in evidence["rag_documents"]}
    references = []
    for index, claim in enumerate(answer.claims):
        refs = [claim.evidence_ref] if isinstance(claim, SQLValueClaim) else claim.evidence_refs
        for ref in refs:
            item = {"claim_index": index, **ref.model_dump()}
            if ref.source == "sql":
                row_valid = ref.row_index < len(rows)
                column_valid = ref.column_name in columns
                has_cell = row_valid and column_valid and ref.column_name in rows[ref.row_index]
                item.update(row_valid=row_valid, column_valid=column_valid, cell_available=has_cell,
                            cell_value=rows[ref.row_index][ref.column_name] if has_cell else None)
            elif ref.source == "rag":
                document = documents.get(ref.document_number)
                item.update(document_valid=document is not None, document=document)
            else:
                item.update(sql_result_usable=sql_available, complete_empty_result=complete_empty)
            references.append(item)
    return references


def reject_json_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def error_details(exc):
    return {"type": type(exc).__name__, "message": str(exc)}


def generate_case(client, case, prompt_version, schema):
    capture = {
        "llm_called": False, "raw_http_response": None, "http_status": None,
        "raw_answer": None, "usage": None, "finish_reason": None, "answer_generation_ms": None,
    }
    request = structured_request(case, prompt_version, schema)

    def create(**kwargs):
        require(kwargs == request and sha(canonical(kwargs)) == case["structured_request_sha256"],
                "Structured Answer generation request differs from preflight.")
        capture["llm_called"] = True
        start = time.perf_counter()
        try:
            raw = client.chat.completions.with_raw_response.create(**kwargs)
            capture.update(raw_http_response=raw.text, http_status=raw.status_code)
            response = raw.parse()
        except APIStatusError as exc:
            capture.update(raw_http_response=exc.response.text, http_status=exc.status_code)
            raise
        finally:
            capture["answer_generation_ms"] = elapsed_ms(start)
        usage = response.usage
        capture["usage"] = usage.model_dump(mode="json") if usage is not None else None
        if response.choices:
            choice = response.choices[0]
            capture.update(raw_answer=choice.message.content, finish_reason=choice.finish_reason)
        return response

    adapter = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    answer, error = None, None
    try:
        answer = generate_structured_answer(adapter, case["question"], case["context"], MODEL, prompt_version)
    except Exception as exc:
        error = error_details(exc)

    content = capture["raw_answer"]
    json_success = None
    if content is not None:
        try:
            json.loads(content, parse_constant=reject_json_constant)
            json_success = True
        except (ValueError, RecursionError):
            json_success = False

    generation_success = answer is not None
    schema_error = error if error and error["type"] == "ValidationError" else None
    # The generator rejects non-stop responses before validating them. Measure the
    # untouched content independently for those responses.
    if answer is None and schema_error is None and content is not None and content.strip():
        try:
            answer = StructuredAnswer.model_validate_json(content)
        except ValidationError as exc:
            schema_error = error_details(exc)

    normal_stop = capture["finish_reason"] == "stop" if capture["http_status"] == 200 else None
    if error:
        if capture["http_status"] != 200:
            error["stage"] = "request" if capture["llm_called"] else "request_contract"
        elif capture["finish_reason"] is None:
            error["stage"] = "response_envelope"
        elif not normal_stop:
            error["stage"] = "finish_reason"
        elif content is None or not content.strip():
            error["stage"] = "empty_content"
        elif json_success is False:
            error["stage"] = "json_parsing"
        else:
            error["stage"] = "pydantic_validation" if schema_error else "generation"
    references = inspect_references(answer, case["evidence"]) if answer is not None else []
    usage = capture["usage"] or {}
    server_input = usage.get("prompt_tokens")
    return {
        **capture,
        "status": "generated" if generation_success else "generation_failed",
        "generation_success": generation_success,
        "normal_stop": normal_stop,
        "json_parsing_success": json_success,
        "pydantic_validation_success": (
            True if answer is not None else False if schema_error is not None else None
        ),
        "validated_answer": answer.model_dump(mode="json") if answer is not None else None,
        "answerability_match": answer.answerability == case["answerability"] if answer is not None else None,
        "answerability_match_by_v1_scope": (
            answer.answerability == case["answerability_by_v1_scope"] if answer is not None else None
        ),
        "claim_count": len(answer.claims) if answer is not None else None,
        "limitation_count": len(answer.limitations) if answer is not None else None,
        "reference_checks": references,
        "server_input_tokens": server_input,
        "output_tokens": usage.get("completion_tokens"),
        "local_server_input_tokens_match": (
            server_input == case["structured_local_input_tokens"] if server_input is not None else None
        ),
        "error": error,
        "schema_error": schema_error,
    }


def summarize(run, preflight, results):
    generated = [row["structured"] for row in results if row["structured"]["llm_called"]]
    observations = {}
    for key in ("server_input_tokens", "output_tokens", "answer_generation_ms"):
        values = [row[key] for row in generated if row[key] is not None]
        observations[key] = {"observed": len(values), "sum": sum(values) if values else None}
    return {
        "run_id": run["run_id"],
        "status": run["status"],
        "preflight_status": preflight["status"],
        "selected_count": len(preflight.get("questions", [])),
        "legacy_generation_successes": sum(case["legacy"]["generation_success"] for case in preflight.get("questions", [])),
        "legacy_semantic_passes": sum(case["legacy_semantic_review"]["semantic_review"]["overall_pass"] is True
                                     for case in preflight.get("questions", [])),
        "input_budget_exceeded_ids": preflight.get("input_budget_exceeded_ids"),
        "structured_result_statuses": Counter(row["structured"]["status"] for row in results),
        "model_calls": len(generated),
        "structured_diagnostics": {
            field: {
                "passed": sum(row[field] is True for row in generated),
                "observed": sum(row[field] is not None for row in generated),
            }
            for field in (
                "generation_success", "normal_stop", "json_parsing_success", "pydantic_validation_success",
                "answerability_match", "answerability_match_by_v1_scope", "local_server_input_tokens_match",
            )
        },
        "structured_reference_diagnostics": {
            key: dict(Counter("valid" if ref[key] else "invalid"
                              for row in generated for ref in row["reference_checks"] if key in ref))
            for key in ("row_valid", "column_valid", "document_valid", "sql_result_usable")
        },
        "error_types": Counter(row["structured"]["error"]["type"] for row in results if row["structured"]["error"]),
        "structured_observations": observations,
        "structured_semantic_review_status": "pending",
    }


def run_cases(client, cases, eligible, check_runtime, prompt_version, schema, save_result):
    for case in cases:
        ident = case["question_id"]
        if ident not in eligible:
            result = {"status": "input_budget_exceeded", "llm_called": False,
                      "error": {"type": "InputBudgetExceeded", "message": "Fixed input exceeds the measured budget."}}
        else:
            try:
                check_runtime()
                result = generate_case(client, case, prompt_version, schema)
            except Exception as exc:
                result = {"status": "case_error", "llm_called": False, "error": error_details(exc)}
        save_result({**case, "structured": result})
        print(f"{ident}: {result['status']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Generate on the fixed questions that fit the measured budget.")
    parser.add_argument("--ollama-port", type=int, default=11435, help="Local Ollama port (default: 11435).")
    parser.add_argument("--prompt-version", choices=STRUCTURED_ANSWER_PROMPTS, default=DEFAULT_PROMPT_VERSION)
    args = parser.parse_args()
    if not 1 <= args.ollama_port <= 65535:
        parser.error("Expected a valid local Ollama port.")

    run_id = datetime.now(SEOUL).strftime("%Y%m%d_%H%M%S_%f")
    output = OUTPUT / run_id
    output.mkdir(parents=True, exist_ok=False)
    print(f"Run directory: {output.relative_to(ROOT)}", flush=True)
    url = f"http://127.0.0.1:{args.ollama_port}"
    schema = StructuredAnswer.model_json_schema()
    prompt_version = args.prompt_version
    run = {
        "run_id": run_id, "status": "preflight", "started_at": now(),
        "mode": "live" if args.live else "preflight_only", "server_url": url,
        "model": MODEL, "generation_settings": SETTINGS, "max_automatic_generation_retries": 0,
        "prompt_version": prompt_version, "prompt_sha256": sha(get_structured_answer_prompt(prompt_version)),
        "schema_sha256": sha(json.dumps(schema, ensure_ascii=False, separators=(",", ":"))),
        "schema": schema, "python": platform.python_version(), "platform": platform.platform(),
        "input_headroom_tokens": INPUT_HEADROOM_TOKENS, "runtime": None,
        "comparison_scope": "Legacy V2 vs Structured prompt and schema-constrained generation on the same evidence",
    }
    preflight = {"status": "blocked", "runtime_observations": {}, "questions": []}
    results = []
    write_json(output / "run.json", run)
    write_json(output / "results.json", results)

    def save_result(row):
        results.append(row)
        write_json(output / "results.json", results)

    def persist():
        write_json(output / "run.json", run)
        write_json(output / "preflight.json", preflight)
        write_json(output / "summary.json", summarize(run, preflight, results))

    try:
        source_paths = (DATASET, SELECTION, SNAPSHOT, LEGACY / "run.json", LEGACY / "preflight.json",
                        LEGACY / "results.json", FINAL / "preflight.json", FINAL / "results.json", Path(__file__).resolve())
        run["source_sha256"] = {str(path.relative_to(ROOT)): sha(path.read_bytes()) for path in source_paths}
        source_run = read_json(LEGACY / "run.json")
        run["legacy_source"] = {key: source_run[key] for key in
                                ("run_id", "server_url", "model", "prompt_version", "system_prompt_sha256",
                                 "generation_settings", "runtime", "python", "platform", "started_at")}
        selection = read_json(SELECTION)
        run["legacy_semantic_review_source"] = selection["legacy_review_source"]
        run["fixed_questions"] = [{key: row[key] for key in ("question_id", "question_sha256", "context_sha256")}
                                  for row in selection["questions"]]
        tokenizer = load_answer_tokenizer()
        run["tokenizer"] = {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"}
        cases = fixed_cases(selection, source_run, tokenizer, prompt_version, schema)
        preflight["questions"] = cases
        persist()

        with httpx.Client(base_url=url, timeout=120, trust_env=False) as native:
            runtime = measure_runtime(native, tokenizer, preflight["runtime_observations"])
            run["runtime"] = asdict(runtime)
            preflight["runtime"] = run["runtime"]
            run["legacy_environment_differences"] = {
                key: {"legacy": source_run[key], "structured": run[key]}
                for key in ("server_url", "python", "platform") if run[key] != source_run[key]
            }
            for key, value in run["runtime"].items():
                if value != source_run["runtime"][key]:
                    run["legacy_environment_differences"][key] = {
                        "legacy": source_run["runtime"][key], "structured": value,
                    }
            budget = calculate_input_token_budget(runtime.context_window, SETTINGS["max_tokens"], INPUT_HEADROOM_TOKENS)
            eligible = set()
            for case in cases:
                case["input_budget_remaining"] = budget - case["structured_local_input_tokens"]
                case["input_budget_exceeded"] = case["input_budget_remaining"] < 0
                if not case["input_budget_exceeded"]:
                    eligible.add(case["question_id"])
            exceeded = [case["question_id"] for case in cases if case["input_budget_exceeded"]]
            preflight.update(
                status="budget_exceeded" if exceeded else "pass",
                input_budget=budget, input_budget_exceeded_ids=exceeded,
                legacy_local_server_token_matches=len(cases),
                structured_minimum_context_window=max(case["structured_local_input_tokens"] for case in cases)
                + SETTINGS["max_tokens"] + INPUT_HEADROOM_TOKENS,
            )
            run["status"] = "preflight_completed"
            persist()
            print(f"Context {runtime.context_window}, input budget {budget}, eligible {len(eligible)}/{len(cases)}.", flush=True)

            if args.live:
                def check_runtime():
                    require(verify_answer_runtime(native, tokenizer) == runtime,
                            "Ollama runtime differs from the measured preflight.")

                run["status"] = "running"
                persist()
                with OpenAI(base_url=url + "/v1", api_key="ollama", max_retries=0,
                            http_client=httpx.Client(timeout=120, trust_env=False)) as client:
                    run_cases(client, cases, eligible, check_runtime, prompt_version, schema, save_result)
                run["status"] = ("completed_with_failures"
                                 if any(row["structured"]["status"] != "generated" for row in results)
                                 else "completed")
    except BaseException as exc:
        run.update(status="interrupted" if run["status"] == "running" else "blocked", error=error_details(exc))
        if preflight["status"] == "blocked":
            preflight["error"] = run["error"]
        raise
    finally:
        run.update(completed_at=now(), result_count=len(results))
        persist()

    return 0 if preflight["status"] == "pass" or args.live and eligible else 2


if __name__ == "__main__":
    raise SystemExit(main())
