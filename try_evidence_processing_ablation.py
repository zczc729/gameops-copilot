"""Project archived Evaluation A evidence into fixed-scope ablations and measure generation."""

import argparse
import platform
import re

from collections import Counter
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal

import httpx
from openai import OpenAI

import try_evidence_processing_benchmark as benchmark

from scripts.evidence_processing_sources import (
    canonical, legacy_evidence, sha, sql_fingerprint, value_types, verify_document,
)
from src.agent.answer import build_answer_messages
from src.agent.answer_context import format_selected_sql_evidence, prepare_answer_context
from src.agent.context_budget import (
    calculate_input_token_budget, load_answer_tokenizer, verify_answer_runtime,
)
from src.agent.deterministic_compute import format_grouped_computation_results
from src.agent.evidence_processor import (
    format_computation_coverage, format_processed_answer_evidence,
    format_rag_completeness_guidance, format_sql_completeness_guidance,
    limit_computation_results, process_answer_evidence,
)
from src.agent.evidence_validator import validate_answer_evidence
from src.agent.prompts.answer import get_answer_prompt
from src.agent.rag_semantic_metadata import format_rag_semantic_metadata
from src.agent.semantic_metadata import format_sql_projection_metadata
from src.rag.document import RAGDocument
from src.sql_tool.sql_executor import SQLExecutionResult


SOURCE = benchmark.OUTPUT / "20261202_161650_259689"
OUTPUT = benchmark.EVAL / "evidence_processing_ablation"
QUESTIONS = {
    "overall_pass_changed": ("008", "015", "021", "023", "034", "035"),
    "computation_applied": ("007", "010", "051", "053"),
    "interpretation_or_calculation_error": ("006", "011", "018", "019", "024", "026", "054"),
    "both_success_control": ("036",),
}
IDS = sorted(f"AG1_{suffix}" for numbers in QUESTIONS.values() for suffix in numbers)
ARCHIVED_GROUPS = {"A": "legacy_baseline", "B": "same_evidence"}
RAW = {"SQL Evidence", "RAG Evidence"}
COMPLETENESS = {"SQL Completeness", "RAG Completeness"}
METADATA = {"SQL Semantic Metadata", "RAG Semantic Metadata"}
COMPUTATION = {"Deterministic Computation", "Derived Computation Coverage"}
SECTIONS = {
    "A": RAW,
    "B": RAW | COMPLETENESS | METADATA | COMPUTATION,
    "C": RAW,
    "D": RAW | COMPLETENESS,
    "E": RAW | COMPLETENESS | METADATA,
    "F": RAW | COMPLETENESS | COMPUTATION,
}
NEW_GROUPS = ("C", "D", "E", "F")
ORDER = ("CDFE", "DECF", "EFDC", "FCED")
HEADER = re.compile(
    r"(?:\A|\n\n)\[(" + "|".join(sorted(SECTIONS["B"])) + r")\]\n"
)
RESTORE_TEXT = {"Decimal": Decimal, "date": date.fromisoformat, "datetime": datetime.fromisoformat}

# Phase 1 added the opt-in Legacy runtime path. These exact revisions retain the
# Full defaults and are still checked against archived Contexts and requests.
PHASE1_FULL_COMPATIBLE_SHA256 = {
    "src/agent/context_budget.py": (
        "73c87fe5a64afc93cfe863589f8e6bdbd48069a7973bf576c4ea7be27ae6a4c7",
        "398e2eb763be85b614ad1ad24a358b4b9281d0e40b3b9ee5e6305ef6325f238d",
    ),
    "src/agent/evidence_validator.py": (
        "da576e73de1547ace53b65d3c32518f379e35b50803bcdde9a3116f5023c8700",
        "1db11dd64c61a9779c775d6b1e06e86bd494a99d6899965996a07a7485674d6b",
    ),
}


# This revision adds Ollama 0.40.21 to the runtime allowlist. The tokenizer,
# input budget and Context preparation are identical to the Phase 1 revision.
OLLAMA_04021_COMPATIBLE_CONTEXT_BUDGET = (
    "73c87fe5a64afc93cfe863589f8e6bdbd48069a7973bf576c4ea7be27ae6a4c7",
    "951e7b8b68b5f6900f0253a466a84429fd3aa47d07bcc7280e022a04a0bd1f62",
)


