"""Evaluation A: paired, fixed-evidence Answer Generation with live Ollama telemetry."""

import argparse
import json
import math
import platform
import statistics
import time

from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
from openai import OpenAI

from scripts.evidence_processing_sources import canonical, sha, verify_sources
from src.agent.answer import DEFAULT_ANSWER_MODEL, MAX_ANSWER_OUTPUT_TOKENS, build_answer_messages
from src.agent.answer_benchmark import run_answer_benchmark
from src.agent.answer_context import prepare_answer_context
from src.agent.context_budget import (
    calculate_input_token_budget,
    count_answer_input_tokens,
    fit_answer_evidence_budget,
    fit_computation_budget,
    load_answer_tokenizer,
    verify_answer_runtime,
)
from src.agent.evidence_processor import format_processed_answer_evidence, process_answer_evidence
from src.agent.evidence_validator import validate_answer_evidence
from src.agent.prompts.answer import get_answer_prompt
from try_answer_benchmark import save_json, validate_dataset


ROOT = Path(__file__).resolve().parent
EVAL = ROOT / "data/evaluation"
DATASET = EVAL / "answer_generation_questions_v1.json"
HISTORICAL = EVAL / "answer_evaluation/20261127_134722_218656/gemma4_e4b_v2.json"
FORMAT_RUN = EVAL / "answer_context_format_evaluation/20261201_155307_504102"
SNAPSHOT = ROOT / "reports/final/gameops-eval-5433-20261127T170148+0900.manifest.json"
OUTPUT = EVAL / "evidence_processing_evaluation"
MODEL = DEFAULT_ANSWER_MODEL
PROMPT = "v2"
WINDOW = 8192
BUDGET = 6080
SETTINGS = {"temperature": 0, "reasoning_effort": "none", "max_tokens": MAX_ANSWER_OUTPUT_TOKENS}
GROUPS = ("legacy_baseline", "same_evidence", "production_changed_scope")
SEOUL = ZoneInfo("Asia/Seoul")
METRICS = (
    "overall_pass", "factual_accuracy", "faithfulness", "required_fact_coverage",
    "numerical_accuracy", "unit_accuracy", "citation_accuracy", "citation_coverage",
    "limitation_awareness", "partial_answer_quality", "abstention_accuracy",
    "hallucination_rate", "forbidden_claim_rate",
)
KNOWN_ISSUES = {
    "AG1_019": "Stored full label despite an unanswerable publication-time subquestion; "
               "document creation and effective time do not establish publication time.",
    "AG1_037": "Controlled Android-only SQL for a question primarily requesting iOS.",
    "AG1_038": "Controlled one-day SQL for a two-day question.",
}


def now():
    return datetime.now(SEOUL).isoformat()


def elapsed_ms(start):
    return (time.perf_counter() - start) * 1000


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, data):
    # Existing writer persists by replacement. Canonical conversion preserves native values
    # as text in the audit alongside independently recorded Python type information.
    save_json(path, json.loads(json.dumps(data, ensure_ascii=False, default=str, allow_nan=False)))


def input_tokens(tokenizer, question, context):
    return count_answer_input_tokens(tokenizer, build_answer_messages(question, context, PROMPT))


