"""Compare the archived A/B and ablation D/F Contexts on the same 53 questions."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import httpx
from openai import OpenAI

import try_evidence_processing_ablation as ablation
import try_evidence_processing_benchmark as benchmark

from scripts.evidence_processing_sources import sha
from src.agent.context_budget import calculate_input_token_budget, load_answer_tokenizer, verify_answer_runtime
from src.agent.prompts.answer import get_answer_prompt


A = ablation.SOURCE
ABLATION = ablation.OUTPUT / "20261202_190446_399722"
OUTPUT = benchmark.EVAL / "evidence_processing_final_comparison"
GROUPS = ("A", "B", "D", "F")
PAIRS = ("AD", "AF", "BD", "BF", "DF")
CONTROLS = tuple(f"AG1_{i:03}" for i in range(41, 48))
CORE_FILES = ("run.json", "preflight.json", "results.json", "summary.json")
REVIEW_FILES = ("scored_results.json", "paired_summary.json", "semantic_summary.json")
# The Phase 1 runner update only recognizes the exact Full-compatible source
# revisions. The archived request and evidence checks below still apply.
PHASE1_ABLATION_RUNNER_SHA256 = (
    "c2d649e577e01399378c063d4f02634133bc09bf6459d492b8f555183b0a5ca7",
    "e99b03c1c093ee7b985388af0c8afeab150301730e4feee820b4f59bf2368106",
)
SETUP = (
    "model", "prompt_version", "system_prompt_sha256", "target_context_window", "input_budget",
    "generation_settings", "dataset_sha256", "snapshot_manifest_sha256", "python",
    "platform", "tokenizer", "server_url",
)
GENERATION = (
    "server_input_tokens", "output_tokens", "finish_reason", "raw_answer", "generated_answer",
    "generation_success", "error", "answer_generation_ms",
)
CONTRACT = (
    "question", "category", "route", "answerability", "expected_answer", "required_facts",
    "required_citations", "required_limitations", "forbidden_claims", "evaluation_tags",
)
require = ablation.require
read_json = benchmark.read_json
write_json = benchmark.write_json


def file_hash(path):
    return sha(path.read_bytes())


def index_rows(rows, group_field):
    indexed = {(row["question_id"], row[group_field]): row for row in rows}
    require(len(indexed) == len(rows), f"Duplicate rows for {group_field}.")
    return indexed


def verify_reviews(root, a_rows, ablation_rows):
    # The project review workspace has the separate, authoritative review artifacts.
    format_run = benchmark.FORMAT_RUN
    format_rows = index_rows(read_json(format_run / "results.json"), "context_format")
    format_scored = read_json(format_run / "scored_results.json")
    require(format_scored["run_id"] == read_json(format_run / "run.json")["run_id"] == format_run.name
            and index_rows(format_scored["results"], "context_format").keys() == format_rows.keys(),
            "Unexpected Answer Context Format review source.")
    for row in format_scored["results"]:
        raw = format_rows[row["question_id"], row["context_format"]]
        require(row["answer_sha256"] == sha(raw["answer"]) and row["context_sha256"] == sha(raw["context"]),
                "Answer Context Format review differs from its source response.")

    evidence_a_path = root / A.parent.relative_to(benchmark.ROOT) / f"{A.name}_review"
    ablation_path = root / ABLATION.parent.relative_to(benchmark.ROOT) / f"{ABLATION.name}_review"
    evidence_review = read_json(evidence_a_path / "scored_results.json")
    evidence_review_rows = index_rows(evidence_review["results"], "evaluation_group")
    require(evidence_review["run_id"] == A.name and len(a_rows) == len(evidence_review_rows) == 116,
            "Evaluation A review run ID or row count differs.")
    for index, row in enumerate(a_rows):
        scored = evidence_review_rows[row["question_id"], row["evaluation_group"]]
        keys = ("context", "raw_answer", "execution_order", "server_input_tokens", "output_tokens",
                "finish_reason", "error", "generation_success", "answer_generation_ms")
        require(scored["source_result_index"] == index and all(scored[key] == row[key] for key in keys)
                and scored["context_sha256"] == sha(row["context"]),
                f"Evaluation A review does not match source row {index}.")

    ablation_review = read_json(ablation_path / "scored_results.json")
    ablation_review_rows = index_rows(ablation_review["results"], "group")
    require(ablation_review["provenance"]["review_run_id"] == ABLATION.name
            and ablation_review["provenance"]["evaluation_a_run_id"] == A.name
            and len(ablation_rows) == len(ablation_review_rows) == 108,
            "Ablation review run IDs or row count differ.")
    for key, row in ablation_rows.items():
        scored = ablation_review_rows[key]
        require(all(scored[name] == value for name, value in row.items()),
                f"Ablation review does not match source row {key}.")

    for name in CORE_FILES:
        require(evidence_review["source_sha256"][str((A / name).relative_to(benchmark.ROOT))]
                == file_hash(A / name)
                and ablation_review["provenance"]["ablation_source_sha256"][name] == file_hash(ABLATION / name),
                f"Review source file hash differs: {name}.")

    audit = {"verified": {}, "excluded_local_files": [], "format_source_responses_matched": len(format_rows),
             "semantic_scores_generated": False, "semantic_scores_copied_to_results": False}
    for source, path, response_count in ((A, evidence_a_path, len(a_rows)),
                                         (ABLATION, ablation_path, len(ablation_rows))):
        audit["verified"][source.name] = {
            "directory": str(path), "raw_responses_matched": response_count,
            "sha256": {name: file_hash(path / name) for name in REVIEW_FILES},
        }
        for name in REVIEW_FILES[1:]:
            summary = read_json(path / name)
            require(summary.get("run_id", summary.get("provenance", {}).get("review_run_id")) == source.name,
                    f"Incorrect run ID for {path / name}.")
        wrong_scored = source / "scored_results.json"
        if wrong_scored.exists():
            require(file_hash(wrong_scored) == file_hash(format_run / wrong_scored.name),
                    f"Unexpected contents in {wrong_scored}.")
            audit["excluded_local_files"].append({
                "path": str(wrong_scored.relative_to(benchmark.ROOT)), "actual_run_id": format_run.name,
                "sha256": file_hash(wrong_scored),
            })
    for name in REVIEW_FILES[1:]:
        path = ABLATION / name
        if path.exists():
            summary = read_json(path)
            require(summary["run_id"] == A.name and file_hash(path) == file_hash(evidence_a_path / name),
                    f"Unexpected contents in {path}.")
            audit["excluded_local_files"].append({
                "path": str(path.relative_to(benchmark.ROOT)), "actual_run_id": A.name,
                "sha256": file_hash(path),
            })
    return audit


def prepare(manifest, tokenizer, review_root):
    a_run, old_run = (read_json(folder / "run.json") for folder in (A, ABLATION))
    a_pre, old_pre = (read_json(folder / "preflight.json") for folder in (A, ABLATION))
    for folder, run, preflight in ((A, a_run, a_pre), (ABLATION, old_run, old_pre)):
        require(run["run_id"] == folder.name and run["status"] == "completed"
                and preflight["status"] == "pass" and read_json(folder / "summary.json").get("run_id", folder.name)
                == folder.name and all(manifest[key] == run[key] for key in SETUP),
                f"Archived setup differs: {folder.name}.")
    archived_runner = old_run["runner_sha256"]
    current_runner = file_hash(Path(ablation.__file__))
    require(a_run["runtime"] == old_run["runtime"] == old_pre["expected_runtime"]
            and a_run["runtime"]["model_digest"] == tokenizer.model_digest
            and old_run["evaluation_a_path"] == str(A.relative_to(benchmark.ROOT))
            and (archived_runner == current_runner
                 or (archived_runner, current_runner) == PHASE1_ABLATION_RUNNER_SHA256)
            and all(file_hash(A / name) == digest for name, digest in old_run["evaluation_a_sha256"].items()),
            "Archived runtime or Evaluation A lineage differs.")
    for name, digest in a_run["implementation_sha256"].items():
        require(ablation.matches_evaluation_a_implementation(name, digest),
                f"Evaluation A implementation differs: {name}.")

    raw_a = read_json(A / "results.json")
    a_index = index_rows(raw_a, "evaluation_group")
    old_rows = index_rows(read_json(ABLATION / "results.json"), "group")
    audits = {row["question_id"]: row for row in a_pre["questions"]}
    entries = {row["question_id"]: row for row in read_json(benchmark.DATASET)}
    snapshot_docs = {row["document_id"]: row for row in read_json(benchmark.SNAPSHOT)["rag"]["documents"]}
    ids = sorted(ident for ident, group in a_index if group == ablation.ARCHIVED_GROUPS["B"])
    diagnostic = set(old_pre["questions"])
    require(len(ids) == 53 and set(ids) == {
        ident for ident, audit in audits.items() if audit["candidates"]["same_evidence"]["eligible"]
    } and diagnostic == set(ablation.IDS) <= set(ids) and len(diagnostic) == 18
        and {ident for ident, group in old_rows if group in ("D", "F")} == diagnostic,
        "Evaluation A or Ablation question membership differs.")
    review = verify_reviews(review_root, raw_a, old_rows)
    questions, rows, jobs = {}, [], []
    for ident in ids:
        entry = entries[ident]
        archived = {group: a_index[ident, name] for group, name in ablation.ARCHIVED_GROUPS.items()}
        for group, row in archived.items():
            require(row["model_digest"] == tokenizer.model_digest
                    and all(row[key] == manifest[key] for key in (
                        "model", "prompt_version", "system_prompt_sha256", "generation_settings", "input_budget"))
                    and all(row[key] == entry[key] for key in CONTRACT)
                    and row["context"] == audits[ident]["candidates"][ablation.ARCHIVED_GROUPS[group]]["context"],
                    f"Archived request or evaluation contract differs: {ident}/{group}.")
        question = ablation.prepare_question(entry, audits[ident], archived, snapshot_docs, tokenizer.tokenizer)
        variants = question["variants"]
        d_key, f_key = (ablation.request_key(entry, variants[group]["context"]) for group in ("D", "F"))
        same_request = d_key == f_key
        added_sections = set(variants["F"]["included_components"]) - set(variants["D"]["included_components"])
        require(same_request == (not added_sections) and added_sections <= ablation.COMPUTATION,
                f"D/F differ outside the allowed computation sections: {ident}.")
        if ident in diagnostic:
            old_question = old_pre["questions"][ident]
            require(all(question[key] == old_question[key] for key in question if key != "variants"),
                    f"Ablation preflight evidence differs: {ident}.")
            for group in GROUPS:
                previous = old_rows[ident, group]
                require(variants[group] == old_question["variants"][group]
                        and all(previous[key] == val for key, val in variants[group].items()),
                        f"Ablation Context, token count, or request differs: {ident}/{group}.")
                source = previous["generation_source"]
                if group in ("D", "F"):
                    owner = old_rows[ident, source["group"]]
                    require(source["run_id"] == ABLATION.name and source["question_id"] == ident
                            and owner["llm_called_this_run"]
                            and owner["generation_source"]["execution_order"] == source["execution_order"]
                            and owner["request_sha256"] == previous["request_sha256"]
                            and owner["context"] == previous["context"]
                            and all(owner[key] == previous[key] for key in GENERATION)
                            and previous["local_server_input_tokens_match"] is True,
                            f"Ablation generation provenance differs: {ident}/{group}.")
                    rows.append(ablation.result_row(question, group, {key: previous[key] for key in GENERATION}, {
                        **source, "kind": "ablation_archive", "original_kind": source["kind"],
                        "archived_condition_group": group,
                    }))
        else:
            jobs.append({"question_id": ident, "group": "D", "conditions": ["D", "F"] if same_request else ["D"]})
            if not same_request:
                jobs.append({"question_id": ident, "group": "F", "conditions": ["F"]})

        rows.extend(ablation.archive_rows({ident: question}, {ident: archived}))
        # Drop the original C–F scheduling metadata. The final comparison has its own call plan.
        question["variants"] = {group: {key: val for key, val in variants[group].items()
                                        if key != "generation_source_group"} for group in GROUPS}
        question.update(subset="diagnostic_18" if ident in diagnostic else "additional_35",
                        df_same_request=same_request, f_added_sections=sorted(added_sections),
                        evaluation_contract={key: entry[key] for key in CONTRACT})
        questions[ident] = question

    require([ident for ident in ids if questions[ident]["variants"]["A"]["context"]
             == questions[ident]["variants"]["B"]["context"]] == list(CONTROLS),
            "Evaluation A identical Context controls differ.")
    require(all(
        len({questions[ident]["variants"][group]["request_sha256"] for group in GROUPS}) == 1
        and a_index[ident, ablation.ARCHIVED_GROUPS["A"]]["raw_answer"]
        == a_index[ident, ablation.ARCHIVED_GROUPS["B"]]["raw_answer"] for ident in CONTROLS
    ), "A/B identical Context controls did not carry over to D/F.")
    computed = [{
        "question_id": ident, "available": question["computations_available"],
        "included": question["computations_in_B_and_F"], "omitted": question["computations_omitted_in_B_and_F"],
        "subset": question["subset"],
    } for ident, question in questions.items() if question["computations_available"]]
    preflight = {
        "status": "pass", "question_count": len(ids), "production_validator_pass_count": len(ids),
        "d_f_projection_pass_count": 2 * len(ids), "ablation_df_context_and_request_matches": 2 * len(diagnostic),
        "ablation_all_group_context_and_request_matches": len(GROUPS) * len(diagnostic),
        "question_subsets": {
            "all_53": ids, "diagnostic_18": sorted(diagnostic), "additional_35": sorted(set(ids) - diagnostic),
        },
        "expected_runtime": a_run["runtime"], "input_budget_exceeded_count": 0,
        "max_context_input_tokens": {group: max(q["variants"][group]["local_input_tokens"] for q in questions.values())
                                     for group in GROUPS},
        "evaluation_a_known_contract_issues": a_run["known_dataset_issues"],
        "identical_context_controls": list(CONTROLS),
        "evaluation_a_excluded_ids": sorted(set(entries) - set(ids)),
        "semantic_source_audit": review, "computation_cases": computed,
        "df_identical_request_question_ids": [ident for ident, q in questions.items() if q["df_same_request"]],
        "df_distinct_request_question_ids": [ident for ident, q in questions.items() if not q["df_same_request"]],
        "expected_archive_rows": len(rows), "expected_new_model_calls": len(jobs),
        "expected_identical_request_reuses": sum(len(job["conditions"]) - 1 for job in jobs),
        "execution_plan": jobs, "questions": questions,
    }
    return preflight, entries, rows


def save_rows(path, rows, preflight):
    for row in rows:
        row.pop("generation_source_group", None)
        question = preflight["questions"][row["question_id"]]
        row["subset"] = question["subset"]
        row["df_same_request"] = question["df_same_request"]
        row["evidence_validation"] = {
            "original_processed_answer_evidence": question["production_validation"],
            "fixed_scope_comparison_verified": question["context_projection_verified"],
        }
        row["latency_measured_in_run_id"] = row["generation_source"]["run_id"]
        row["raw_answer_sha256"] = sha(row["raw_answer"]) if row["raw_answer"] is not None else None
    write_json(path, sorted(rows, key=lambda row: (row["question_id"], row["group"])))


def execute(manifest, output, preflight, entries, rows, tokenizer):
    server_url = manifest["server_url"]
    with httpx.Client(base_url=server_url, timeout=120, trust_env=False) as native, OpenAI(
        base_url=server_url + "/v1", api_key="ollama", max_retries=0,
        http_client=httpx.Client(timeout=120, trust_env=False),
    ) as client:
        load = native.post("/api/chat", json={
            "model": benchmark.MODEL, "messages": [], "stream": False, "keep_alive": "10m",
        })
        load.raise_for_status()
        body = load.json()
        require(body.get("done") is True and body.get("done_reason") == "load"
                and body.get("message", {}).get("content") == "" and not body.get("eval_count", 0)
                and not body.get("prompt_eval_count", 0), "Ollama did not confirm a load-only request.")
        manifest["load_only"] = {"done_reason": "load", "generation_count": 0}

        def check_runtime():
            observed = asdict(verify_answer_runtime(native, tokenizer))
            require(observed == preflight["expected_runtime"]
                    and calculate_input_token_budget(observed["context_window"]) == benchmark.BUDGET,
                    f"Live runtime differs from the archived runtime: {observed!r}.")
            return observed

        manifest["runtime"] = check_runtime()
        manifest["runtime_preflight"] = "pass"
        manifest["status"] = "running"
        write_json(output / "run.json", manifest)
        jobs = preflight["execution_plan"]
        for position, job in enumerate(jobs, start=1):
            ident, group = job["question_id"], job["group"]
            question = preflight["questions"][ident]
            variant = question["variants"][group]
            if position > 1:
                check_runtime()
            result, called, generation = benchmark.capture_generation(client, entries[ident], variant["context"])
            generation.update(generated_answer=result["generated_answer"], error=result["error"],
                              generation_success=called and result["error"] is None,
                              answer_generation_ms=result["latency_ms"])
            for target in job["conditions"]:
                source = {
                    "kind": "new_model_call" if target == group else "identical_request_reuse",
                    "run_id": manifest["run_id"], "question_id": ident, "group": group, "execution_order": position,
                }
                rows.append(ablation.result_row(question, target, generation, source, called=called))
            save_rows(output / "results.json", rows, preflight)
            check_runtime()
            require(called, f"Generation did not reach Ollama for {ident}/{group}: {result['error']}")
            require(generation["server_input_tokens"] in (None, variant["local_input_tokens"]),
                    f"Local/server input token mismatch for {ident}/{group}.")
            if position == 1 or position % 5 == 0 or position == len(jobs):
                print(f"{position}/{len(jobs)} model calls recorded", flush=True)


def group_stats(rows):
    n = len(rows)
    successes = sum(row["generation_success"] for row in rows)
    return {
        "recorded": n, "generation_success_count": successes,
        "generation_success_rate": successes / n if n else None,
        "row_sources": Counter(row["generation_source"]["kind"] for row in rows),
        "finish_reasons": Counter(row["finish_reason"] or "unavailable" for row in rows),
        "statistics": {key: benchmark.distribution(row[key] for row in rows) for key in (
            "server_input_tokens", "output_tokens", "answer_generation_ms",
        )},
        "generation_ms_by_measured_run": {
            run_id: benchmark.distribution(row["answer_generation_ms"] for row in rows
                                          if row["latency_measured_in_run_id"] == run_id)
            for run_id in sorted({row["latency_measured_in_run_id"] for row in rows})
        },
    }


def summarize(manifest, preflight, rows):
    indexed = index_rows(rows, "group")
    calls = [row for row in rows if row["llm_called_this_run"]]
    subsets = preflight.get("question_subsets", {})
    pairs = {}
    for left, right in PAIRS:
        pairs[f"{left}_vs_{right}"] = {
            subset: {
                "recorded_question_ids": [ident for ident in ids if (ident, left) in indexed and (ident, right) in indexed],
                "identical_request_question_ids": [
                    ident for ident in ids if preflight["questions"][ident]["variants"][left]["request_sha256"]
                    == preflight["questions"][ident]["variants"][right]["request_sha256"]
                ],
            } for subset, ids in subsets.items()
        }
    return {
        "run_id": manifest["run_id"], "status": manifest["status"],
        "planned_result_count": 212, "result_count": len(rows),
        "result_source_counts": Counter(row["generation_source"]["kind"] for row in rows),
        "new_model_calls": len(calls), "new_model_call_success_count": sum(row["generation_success"] for row in calls),
        "new_call_token_totals": {key: sum(row[key] for row in calls if row[key] is not None)
                                  for key in ("server_input_tokens", "output_tokens")},
        "local_server_token_matches": sum(row["local_server_input_tokens_match"] is True for row in rows),
        "new_call_local_server_token_matches": sum(row["local_server_input_tokens_match"] is True for row in calls),
        "generation_failures": [{key: row[key] for key in ("question_id", "group", "finish_reason", "error")}
                                for row in rows if not row["generation_success"]],
        "groups_by_subset": {
            subset: {group: group_stats([indexed[ident, group] for ident in ids if (ident, group) in indexed])
                     for group in GROUPS} for subset, ids in subsets.items()
        },
        "computation_cases": preflight.get("computation_cases", []),
        "comparison_index": pairs,
        "p95_method": "nearest_rank",
        "latency_unit": "ms",
        "semantic_review_ready": manifest["status"] == "completed",
        "semantic_scores_generated": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-root", type=Path, default=benchmark.ROOT,
                        help="Workspace containing the authoritative *_review directories.")
    parser.add_argument("--live", action="store_true", help="Send only the requests listed by preflight.")
    args = parser.parse_args()
    run_id = datetime.now(benchmark.SEOUL).strftime("%Y%m%d_%H%M%S_%f")
    output = OUTPUT / run_id
    output.mkdir(parents=True)
    manifest = {
        "run_id": run_id, "status": "preflight", "mode": "live" if args.live else "preflight_only",
        "started_at": benchmark.now(), "server_url": "http://127.0.0.1:11435",
        "model": benchmark.MODEL, "prompt_version": benchmark.PROMPT,
        "system_prompt_sha256": sha(get_answer_prompt(benchmark.PROMPT)),
        "target_context_window": benchmark.WINDOW, "input_budget": benchmark.BUDGET,
        "generation_settings": benchmark.SETTINGS, "python": benchmark.platform.python_version(),
        "platform": benchmark.platform.platform(), "runtime": None, "error": None,
        "dataset_sha256": file_hash(benchmark.DATASET), "snapshot_manifest_sha256": file_hash(benchmark.SNAPSHOT),
        "runner_sha256": file_hash(Path(__file__)), "max_automatic_generation_retries": 0,
        "source_run_sha256": {
            str(path.relative_to(benchmark.ROOT)): file_hash(path)
            for folder in (A, ABLATION) for path in sorted(folder.glob("*.json"))
        },
        "deduplication_scope": "identical_complete_D_and_F_request_within_question",
        "runtime_preflight": "pending" if args.live else "not_requested",
    }
    rows, preflight = [], {}
    write_json(output / "run.json", manifest)
    print(f"Run directory: {output.relative_to(benchmark.ROOT)}", flush=True)
    try:
        tokenizer = load_answer_tokenizer()
        manifest["tokenizer"] = {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"}
        preflight, entries, rows = prepare(manifest, tokenizer, args.review_root.resolve())
        write_json(output / "preflight.json", preflight)
        save_rows(output / "results.json", rows, preflight)
        print(f"Preflight passed: {preflight['question_count']} questions, "
              f"{preflight['expected_new_model_calls']} generation calls planned", flush=True)
        if args.live:
            execute(manifest, output, preflight, entries, rows, tokenizer)
            require(len(rows) == 212 and sum(row["llm_called_this_run"] for row in rows)
                    == preflight["expected_new_model_calls"], "Final record count differs from preflight.")
        for path, digest in manifest["source_run_sha256"].items():
            require(file_hash(benchmark.ROOT / path) == digest, f"Source archive changed: {path}.")
        manifest["status"] = "completed" if args.live else "preflight_completed"
    except BaseException as exc:
        manifest["status"] = "interrupted" if manifest["status"] == "running" else "blocked"
        manifest["error"] = f"{type(exc).__name__}: {exc}"
        if manifest["runtime_preflight"] == "pending":
            manifest["runtime_preflight"] = "blocked" if preflight else "not_reached"
        raise
    finally:
        manifest.update(completed_at=benchmark.now(), result_count=len(rows))
        write_json(output / "run.json", manifest)
        if not preflight:
            write_json(output / "preflight.json", {"status": "blocked", "error": manifest["error"]})
        save_rows(output / "results.json", rows, preflight)
        write_json(output / "summary.json", summarize(manifest, preflight, rows))


if __name__ == "__main__":
    main()