def matches_evaluation_a_implementation(name, archived_digest):
    current_digest = sha((benchmark.ROOT / name).read_bytes())
    digests = (archived_digest, current_digest)
    return (
        current_digest == archived_digest
        or digests == PHASE1_FULL_COMPATIBLE_SHA256.get(name)
        or (name == "src/agent/context_budget.py" and digests == OLLAMA_04021_COMPATIBLE_CONTEXT_BUDGET)
    )


def require(condition, message):
    if not condition:
        raise ValueError(message)


def restore_cell(value, types):
    if type(value).__name__ in types:
        return value
    if type(value) is str and len(set(types) - {"NoneType"}) == 1:
        kind = next(iter(set(types) - {"NoneType"}))
        if kind in RESTORE_TEXT:
            return RESTORE_TEXT[kind](value)
    raise ValueError(f"Unsupported archived cell type: {types!r}.")


def restore_state(entry, audit, snapshot_docs):
    metadata = entry["metadata"]
    sql_meta = metadata["sql"]
    state = {
        "question": entry["question"], "route": entry["route"], "rag_documents": [],
        "sql_generation_status": sql_meta["generation_status"],
        "sql_execution_status": sql_meta["execution_status"],
    }
    sql = audit["sql"]
    if state["sql_execution_status"] == "success":
        _, payload, _ = legacy_evidence(entry)
        types = sql["python_cell_types"]
        rows = [{key: restore_cell(value, types[key]) for key, value in row.items()} for row in sql["rows"]]
        result = SQLExecutionResult(sql["columns"], rows, sql["executor_truncated"], sql["executed_sql"])
        require(
            sql["verified"] and sql["legacy_prefix_match"] and len(rows) == sql["executor_row_count"]
            and payload["columns"] == result.columns and result.executed_sql == sql_meta["validated_query"]
            and sql_fingerprint(result) == sql["result_sha256"] == sql_meta["result_sha256"]
            and value_types(result.columns, rows) == types,
            "Archived SQL fingerprint, types, or prefix differ.",
        )
        state["sql_result"] = result

    for record, past in zip(metadata["rag"]["documents"], audit["rag"]["documents"], strict=True):
        document = RAGDocument(
            source_type=past["source_type"], source_id=past["source_id"], source_key=past["source_key"],
            title=past["title"], content=past["content"],
            created_at=restore_cell(past["created_at"], [past["python_created_at_type"]]),
            metadata={key: restore_cell(value, [past["python_metadata_types"][key]])
                      for key, value in past["metadata"].items()},
        )
        snapshot = snapshot_docs[document.source_id]
        require(
            past["verified"] and all(past[key] == value for key, value in record.items())
            and past["snapshot_metadata_sha256"] == snapshot["metadata_sha256"]
            and verify_document(document, record, snapshot),
            "Archived RAG document differs from its fingerprint or position.",
        )
        state["rag_documents"].append(document)
    return state


def archived_sections(context):
    matches = list(HEADER.finditer(context))
    require(matches and matches[0].start() == 0, "Context section header is missing.")
    blocks = {}
    ends = [match.start() for match in matches[1:]] + [len(context)]
    for match, end in zip(matches, ends, strict=True):
        name = match[1]
        require(name not in blocks, f"Ambiguous Context section: {name}.")
        start = match.start(1) - 1
        blocks[name] = context[start:end]
    return blocks


def render_sections(evidence):
    sql = evidence.prepared.sql_evidence
    rag = evidence.prepared.rag_evidence
    blocks = {
        "SQL Evidence": sql.context,
        "SQL Completeness": "",
        "SQL Semantic Metadata": format_sql_projection_metadata(evidence.sql_metadata, compact=True),
        "Deterministic Computation": format_grouped_computation_results(evidence.grouped_computations),
        "Derived Computation Coverage": format_computation_coverage(evidence),
        "RAG Evidence": rag.context,
        "RAG Completeness": "",
        "RAG Semantic Metadata": format_rag_semantic_metadata(evidence.rag_metadata, compact=True),
    }
    if sql.status == "success":
        blocks["SQL Evidence"] = format_selected_sql_evidence(sql.query, sql.payload, compact=True)
        blocks["SQL Completeness"] = "[SQL Completeness]\n" + format_sql_completeness_guidance(
            evidence.sql_completeness
        )
    if rag.status == "success":
        blocks["RAG Completeness"] = "[RAG Completeness]\n" + format_rag_completeness_guidance(
            evidence.rag_completeness
        )
    return {name: block for name, block in blocks.items() if block}


def request_key(entry, context):
    # Compare the complete API payload before using the digest as an audit identifier.
    return canonical({
        "model": benchmark.MODEL, "messages": build_answer_messages(entry["question"], context, benchmark.PROMPT),
        **benchmark.SETTINGS,
    })