def verify_archives(entries, tokenizer):
    historical = read_json(HISTORICAL)
    if (
        historical["dataset_sha256"] != sha(DATASET.read_bytes())
        or historical["prompt_sha256"] != sha(get_answer_prompt(PROMPT))
        or historical["model"] != MODEL or historical["prompt_version"] != PROMPT
        or len(historical["results"]) != len(entries)
        or any(canonical(entry) != canonical({key: past.get(key) for key in entry})
               for entry, past in zip(entries, historical["results"], strict=True))
    ):
        raise ValueError("Archived question, Context, rubric, model or V2 prompt differs.")

    format_run = read_json(FORMAT_RUN / "run.json")
    format_dataset = EVAL / "answer_context_format_questions_v1.json"
    format_results = read_json(FORMAT_RUN / "results.json")
    if (
        format_run["dataset_sha256"] != sha(format_dataset.read_bytes())
        or format_run["prompt_sha256"] != sha(get_answer_prompt(PROMPT))
        or len(format_run["plan"]) != len(format_results) or len(format_results) != 60
    ):
        raise ValueError("Context Format archive manifest differs.")
    by_id = {row["question_id"]: row for row in read_json(format_dataset)}
    for plan, row in zip(format_run["plan"], format_results, strict=True):
        entry = by_id[row["question_id"]]
        if (
            any(row[key] != value for key, value in plan.items())
            or entry["question"] != row["question"]
            or entry["contexts"][row["context_format"]] != row["context"]
            or input_tokens(tokenizer, row["question"], row["context"]) != row["prompt_tokens"]
        ):
            raise ValueError("Context Format archive no longer matches its recorded input.")

    stats = historical["summary"]["overall"]
    return {
        "historical_baseline": {
            "result_path": str(HISTORICAL.relative_to(ROOT)), "result_sha256": sha(HISTORICAL.read_bytes()),
            "model_id_prefix": historical["model_id"], "full_digest": None,
            "server_version": None, "runner": None, "allocated_context_window": None,
            "generation_success_count": stats["success_count"], "question_count": len(entries),
            "generation_latency": stats["latency"], "question_context_rubric_matches": len(entries),
        },
        "context_format_reference": {
            "run_path": str(FORMAT_RUN.relative_to(ROOT)), "server": format_run["server"],
            "settings": {key: format_run[key] for key in SETTINGS},
            "dataset_sha256": format_run["dataset_sha256"],
            "results_sha256": sha((FORMAT_RUN / "results.json").read_bytes()),
            "recorded_local_server_token_matches": len(format_results),
        },
    }


def computation_count(evidence):
    return sum(len(group["values"]) for group in evidence.grouped_computations["groups"])


def describe_candidate(entry, state, evidence, tokenizer, processing_ms, potential):
    if evidence is None:
        return {"eligible": False, "reason": "minimum_evidence_exceeds_budget",
                "processing_ms": processing_ms, "computations_available": potential,
                "input_budget_exceeded": True}
    start = time.perf_counter()
    context = format_processed_answer_evidence(evidence)
    processing_ms += elapsed_ms(start)
    tokens = input_tokens(tokenizer, entry["question"], context)
    sql, rag = evidence.prepared.sql_evidence, evidence.prepared.rag_evidence
    counts = {
        "sql_rows": sql.payload["included_row_count"] if sql.payload else (
            0 if sql.status == "context_limit_exceeded" else None
        ),
        "rag_documents": len(rag.documents) if rag.retrieved_document_count is not None else None,
    }
    start = time.perf_counter()
    validation = validate_answer_evidence(state, evidence, context, tokenizer, BUDGET, PROMPT)
    validation_ms = elapsed_ms(start)
    included = computation_count(evidence)
    return {
        "eligible": validation.valid and tokens <= BUDGET,
        "reason": None if validation.valid else "evidence_validation_failed",
        "context": context, "context_format": "B", "local_input_tokens": tokens,
        "input_budget_exceeded": tokens > BUDGET,
        "included_counts": counts,
        "included_document_ids": [doc.source_id for doc in rag.documents],
        "sql_status": sql.status, "rag_status": rag.status,
        "sql_completeness": asdict(evidence.sql_completeness) if evidence.sql_completeness else None,
        "rag_completeness": asdict(evidence.rag_completeness) if evidence.rag_completeness else None,
        "sql_semantic_metadata": [asdict(item) for item in evidence.sql_metadata],
        "rag_semantic_metadata": [asdict(item) for item in evidence.rag_metadata],
        "computations_available": potential, "computations_included": included,
        "computations_omitted": potential - included,
        "computations_omitted_in_b_context": evidence.omitted_computation_count,
        "computations_omitted_with_source_rows": potential - included - evidence.omitted_computation_count,
        "validation": asdict(validation), "processing_ms": processing_ms, "validation_ms": validation_ms,
    }