def describe_context(entry, group, context, blocks, tokenizer):
    included = list(blocks)
    tokens = benchmark.input_tokens(tokenizer, entry["question"], context)
    require(tokens <= benchmark.BUDGET, f"{group} exceeds the fixed input budget.")
    return {
        "context": context,
        "context_sha256": sha(context),
        "included_components": included,
        "excluded_components": sorted(SECTIONS["B"] - SECTIONS[group]),
        "unavailable_components": sorted(SECTIONS[group] - set(included)),
        "section_sha256": {name: sha(value) for name, value in blocks.items()},
        "local_input_tokens": tokens,
        "request_sha256": sha(request_key(entry, context)),
    }


def prepare_question(entry, audit, archived, snapshot_docs, tokenizer):
    legacy, full = archived["A"], archived["B"]
    archived_full = audit["candidates"]["same_evidence"]
    require(audit["source_verified"] and not audit["source_errors"], "Source audit did not pass.")
    require(
        legacy["context"] == entry["context"]
        and sha(entry["context"]) == audit["legacy_context_sha256"]
        and archived_full["eligible"] and archived_full["validation"]["valid"]
        and full["context"] == archived_full["context"]
        and legacy["included_counts"] == full["included_counts"] == audit["legacy_counts"]
        and legacy["original_counts"] == full["original_counts"] == audit["original_counts"],
        "Evaluation A paired records disagree.",
    )
    state = restore_state(entry, audit, snapshot_docs)
    counts = audit["legacy_counts"]
    prepared = prepare_answer_context(state, counts["sql_rows"], counts["rag_documents"])
    document_ids = [doc.source_id for doc in prepared.rag_evidence.documents]
    require(
        prepared.context == legacy["context"]
        and document_ids == full["included_document_ids"] == legacy["included_document_ids"]
        and prepared.sql_evidence.status == archived_full["sql_status"]
        and prepared.rag_evidence.status == archived_full["rag_status"],
        "Restored original evidence is not the fixed Legacy prefix.",
    )
    original = process_answer_evidence(prepared)
    evidence = limit_computation_results(original, archived_full["computations_included"])
    full_context = format_processed_answer_evidence(evidence)
    validation = validate_answer_evidence(
        state, evidence, full_context, tokenizer, benchmark.BUDGET, benchmark.PROMPT,
    )
    require(validation.valid, f"Production Validator rejected the original evidence: {validation.errors}")
    require(
        full_context == full["context"]
        and benchmark.computation_count(original) == archived_full["computations_available"]
        and benchmark.computation_count(evidence) == archived_full["computations_included"]
        and evidence.omitted_computation_count == archived_full["computations_omitted_in_b_context"],
        "Rebuilt Full Context or computation coverage differs from Evaluation A.",
    )

    blocks = render_sections(evidence)
    reference = archived_sections(full["context"])
    require(list(blocks.items()) == list(reference.items()), "Rendered Full sections differ from the archive.")
    variants = {}
    for group in SECTIONS:
        if group in ARCHIVED_GROUPS:
            context = archived[group]["context"]
            selected = archived_sections(context)
        else:
            selected = {name: block for name, block in blocks.items() if name in SECTIONS[group]}
            context = "\n\n".join(selected.values())
            projected = {name: block for name, block in reference.items() if name in SECTIONS[group]}
            require(
                context == "\n\n".join(projected.values()) and list(selected.items()) == list(projected.items())
                and {name: block for name, block in selected.items() if name in RAW}
                == {name: block for name, block in reference.items() if name in RAW},
                f"{group} differs from the archived evidence or allowed sections.",
            )
        variants[group] = describe_context(entry, group, context, selected, tokenizer)
        if group in ARCHIVED_GROUPS:
            row = archived[group]
            require(
                row["llm_called"] and row["local_input_tokens"] == row["server_input_tokens"]
                == variants[group]["local_input_tokens"],
                f"{group} archived input token counts differ.",
            )

    owners = {}
    for group in NEW_GROUPS:
        key = request_key(entry, variants[group]["context"])
        variants[group]["generation_source_group"] = owners.setdefault(key, group)
    return {
        "question_id": entry["question_id"],
        "source_counts": audit["original_counts"],
        "included_counts": counts,
        "included_document_ids": document_ids,
        "sql_status": prepared.sql_evidence.status,
        "rag_status": prepared.rag_evidence.status,
        "sql_executor_truncated": audit["legacy_executor_truncated"],
        "evidence_context_truncated": audit["legacy_context_truncated"],
        "sql_result_sha256": audit["sql"].get("result_sha256"),
        "rag_document_sha256": [record["content_sha256"] for record in audit["rag"]["documents"]],
        "computations_available": benchmark.computation_count(original),
        "computations_in_B_and_F": benchmark.computation_count(evidence),
        "computations_omitted_in_B_and_F": evidence.omitted_computation_count,
        "production_validation": asdict(validation),
        "context_projection_verified": True,
        "variants": variants,
    }


def plan_preflight(manifest, tokenizer):
    source_run = benchmark.read_json(SOURCE / "run.json")
    archive = benchmark.read_json(SOURCE / "preflight.json")
    snapshot = benchmark.read_json(benchmark.SNAPSHOT)
    source_results = benchmark.read_json(SOURCE / "results.json")
    require(source_run["status"] == "completed" and archive["status"] == "pass", "Evaluation A is incomplete.")
    for key in ("model", "prompt_version", "system_prompt_sha256", "target_context_window", "input_budget",
                "generation_settings", "dataset_sha256", "snapshot_manifest_sha256", "python", "platform",
                "tokenizer", "server_url"):
        require(manifest[key] == source_run[key], f"Evaluation A control differs: {key}.")
    for name, digest in source_run["implementation_sha256"].items():
        require(matches_evaluation_a_implementation(name, digest), f"Evaluation A code differs: {name}.")

    entries = {row["question_id"]: row for row in benchmark.read_json(benchmark.DATASET)}
    audits = {row["question_id"]: row for row in archive["questions"]}
    snapshot_docs = {row["document_id"]: row for row in snapshot["rag"]["documents"]}
    archived = {ident: {} for ident in IDS}
    groups = {name: group for group, name in ARCHIVED_GROUPS.items()}
    for row in source_results:
        ident, name = row["question_id"], row["evaluation_group"]
        if ident in archived and name in groups:
            group = groups[name]
            require(group not in archived[ident], f"Duplicate archived record: {ident}/{group}.")
            require(
                row["question"] == entries[ident]["question"] and row["model_digest"] == tokenizer.model_digest
                and all(row[key] == manifest[key] for key in
                        ("model", "prompt_version", "system_prompt_sha256", "generation_settings", "input_budget")),
                f"Archived request controls differ: {ident}/{group}.",
            )
            archived[ident][group] = row

    questions = {}
    jobs = []
    for index, ident in enumerate(IDS):
        try:
            question = prepare_question(entries[ident], audits[ident], archived[ident], snapshot_docs, tokenizer.tokenizer)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{ident}: {exc}") from exc
        questions[ident] = question
        variants = question["variants"]
        jobs.extend((ident, group) for group in ORDER[index % len(ORDER)]
                    if variants[group]["generation_source_group"] == group)

    preflight = {
        "status": "pass", "question_count": len(questions),
        "conditions_by_group": {group: len(questions) for group in SECTIONS},
        "production_validator_pass_count": len(questions),
        "projection_pass_count": len(questions) * len(NEW_GROUPS),
        "expected_new_model_calls": len(jobs),
        "expected_duplicate_reuses": len(questions) * len(NEW_GROUPS) - len(jobs),
        "expected_runtime": source_run["runtime"],
        "execution_plan": [{"question_id": ident, "group": group} for ident, group in jobs],
        "questions": questions,
    }
    return preflight, jobs, entries, archived


def result_row(question, group, generation, source, called=False):
    variant = question["variants"][group]
    local = variant["local_input_tokens"]
    server = generation["server_input_tokens"]
    return {
        "question_id": question["question_id"], "group": group,
        **variant,
        "original_counts": question["source_counts"],
        "included_counts": question["included_counts"],
        "included_document_ids": question["included_document_ids"],
        "sql_status": question["sql_status"], "rag_status": question["rag_status"],
        "sql_executor_truncated": question["sql_executor_truncated"],
        "evidence_context_truncated": question["evidence_context_truncated"],
        "computed_values_included": question["computations_in_B_and_F"] if group in ("B", "F") else 0,
        "computed_values_omitted_for_budget": (
            question["computations_omitted_in_B_and_F"] if group in ("B", "F") else None
        ),
        **generation,
        "local_server_input_tokens_match": local == server if server is not None else None,
        "llm_called_this_run": source["kind"] == "new_model_call" and called,
        "generation_source": source,
    }