def prepare_question(entry, state, audit, tokenizer):
    question = entry["question"]
    tokens = input_tokens(tokenizer, question, entry["context"])
    baseline = {
        "eligible": tokens <= BUDGET, "context": entry["context"], "context_format": "legacy",
        "local_input_tokens": tokens, "input_budget_exceeded": tokens > BUDGET,
        "included_counts": audit["legacy_counts"], "reason": None if tokens <= BUDGET else "input_budget",
        "included_document_ids": [
            doc["source_id"] for doc in audit["rag"]["documents"] if doc["included"]
        ],
    }
    candidates = {"legacy_baseline": baseline}
    if state is None:
        unavailable = {"eligible": False, "reason": "original_evidence_unverified"}
        return {**audit, "candidates": {**candidates, "same_evidence": unavailable,
                                        "full_production": unavailable}}

    counts = audit["legacy_counts"]
    start = time.perf_counter()
    full = fit_answer_evidence_budget(state, tokenizer, BUDGET, PROMPT)
    full_ms = elapsed_ms(start)
    original = process_answer_evidence(prepare_answer_context(
        state, audit["original_counts"]["sql_rows"], audit["original_counts"]["rag_documents"]
    ))
    full_detail = describe_candidate(entry, state, full, tokenizer, full_ms, computation_count(original))
    full_detail["same_legacy_scope"] = full_detail["included_counts"] == counts if full is not None else None
    candidates["full_production"] = full_detail

    if audit["sql"]["status"] == "context_limit_exceeded" or audit["rag"]["status"] == "context_limit_exceeded":
        candidates["same_evidence"] = {"eligible": False, "reason": "zero_evidence_after_legacy_context_cut"}
    else:
        start = time.perf_counter()
        prepared = prepare_answer_context(state, counts["sql_rows"], counts["rag_documents"])
        if prepared.context != baseline["context"]:
            raise ValueError(f"Reconstructed legacy Context differs: {entry['question_id']}.")
        processed = process_answer_evidence(prepared)
        same = fit_computation_budget(processed, tokenizer, question, BUDGET, PROMPT)
        detail = describe_candidate(entry, state, same, tokenizer, elapsed_ms(start), computation_count(processed))
        if detail.get("included_counts", counts) != counts:
            raise ValueError(f"Same-evidence scope changed: {entry['question_id']}.")
        candidates["same_evidence"] = detail
    if full_detail["same_legacy_scope"] and full_detail["eligible"]:
        if full_detail["context"] != candidates["same_evidence"].get("context"):
            raise ValueError(f"Production and fixed-prefix Contexts differ at the same scope: {entry['question_id']}.")
    return {**audit, "candidates": candidates}


def plan_jobs(preflight):
    """Hold the prefix fixed for the primary comparison and alternate pair order."""
    jobs = []
    for index, item in enumerate(preflight):
        candidates = item["candidates"]
        order = list(GROUPS[:2])
        if index % 2:
            order.reverse()
        full = candidates["full_production"]
        order += ["production_changed_scope"] if full.get("same_legacy_scope") is False else []
        for group in order:
            candidate = candidates["full_production" if group == GROUPS[2] else group]
            same_over_budget = (
                group == GROUPS[1] and candidate.get("reason") == "minimum_evidence_exceeds_budget"
            )
            if candidate.get("context") is not None or same_over_budget:
                jobs.append((item["question_id"], group, candidate))
    return jobs


def capture_generation(client, entry, context):
    response = None
    called = False

    def capture(**request):
        nonlocal response, called
        expected = {"model": MODEL, "messages": build_answer_messages(entry["question"], context, PROMPT),
                    **SETTINGS}
        if request != expected:
            raise RuntimeError("Production Answer Generation request diverged from the verified settings.")
        called = True
        response = client.chat.completions.create(**request)
        if not response.choices:
            raise ValueError("LLM returned no choices.")
        return response

    adapter = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture)))
    (result,) = run_answer_benchmark(adapter, [{**entry, "context": context}], MODEL, PROMPT)
    choice = response.choices[0] if response and response.choices else None
    usage = response.usage if response else None
    return result, called, {
        "server_input_tokens": usage.prompt_tokens if usage else None,
        "output_tokens": usage.completion_tokens if usage else None,
        "finish_reason": choice.finish_reason if choice else None,
        "raw_answer": choice.message.content if choice else None,
    }