def archive_rows(questions, archived):
    rows = []
    for ident, question in questions.items():
        for group in ARCHIVED_GROUPS:
            past = archived[ident][group]
            generation = {key: past[key] for key in (
                "server_input_tokens", "output_tokens", "finish_reason", "raw_answer", "generated_answer",
                "generation_success", "error", "answer_generation_ms",
            )}
            rows.append(result_row(question, group, generation, {
                "kind": "evaluation_a_archive", "question_id": ident, "group": past["evaluation_group"],
                "run_id": SOURCE.name, "execution_order": past["execution_order"],
            }))
    return rows


def execute_live(native, client, tokenizer, preflight, jobs, entries, manifest, output, results):
    load = native.post("/api/chat", json={
        "model": benchmark.MODEL, "messages": [], "stream": False, "keep_alive": "10m",
    })
    load.raise_for_status()
    body = load.json()
    require(body.get("done") is True and body.get("done_reason") == "load"
            and body.get("message", {}).get("content") == "" and not body.get("eval_count", 0)
            and not body.get("prompt_eval_count", 0), "Ollama did not confirm a load-only request.")
    manifest["load_only"] = {"done_reason": body["done_reason"], "generation_count": 0}

    expected = preflight["expected_runtime"]

    def check_runtime():
        observed = asdict(verify_answer_runtime(native, tokenizer))
        require(observed == expected and calculate_input_token_budget(observed["context_window"]) == benchmark.BUDGET,
                f"Evaluation A runtime differs: {observed!r}.")
        return observed

    manifest["runtime"] = check_runtime()
    manifest["status"] = "running"
    benchmark.write_json(output / "run.json", manifest)
    questions = preflight["questions"]
    for index, (ident, group) in enumerate(jobs, start=1):
        if index > 1:
            check_runtime()
        question = questions[ident]
        variants = question["variants"]
        result, called, telemetry = benchmark.capture_generation(client, entries[ident], variants[group]["context"])
        generation = {
            **telemetry, "generated_answer": result["generated_answer"], "error": result["error"],
            "generation_success": called and result["error"] is None,
            "answer_generation_ms": result["latency_ms"],
        }
        for target in NEW_GROUPS:
            if variants[target]["generation_source_group"] == group:
                results.append(result_row(question, target, generation, {
                    "kind": "new_model_call" if target == group else "identical_request_reuse",
                    "question_id": ident, "group": group, "run_id": manifest["run_id"], "execution_order": index,
                }, called=called))
        benchmark.write_json(output / "results.json", results)
        check_runtime()
        require(called, f"Generation did not reach Ollama for {ident}/{group}: {result['error']}")
        require(telemetry["server_input_tokens"] in (None, variants[group]["local_input_tokens"]),
                f"Local/server input token mismatch for {ident}/{group}.")
        if index % 5 == 0 or index == len(jobs):
            print(f"{index}/{len(jobs)} model calls recorded", flush=True)


def summarize(manifest, results):
    groups = {}
    for group in SECTIONS:
        rows = [row for row in results if row["group"] == group]
        n = len(rows)
        successes = sum(row["generation_success"] for row in rows)
        groups[group] = {
            "planned": len(IDS), "recorded": n,
            "archived_results": sum(row["generation_source"]["kind"] == "evaluation_a_archive" for row in rows),
            "identical_request_reuses": sum(row["generation_source"]["kind"] == "identical_request_reuse" for row in rows),
            "new_model_calls": sum(row["llm_called_this_run"] for row in rows),
            "generation_success_count": successes, "generation_success_rate": successes / n if n else None,
            "finish_reasons": Counter(row["finish_reason"] or "unavailable" for row in rows),
            "local_server_input_token_matches": sum(row["local_server_input_tokens_match"] is True for row in rows),
            "local_server_input_token_mismatches": sum(row["local_server_input_tokens_match"] is False for row in rows),
            "server_input_token_counts_missing": sum(row["server_input_tokens"] is None for row in rows),
            "statistics": {key: benchmark.distribution(row[key] for row in rows) for key in (
                "local_input_tokens", "server_input_tokens", "output_tokens", "answer_generation_ms",
            )},
            "token_totals": {key: sum(row[key] for row in rows if row[key] is not None) for key in (
                "local_input_tokens", "server_input_tokens", "output_tokens",
            )},
        }
    calls = [row for row in results if row["llm_called_this_run"]]
    return {
        "run_id": manifest["run_id"], "status": manifest["status"],
        "preflight": manifest.get("preflight"),
        "planned_new_conditions": len(IDS) * len(NEW_GROUPS),
        "recorded_new_conditions": sum(groups[group]["recorded"] for group in NEW_GROUPS),
        "new_model_calls": len(calls),
        "new_model_call_success_count": sum(row["generation_success"] for row in calls),
        "new_model_call_local_server_input_token_matches": sum(
            row["local_server_input_tokens_match"] is True for row in calls
        ),
        "new_model_call_token_totals": {key: sum(row[key] for row in calls if row[key] is not None) for key in (
            "local_input_tokens", "server_input_tokens", "output_tokens",
        )},
        "total_generation_failures": sum(not row["generation_success"] for row in results),
        "groups": groups,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Generate only after successful preflight.")
    args = parser.parse_args()
    run_id = datetime.now(benchmark.SEOUL).strftime("%Y%m%d_%H%M%S_%f")
    output = OUTPUT / run_id
    output.mkdir(parents=True)
    manifest = {
        "run_id": run_id, "started_at": benchmark.now(), "status": "preflight",
        "mode": "live" if args.live else "preflight_only", "server_url": "http://127.0.0.1:11435",
        "model": benchmark.MODEL, "prompt_version": benchmark.PROMPT,
        "system_prompt_sha256": sha(get_answer_prompt(benchmark.PROMPT)),
        "target_context_window": benchmark.WINDOW, "input_budget": benchmark.BUDGET,
        "generation_settings": benchmark.SETTINGS,
        "python": platform.python_version(), "platform": platform.platform(),
        "evaluation_a_path": str(SOURCE.relative_to(benchmark.ROOT)),
        "sample": {reason: [f"AG1_{suffix}" for suffix in suffixes] for reason, suffixes in QUESTIONS.items()},
        "deduplication_scope": "exact_full_api_request_within_each_question_between_C_through_F",
        "runtime": None, "error": None,
    }
    results = []
    benchmark.write_json(output / "run.json", manifest)
    benchmark.write_json(output / "results.json", results)
    print(f"Run directory: {output.relative_to(benchmark.ROOT)}", flush=True)
    try:
        manifest.update(
            dataset_sha256=sha(benchmark.DATASET.read_bytes()),
            snapshot_manifest_sha256=sha(benchmark.SNAPSHOT.read_bytes()),
            runner_sha256=sha((benchmark.ROOT / "try_evidence_processing_ablation.py").read_bytes()),
            evaluation_a_sha256={name: sha((SOURCE / name).read_bytes())
                                 for name in ("run.json", "preflight.json", "results.json")},
        )
        tokenizer = load_answer_tokenizer()
        manifest["tokenizer"] = {key: val for key, val in vars(tokenizer).items() if key != "tokenizer"}
        preflight, jobs, entries, archived = plan_preflight(manifest, tokenizer)
        manifest["preflight"] = {key: preflight[key] for key in (
            "status", "question_count", "production_validator_pass_count", "projection_pass_count",
            "expected_new_model_calls", "expected_duplicate_reuses",
        )}
        benchmark.write_json(output / "preflight.json", preflight)
        results = archive_rows(preflight["questions"], archived)
        benchmark.write_json(output / "results.json", results)
        print(f"Preflight passed: {len(IDS)} questions, {len(jobs)} model calls planned", flush=True)
        if args.live:
            with httpx.Client(base_url=manifest["server_url"], timeout=120, trust_env=False) as native, OpenAI(
                base_url=manifest["server_url"] + "/v1", api_key="ollama", max_retries=0,
                http_client=httpx.Client(timeout=120, trust_env=False),
            ) as client:
                execute_live(native, client, tokenizer, preflight, jobs, entries, manifest, output, results)
            require(len(results) == len(IDS) * len(SECTIONS), "Some ablation conditions were not recorded.")
        manifest["status"] = "completed" if args.live else "preflight_completed"
    except BaseException as exc:
        manifest["status"] = "interrupted" if manifest["status"] == "running" else "blocked"
        manifest["error"] = f"{type(exc).__name__}: {exc}"
        if not (output / "preflight.json").exists():
            benchmark.write_json(output / "preflight.json", {"status": "blocked", "error": manifest["error"]})
        raise
    finally:
        manifest["completed_at"] = benchmark.now()
        manifest["result_count"] = len(results)
        benchmark.write_json(output / "run.json", manifest)
        benchmark.write_json(output / "summary.json", summarize(manifest, results))


if __name__ == "__main__":
    main()