def request_result(client, entry, audit, group, candidate, runtime, execution_order):
    context = candidate.get("context")
    if candidate["eligible"]:
        result, called, telemetry = capture_generation(client, entry, context)
    else:
        called = False
        result = {**entry, "error": candidate["reason"], "evaluation_status": "generation_blocked",
                  "generated_answer": None, "latency_ms": None}
        telemetry = dict.fromkeys(("server_input_tokens", "output_tokens", "finish_reason", "raw_answer"))
    generation_ms = result["latency_ms"]
    processing_ms = candidate.get("processing_ms")
    validation_ms = candidate.get("validation_ms")
    return {
        **result, **telemetry, "context": context if called else None,
        "evaluation_group": group, "execution_order": execution_order,
        "model": MODEL, "model_digest": runtime.model_digest, "prompt_version": PROMPT,
        "system_prompt_sha256": sha(get_answer_prompt(PROMPT)), "generation_settings": SETTINGS,
        "original_counts": audit["original_counts"], "included_counts": candidate.get("included_counts"),
        "included_document_ids": candidate.get("included_document_ids"),
        "computations_available": candidate.get("computations_available"),
        "computations_included": candidate.get("computations_included"),
        "computations_omitted": candidate.get("computations_omitted"),
        "computations_omitted_in_b_context": candidate.get("computations_omitted_in_b_context"),
        "computations_omitted_with_source_rows": candidate.get("computations_omitted_with_source_rows"),
        "evidence_validation": candidate.get("validation"), "context_format": candidate.get("context_format"),
        "local_input_tokens": candidate.get("local_input_tokens"), "input_budget": BUDGET,
        "input_budget_exceeded": candidate.get("input_budget_exceeded", False),
        "llm_called": called, "generation_success": called and result["error"] is None,
        "evidence_processing_ms": processing_ms, "evidence_validation_ms": validation_ms,
        "answer_generation_ms": generation_ms,
        "total_ms": sum(value for value in (processing_ms, validation_ms, generation_ms) if value is not None),
        "semantic_review": dict.fromkeys(METRICS),
        "legacy_rubric_scope_changed": group == GROUPS[2],
    }


def distribution(values):
    values = sorted(value for value in values if value is not None)
    return {"n": len(values), "mean": statistics.mean(values) if values else None,
            "p95": values[math.ceil(len(values) * .95) - 1] if values else None}


def group_stats(rows, planned):
    checked = [row["evidence_validation"]["valid"] for row in rows if row["evidence_validation"] is not None]
    successes = sum(row["generation_success"] for row in rows)
    matches = [row["server_input_tokens"] == row["local_input_tokens"]
               for row in rows if row["server_input_tokens"] is not None]
    return {
        "planned": planned, "recorded": len(rows), "llm_calls": sum(row["llm_called"] for row in rows),
        "generation_success_count": successes, "generation_success_rate": successes / len(rows) if rows else None,
        "validation_pass_count": sum(checked), "validation_checked_count": len(checked),
        "validation_pass_rate": sum(checked) / len(checked) if checked else None,
        "input_budget_exceeded_count": sum(row["input_budget_exceeded"] for row in rows),
        "output_limit_count": sum(row["finish_reason"] == "length" for row in rows),
        "local_server_token_match_count": sum(matches), "server_token_count_available": len(matches),
        "calculation_applicable_questions": sum((row["computations_available"] or 0) > 0 for row in rows),
        **{key: sum(row[key] or 0 for row in rows) for key in (
            "computations_available", "computations_included", "computations_omitted",
            "computations_omitted_in_b_context", "computations_omitted_with_source_rows",
        )},
        "statistics": {key: distribution(row[key] for row in rows) for key in (
            "local_input_tokens", "server_input_tokens", "output_tokens", "evidence_processing_ms",
            "evidence_validation_ms", "answer_generation_ms", "total_ms",
        )},
    }


def summarize(jobs, results):
    by_group = {group: [row for row in results if row["evaluation_group"] == group] for group in GROUPS}
    summary = {
        "groups": {group: group_stats(by_group[group], sum(job[1] == group for job in jobs)) for group in GROUPS},
        "paired": {},
    }
    for group in GROUPS[1:]:
        planned = {ident for ident, label, candidate in jobs if label == group and candidate["eligible"]}
        left = {row["question_id"]: row for row in by_group[GROUPS[0]] if row["llm_called"]}
        right = {row["question_id"]: row for row in by_group[group] if row["llm_called"]}
        ids = sorted(planned & left.keys() & right.keys())
        summary["paired"][group] = {
            "question_ids": ids, "planned_comparable_count": len(planned),
            "legacy_baseline": group_stats([left[ident] for ident in ids], len(planned)),
            group: group_stats([right[ident] for ident in ids], len(planned)),
        }
    return summary


def execute_live(native, client, tokenizer, entries, preflight, jobs, manifest, output):
    load = native.post("/api/chat", json={
        "model": MODEL, "messages": [], "stream": False, "keep_alive": "10m",
    })
    load.raise_for_status()
    body = load.json()
    if (
        body.get("done") is not True or body.get("done_reason") != "load"
        or body.get("message", {}).get("content") != ""
        or body.get("eval_count", 0) or body.get("prompt_eval_count", 0)
    ):
        raise RuntimeError("Ollama did not confirm a load-only request.")
    runtime = verify_answer_runtime(native, tokenizer)
    manifest["load_only"] = {"done_reason": body["done_reason"], "generation_count": 0}
    manifest["runtime"] = asdict(runtime)
    if runtime.context_window != WINDOW or calculate_input_token_budget(runtime.context_window) != BUDGET:
        raise RuntimeError("Allocated Ollama window or computed input budget does not match Evaluation A.")
    manifest["historical_model_id_prefix_matches"] = runtime.model_digest.startswith(
        manifest["historical_baseline"]["model_id_prefix"]
    )
    manifest["status"] = "running"
    write_json(output / "run.json", manifest)

    audits = {row["question_id"]: row for row in preflight}
    results = []
    for index, (ident, group, candidate) in enumerate(jobs, start=1):
        if candidate["eligible"] and verify_answer_runtime(native, tokenizer) != runtime:
            raise RuntimeError("Verified Ollama runtime changed before generation.")
        row = request_result(client, entries[ident], audits[ident], group, candidate, runtime, index)
        results.append(row)
        write_json(output / "results.json", results)
        if row["llm_called"]:
            if verify_answer_runtime(native, tokenizer) != runtime:
                raise RuntimeError("Verified Ollama runtime changed during generation.")
            server_tokens = row["server_input_tokens"]
            if server_tokens is not None and server_tokens != row["local_input_tokens"]:
                raise RuntimeError(f"Server input tokens disagree with local input for {ident}/{group}.")
        if index % 10 == 0 or index == len(jobs):
            print(f"{index}/{len(jobs)} requests recorded", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Generate only after successful preflight.")
    parser.add_argument("--ollama-port", type=int, default=11435)
    args = parser.parse_args()
    if not 1 <= args.ollama_port <= 65535:
        parser.error("Expected a valid local Ollama port.")

    run_id = datetime.now(SEOUL).strftime("%Y%m%d_%H%M%S_%f")
    output = OUTPUT / run_id
    output.mkdir(parents=True)
    url = f"http://127.0.0.1:{args.ollama_port}"
    manifest = {
        "run_id": run_id, "started_at": now(), "status": "preflight",
        "mode": "live" if args.live else "preflight_only", "server_url": url,
        "model": MODEL, "prompt_version": PROMPT, "system_prompt_sha256": sha(get_answer_prompt(PROMPT)),
        "target_context_window": WINDOW, "input_budget": BUDGET, "generation_settings": SETTINGS,
        "dataset": str(DATASET.relative_to(ROOT)), "dataset_sha256": sha(DATASET.read_bytes()),
        "snapshot_manifest": str(SNAPSHOT.relative_to(ROOT)), "snapshot_manifest_sha256": sha(SNAPSHOT.read_bytes()),
        "python": platform.python_version(), "platform": platform.platform(),
        "known_dataset_issues": KNOWN_ISSUES, "runtime": None, "error": None,
    }
    provenance_files = (
        Path(__file__).relative_to(ROOT), Path("scripts/evidence_processing_sources.py"),
        *(Path(f"src/agent/{module}.py") for module in (
            "answer", "answer_benchmark", "answer_context", "evidence_processor", "evidence_validator",
            "semantic_metadata", "rag_semantic_metadata", "deterministic_compute", "context_budget",
        )),
    )
    manifest["implementation_sha256"] = {str(path): sha((ROOT / path).read_bytes()) for path in provenance_files}
    jobs = []
    write_json(output / "run.json", manifest)
    write_json(output / "results.json", [])
    print(f"Run directory: {output.relative_to(ROOT)}", flush=True)
    try:
        entries = read_json(DATASET)
        validate_dataset(entries)
        tokenizer = load_answer_tokenizer()
        manifest["tokenizer"] = {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"}
        manifest.update(verify_archives(entries, tokenizer.tokenizer))
        snapshot = read_json(SNAPSHOT)
        manifest["snapshot_id"] = snapshot["snapshot_id"]
        manifest["reader_sessions"], source_checks = verify_sources(entries, snapshot)
        preflight = [prepare_question(entry, state, audit, tokenizer.tokenizer)
                     for entry, (state, audit) in zip(entries, source_checks, strict=True)]
        jobs = plan_jobs(preflight)
        legacy_ids = {ident for ident, group, candidate in jobs if group == GROUPS[0] and candidate["eligible"]}
        counts = {group: sum(ident in legacy_ids and label == group and candidate["eligible"]
                             for ident, label, candidate in jobs) for group in GROUPS}
        omissions = Counter(reason for item in preflight for reason in item["source_errors"])
        passed = bool(counts["same_evidence"]) and len(legacy_ids) == len(entries)
        write_json(output / "preflight.json", {
            "status": "pass" if passed else "blocked", "question_count": len(entries),
            "source_verified_questions": sum(item["source_verified"] for item in preflight),
            "questions_by_source_issue": omissions, "eligible_by_group": counts,
            "execution_plan": [{"question_id": ident, "evaluation_group": group,
                                "eligible": candidate["eligible"]} for ident, group, candidate in jobs],
            "questions": preflight,
        })
        manifest["preflight"] = {"status": "pass" if passed else "blocked", "eligible_by_group": counts}
        if not passed:
            raise RuntimeError("Preflight found no comparable fixed-evidence pairs or a blocked Legacy Context.")
        print(f"Preflight comparable requests: {counts}", flush=True)
        if args.live:
            by_id = {entry["question_id"]: entry for entry in entries}
            with httpx.Client(base_url=url, timeout=120, trust_env=False) as native, OpenAI(
                base_url=url + "/v1", api_key="ollama", max_retries=0,
                http_client=httpx.Client(timeout=120, trust_env=False),
            ) as client:
                execute_live(native, client, tokenizer, by_id, preflight, jobs, manifest, output)
        manifest["status"] = "completed" if args.live else "preflight_completed"
    except BaseException as exc:
        manifest.update(status="blocked" if manifest["status"] == "preflight" else "interrupted",
                        error=f"{type(exc).__name__}: {exc}")
        if not (output / "preflight.json").exists():
            write_json(output / "preflight.json", {"status": "blocked", "error": manifest["error"]})
        raise
    finally:
        results = read_json(output / "results.json")
        manifest.update(completed_at=now(), result_count=len(results))
        write_json(output / "run.json", manifest)
        write_json(output / "summary.json", {
            "run_id": run_id, "status": manifest["status"],
            "preflight": manifest.get("preflight"), **summarize(jobs, results),
        })


if __name__ == "__main__":
    main()
