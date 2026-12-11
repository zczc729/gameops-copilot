"""Compare V2/V4 on the fixed 18-question Legacy/Full Evidence Processing sample."""

import argparse
from base64 import b64encode
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import httpx
from openai import APIConnectionError, APIStatusError, OpenAI

import try_evidence_processing_ablation as ablation
import try_evidence_processing_benchmark as benchmark
import try_evidence_processing_final_comparison as comparison
from scripts.evidence_processing_sources import canonical, sha
from src.agent.answer import build_answer_messages, generate_answer
from src.agent.context_budget import (
    INPUT_HEADROOM_TOKENS,
    calculate_input_token_budget,
    count_answer_input_tokens,
    load_answer_tokenizer,
    verify_answer_runtime,
)
from src.agent.prompts.answer import DEFAULT_PROMPT_VERSION, get_answer_prompt


OUTPUT = benchmark.EVAL / "answer_prompt_context_evaluation"
FINAL = comparison.OUTPUT / "20261202_193759_553556"
SOURCES = (ablation.SOURCE, comparison.ABLATION, FINAL)
PROMPT_RUN = benchmark.HISTORICAL.parent
GROUPS = {
    "A": {"prompt_version": "v2", "context": "Legacy", "reuse": True},
    "B": {"prompt_version": "v2", "context": "Full", "reuse": True},
    "C": {"prompt_version": "v4", "context": "Legacy", "reuse": False},
    "D": {"prompt_version": "v4", "context": "Full", "reuse": False},
}
PAIRS = ("AB", "AC", "BD", "CD")
DIAGNOSTICS = (
    "metadata_as_operational_source",
    "null_misinterpretation",
    "authored_effective_published_deployed_time_confusion",
    "executor_vs_context_truncation_confusion",
    "partial_rows_treated_as_complete",
    "derived_value_source_mapping_error",
    "provided_vs_model_computation_confusion",
    "omitted_computation_vs_missing_row_confusion",
    "unrequested_full_row_output",
)
read_json = benchmark.read_json
write_json = benchmark.write_json
require = ablation.require


def prompt_check(tokenizer):
    verified = {}
    for version in ("v1", "v2", "v3"):
        path = PROMPT_RUN / f"gemma4_e4b_{version}.json"
        record = read_json(path)
        digest = sha(get_answer_prompt(version))
        require(record["run_id"] == PROMPT_RUN.name and record["model"] == benchmark.MODEL
                and record["prompt_version"] == version and record["prompt_sha256"] == digest,
                f"{version} differs from its historical Answer Generation run.")
        verified[version] = {"sha256": digest, "source": str(path.relative_to(benchmark.ROOT))}
    require(DEFAULT_PROMPT_VERSION == "v2" and get_answer_prompt() == get_answer_prompt("v2"),
            "The operating default prompt must be V2.")
    prompts = {}
    for version in ("v2", "v4"):
        prompt = get_answer_prompt(version)
        prompts[version] = {
            "sha256": sha(prompt), "system_message": prompt,
            "system_tokens": len(tokenizer.encode(prompt, add_special_tokens=False).ids),
        }
    delta = prompts["v4"]["system_tokens"] - prompts["v2"]["system_tokens"]
    return {"historical_hash_matches": verified, "default_version": DEFAULT_PROMPT_VERSION,
            "prompts": prompts, "v4_minus_v2_system_tokens": delta}


def source_hashes():
    paths = [benchmark.DATASET, benchmark.SNAPSHOT, *PROMPT_RUN.glob("*.json")]
    for folder in SOURCES:
        paths.extend(sorted(folder.glob("*.json")))
    return {str(path.relative_to(benchmark.ROOT)): comparison.file_hash(path) for path in paths}


def archived_scores(ids, hashes):
    """Read the genuine paired reviews, linked to immutable generation files."""
    original, archived_ablation, final = SOURCES
    pairs = read_json(original / "paired_summary.json")
    semantic = read_json(original / "semantic_summary.json")
    final_pairs = read_json(final / "paired_summary.json")
    final_semantic = read_json(final / "semantic_summary.json")
    provenance = final_semantic["provenance"]

    def verified_hashes(folder, recorded):
        return all(hashes[str((folder / name).relative_to(benchmark.ROOT))] == digest
                   for name, digest in recorded.items())

    require(pairs["run_id"] == semantic["run_id"] == original.name
            and final_pairs["run_id"] == final_semantic["run_id"] == provenance["run_id"] == final.name
            and provenance == final_pairs["provenance"] and provenance["evaluation_a_run_id"] == original.name
            and provenance["ablation_run_id"] == archived_ablation.name
            and all(hashes[name] == digest for name, digest in semantic["source_sha256"].items())
            and verified_hashes(original, {name: provenance["prior_reviews_sha256"][original.name][name]
                                          for name in ("paired_summary.json", "semantic_summary.json")})
            and verified_hashes(final, provenance["final_source_sha256"]),
            "Semantic review run IDs or source hashes differ.")
    diagnostic = final_semantic["subsets"]["diagnostic_18"]
    require(diagnostic["question_ids"] == list(ids), "The final semantic diagnostic sample differs.")
    transitions = pairs["same_evidence"]["transitions"]["overall_pass"]["question_ids"]
    labels = {"both_pass": (True, True), "legacy_only": (True, False),
              "evidence_processing_only": (False, True), "both_fail": (False, False)}
    scores = {}
    for label, (a_pass, b_pass) in labels.items():
        for ident in transitions[label]:
            require(ident not in scores, f"Duplicate historical pass judgment: {ident}.")
            scores[ident] = {"A": a_pass, "B": b_pass}
    require(set(scores) == set(pairs["same_evidence"]["questions"]), "Incomplete historical pass judgments.")
    scores = {ident: scores[ident] for ident in ids}
    totals = {}
    for group in ablation.ARCHIVED_GROUPS:
        pair = final_pairs["comparisons"]["diagnostic_18"][group + "D"]
        review = pair["metrics"]["overall_pass"]["ids"]
        passed = set(review["both_pass_or_absent"] + review["first_only_pass_or_absent"])
        failed = set(review["both_fail_or_observed"] + review["second_only_pass_or_absent"])
        count = sum(scores[ident][group] for ident in ids)
        aggregate = diagnostic["groups"][group]["metrics"]["overall_pass"]
        require(pair["first_group"] == group and pair["second_group"] == "D" and pair["n"] == len(ids)
                and passed == {ident for ident in ids if scores[ident][group]}
                and failed == set(ids) - passed
                and aggregate["numerator"] == count == {"A": 8, "B": 4}[group]
                and aggregate["denominator"] == len(ids),
                f"Historical Overall Pass differs for {group}.")
        totals[group] = {"passed": count, "total": len(ids)}

    excluded = {}
    for folder, names in (
        (original, ("scored_results.json",)),
        (archived_ablation, ("scored_results.json", "paired_summary.json", "semantic_summary.json")),
        (final, ("scored_results.json",)),
    ):
        for name in names:
            path = folder / name
            if path.exists():
                actual_run = read_json(path).get("run_id")
                if actual_run != folder.name:
                    excluded[str(path.relative_to(benchmark.ROOT))] = actual_run
    return scores, {
        "overall_pass": totals,
        "evaluation_a_paired_review": str((original / "paired_summary.json").relative_to(benchmark.ROOT)),
        "final_paired_review": str((final / "paired_summary.json").relative_to(benchmark.ROOT)),
        "excluded_wrong_run_files": excluded,
    }


def request_payload(question, context, version):
    return {"model": benchmark.MODEL, "messages": build_answer_messages(question, context, version),
            **benchmark.SETTINGS}


def measure_request(tokenizer, question, context, version):
    request = request_payload(question, context, version)
    system, user = request["messages"]
    tokens = count_answer_input_tokens(tokenizer, request["messages"])
    return {
        "prompt_version": version, "system_prompt_sha256": sha(system["content"]),
        "user_message_sha256": sha(user["content"]), "request_sha256": sha(canonical(request)),
        "local_input_tokens": tokens, "remaining_input_tokens": benchmark.BUDGET - tokens,
        "input_budget_exceeded": tokens > benchmark.BUDGET,
    }


def execution_plan(ids, questions):
    return [
        {"execution_order": index, "question_id": ident, "group": group,
         "request_sha256": questions[ident]["variants"][group]["request_sha256"]}
        for index, (ident, group) in enumerate(
            ((ident, group) for i, ident in enumerate(ids)
             for group in ("CD" if i % 2 == 0 else "DC")), start=1
        )
    ]


def result_base(ident, question, group):
    return {
        "question_id": ident, "group": group, **question["evaluation_contract"],
        "question_sha256": question["question_sha256"], **question["variants"][group],
        "included_counts": question["included_counts"],
        "original_counts": question["source_counts"],
        "included_document_ids": question["included_document_ids"],
        "semantic_review": dict.fromkeys(benchmark.METRICS),
        "v4_diagnostic_review": dict.fromkeys(DIAGNOSTICS),
    }


def prepare(tokenizer, hashes):
    prompts = prompt_check(tokenizer.tokenizer)
    original, archived_ablation, final = SOURCES
    runs = [read_json(folder / "run.json") for folder in SOURCES]
    archives = [read_json(folder / "preflight.json") for folder in SOURCES]
    a_run, ablation_run, final_run = runs
    a_pre, ablation_pre, final_pre = archives
    controls = {
        "model": benchmark.MODEL, "prompt_version": "v2",
        "system_prompt_sha256": prompts["prompts"]["v2"]["sha256"],
        "target_context_window": benchmark.WINDOW, "input_budget": benchmark.BUDGET,
        "generation_settings": benchmark.SETTINGS,
        "dataset_sha256": hashes[str(benchmark.DATASET.relative_to(benchmark.ROOT))],
        "snapshot_manifest_sha256": hashes[str(benchmark.SNAPSHOT.relative_to(benchmark.ROOT))],
        "tokenizer": {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"},
    }
    runtime = a_run["runtime"]
    require(runtime["model"] == benchmark.MODEL and runtime["model_digest"] == tokenizer.model_digest
            and runtime["context_window"] == benchmark.WINDOW
            and calculate_input_token_budget(benchmark.WINDOW) == benchmark.BUDGET,
            "Historical model digest or token budget differs.")
    for folder, run, archive in zip(SOURCES, runs, archives, strict=True):
        require(run["run_id"] == folder.name and run["status"] == "completed" and archive["status"] == "pass"
                and all(run[key] == value for key, value in controls.items()) and run["runtime"] == runtime,
                f"Historical run controls differ: {folder.name}.")
    require(all(hashes[name] == digest for name, digest in final_run["source_run_sha256"].items())
            and all(hashes[str((original / name).relative_to(benchmark.ROOT))] == digest
                    for name, digest in ablation_run["evaluation_a_sha256"].items())
            and all(ablation.matches_evaluation_a_implementation(name, digest)
                    for name, digest in a_run["implementation_sha256"].items()),
            "Historical source or Evidence Processing implementation differs.")

    ids = tuple(ablation_pre["questions"])
    require(len(ids) == 18 and ids == tuple(ablation.IDS) == tuple(final_pre["question_subsets"]["diagnostic_18"]),
            "The original 18 questions or their order differ.")
    entries = {row["question_id"]: row for row in read_json(benchmark.DATASET)}
    audits = {row["question_id"]: row for row in a_pre["questions"]}
    snapshot = {row["document_id"]: row for row in read_json(benchmark.SNAPSHOT)["rag"]["documents"]}
    a_index = comparison.index_rows(read_json(original / "results.json"), "evaluation_group")
    ablation_index = comparison.index_rows(read_json(archived_ablation / "results.json"), "group")
    final_index = comparison.index_rows(read_json(final / "results.json"), "group")
    scores, score_audit = archived_scores(ids, hashes)
    questions, results = {}, []
    for ident in ids:
        entry = entries[ident]
        archived = {group: a_index[ident, name] for group, name in ablation.ARCHIVED_GROUPS.items()}
        question = ablation.prepare_question(entry, audits[ident], archived, snapshot, tokenizer.tokenizer)
        question.update(question_sha256=sha(entry["question"]),
                        evaluation_contract={key: entry[key] for key in comparison.CONTRACT},
                        known_contract_issue=a_run["known_dataset_issues"].get(ident))
        variants = {group: question["variants"][group] for group in ablation.ARCHIVED_GROUPS}
        question["variants"] = variants
        questions[ident] = question
        for group, target in (("A", "C"), ("B", "D")):
            row = archived[group]
            old = ablation_index[ident, group]
            last = final_index[ident, group]
            variant = variants[group]
            context = variant["context"]
            old_variant = ablation_pre["questions"][ident]["variants"][group]
            require(variant == old_variant == final_pre["questions"][ident]["variants"][group]
                    and all(record["context"].encode("utf-8") == context.encode("utf-8")
                            for record in (row, old, last))
                    and all(record["context_sha256"] == sha(context) for record in (old, last))
                    and all(row[key] == entry[key] for key in comparison.CONTRACT)
                    and row["model_digest"] == tokenizer.model_digest
                    and all(row[key] == controls[key] for key in (
                        "model", "prompt_version", "system_prompt_sha256", "generation_settings", "input_budget"))
                    and all(row[key] == old[key] == last[key] for key in comparison.GENERATION),
                    f"Historical question, Context or response mismatch: {ident}/{group}.")
            user_messages = [build_answer_messages(entry["question"], context, version)[1]
                             for version in ("v2", "v4")]
            require(user_messages[0]["content"].encode("utf-8") == user_messages[1]["content"].encode("utf-8"),
                    f"User message changed for {ident}/{group}–{target}.")
            measured = {version: measure_request(tokenizer.tokenizer, entry["question"], context, version)
                        for version in ("v2", "v4")}
            require(variant["request_sha256"] == old["request_sha256"] == last["request_sha256"]
                    == measured["v2"]["request_sha256"]
                    and measured["v2"]["local_input_tokens"] == row["server_input_tokens"]
                    and last["raw_answer_sha256"] == sha(row["raw_answer"])
                    and old["generation_source"] == last["generation_source"] == {
                        "kind": "evaluation_a_archive", "run_id": original.name, "question_id": ident,
                        "group": ablation.ARCHIVED_GROUPS[group], "execution_order": row["execution_order"],
                    },
                    f"Historical request or generation provenance differs: {ident}/{group}.")
            variants[group] = {**variant, **measured["v2"]}
            variants[target] = {**variant, **measured["v4"], "context_verified_against": group,
                                "user_message_verified_against": group,
                                "input_token_delta_from_v2": (measured["v4"]["local_input_tokens"]
                                                              - measured["v2"]["local_input_tokens"])}
            results.append({
                **result_base(ident, question, group), **{key: row[key] for key in comparison.GENERATION},
                "raw_answer_sha256": last["raw_answer_sha256"], "raw_http_response_sha256": None,
                "request_wire_sha256": None, "local_server_input_tokens_match": True,
                "llm_called_this_run": False, "generation_source": old["generation_source"],
                "historical_overall_pass": scores[ident][group],
            })

    jobs = execution_plan(ids, questions)
    budgets = []
    for job in jobs:
        variant = questions[job["question_id"]]["variants"][job["group"]]
        budgets.append({**job, **{key: variant[key] for key in (
            "local_input_tokens", "remaining_input_tokens", "input_token_delta_from_v2", "input_budget_exceeded"
        )}})
    exceeded = [row for row in budgets if row["input_budget_exceeded"]]
    return {
        "status": "pending_runtime", "question_ids": list(ids), "expected_runtime": runtime,
        "prompt_check": prompts, "historical_semantic_review": score_audit, "questions": questions,
        "production_validator_pass_count": len(questions), "archived_response_matches": {"A": len(ids), "B": len(ids)},
        "context_utf8_and_sha256_matches": {"AC": len(ids), "BD": len(ids)},
        "user_message_utf8_and_sha256_matches": {"AC": len(ids), "BD": len(ids)},
        "execution_plan": budgets, "input_budget": benchmark.BUDGET,
        "input_budget_fit_count": len(jobs) - len(exceeded), "over_budget": exceeded,
        "max_input_by_group": {group: max((row for row in budgets if row["group"] == group),
                                          key=lambda row: row["local_input_tokens"]) for group in ("C", "D")},
    }, results


def check_runtime(native, tokenizer, expected):
    actual = asdict(verify_answer_runtime(native, tokenizer))
    require(actual == expected, f"Ollama runtime differs from the historical evaluation: {actual!r}.")
    return actual


def runtime_preflight(native, tokenizer, expected, report):
    version = native.get("/api/version")
    version.raise_for_status()
    report["server_version"] = version.json()["version"]
    require(report["server_version"] == expected["server_version"], "Ollama version differs.")
    loaded = native.get("/api/ps")
    loaded.raise_for_status()
    if not any(row["name"] == benchmark.MODEL for row in loaded.json()["models"]):
        request = {"model": benchmark.MODEL, "messages": [], "stream": False, "keep_alive": "10m"}
        load = native.post("/api/chat", json=request)
        load.raise_for_status()
        body = load.json()
        report["load_only"] = {
            "request": request, "done": body.get("done"), "done_reason": body.get("done_reason"),
            "input_tokens": body.get("prompt_eval_count", 0), "output_tokens": body.get("eval_count", 0),
        }
        require(body.get("done") is True and body.get("done_reason") == "load"
                and body.get("message", {}).get("content") == ""
                and not body.get("eval_count", 0) and not body.get("prompt_eval_count", 0),
                "Ollama did not confirm a load-only request.")
    report["runtime"] = check_runtime(native, tokenizer, expected)
    report["status"] = "pass"


def capture_generation(client, result):
    capture = dict.fromkeys((
        "actual_request_sha256", "request_wire_sha256", "http_status", "raw_http_response",
        "raw_http_response_base64", "raw_http_response_sha256", "raw_answer", "raw_answer_sha256",
        "usage", "server_input_tokens", "output_tokens", "finish_reason",
    ))
    capture["llm_called_this_run"] = False
    version = result["prompt_version"]
    expected = request_payload(result["question"], result["context"], version)

    def capture_http(response):
        if response is None:
            return
        capture["http_status"] = response.status_code
        capture["request_wire_sha256"] = sha(response.request.content)
        capture["raw_http_response_sha256"] = sha(response.content)
        try:
            capture["raw_http_response"] = response.content.decode("utf-8")
        except UnicodeDecodeError:
            capture["raw_http_response_base64"] = b64encode(response.content).decode("ascii")

    def create(**request):
        capture["actual_request_sha256"] = sha(canonical(request))
        require(request == expected and capture["actual_request_sha256"] == result["request_sha256"],
                "Production Answer Generation request differs from preflight.")
        capture["llm_called_this_run"] = True
        try:
            raw = client.chat.completions.with_raw_response.create(**request)
        except APIStatusError as exc:
            capture_http(exc.response)
            raise
        except APIConnectionError as exc:
            capture["request_wire_sha256"] = sha(exc.request.content)
            raise
        capture_http(raw.http_response)
        response = raw.parse()
        if response.usage is not None:
            capture.update(usage=response.usage.model_dump(mode="json"),
                           server_input_tokens=response.usage.prompt_tokens,
                           output_tokens=response.usage.completion_tokens)
        if response.choices:
            choice = response.choices[0]
            content = choice.message.content
            capture.update(finish_reason=choice.finish_reason, raw_answer=content,
                           raw_answer_sha256=sha(content) if content is not None else None)
        require(response.choices, "LLM returned no choices.")
        return response

    adapter = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    start = perf_counter()
    answer, error = None, None
    try:
        answer = generate_answer(adapter, result["question"], result["context"],
                                 model=benchmark.MODEL, prompt_version=version)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    elapsed = benchmark.elapsed_ms(start)
    server_tokens = capture["server_input_tokens"]
    return {
        **capture, "generated_answer": answer, "generation_success": error is None, "error": error,
        "answer_generation_ms": elapsed if capture["llm_called_this_run"] else None,
        "local_server_input_tokens_match": (server_tokens == result["local_input_tokens"]
                                            if server_tokens is not None else None),
    }


def execute(client, preflight, run_id, check, save):
    jobs = preflight["execution_plan"]
    require(preflight["status"] == "pass" and not preflight["over_budget"]
            and all(not job["input_budget_exceeded"] for job in jobs), "Preflight did not pass.")
    for job in jobs:
        check()
        ident, group = job["question_id"], job["group"]
        result = result_base(ident, preflight["questions"][ident], group)
        result.update(capture_generation(client, result), generation_source={
            "kind": "new_model_call", "run_id": run_id, "question_id": ident, "group": group,
            "execution_order": job["execution_order"],
        })
        save(result)
        check()


def group_stats(rows, planned):
    successes = sum(row["generation_success"] for row in rows)
    statistics = {}
    for key in ("local_input_tokens", "server_input_tokens", "output_tokens", "answer_generation_ms"):
        values = [row[key] for row in rows if row[key] is not None]
        statistics[key] = {**benchmark.distribution(values), "median": median(values) if values else None}
    inputs = [row["server_input_tokens"] for row in rows if row["server_input_tokens"] is not None]
    outputs = [row["output_tokens"] for row in rows if row["output_tokens"] is not None]
    return {
        "planned": planned, "recorded": len(rows), "reused": sum(GROUPS[row["group"]]["reuse"] for row in rows),
        "new_calls": sum(row["llm_called_this_run"] for row in rows),
        "generation_success_count": successes, "generation_failure_count": len(rows) - successes,
        "generation_success_rate": successes / len(rows) if rows else None,
        "finish_reasons": Counter(row["finish_reason"] or "unavailable" for row in rows),
        "output_limit_count": sum(row["finish_reason"] == "length" for row in rows),
        "local_server_token_mismatches": sum(row["local_server_input_tokens_match"] is False for row in rows),
        "statistics": statistics, "server_input_tokens_total": sum(inputs), "output_tokens_total": sum(outputs),
        "total_tokens": sum(inputs) + sum(outputs),
    }


def summarize(run, preflight, results):
    new_calls = [row for row in results if row["llm_called_this_run"]]
    return {
        "run_id": run["run_id"], "status": run["status"], "error": run["error"],
        "preflight_status": preflight.get("status"),
        "input_budget_fit_count": preflight.get("input_budget_fit_count"),
        "over_budget": preflight.get("over_budget"),
        "historical_overall_pass": preflight.get("historical_semantic_review", {}).get("overall_pass"),
        "new_model_calls": len(new_calls),
        "new_model_call_total_tokens": sum((row["server_input_tokens"] or 0) + (row["output_tokens"] or 0)
                                           for row in new_calls),
        "groups": {group: group_stats([row for row in results if row["group"] == group], len(ablation.IDS))
                   for group in GROUPS},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama-port", type=int, default=11435)
    parser.add_argument("--live", action="store_true", help="Generate only after all 36 requests pass preflight.")
    args = parser.parse_args()
    if not 1 <= args.ollama_port <= 65535:
        parser.error("Expected a valid local Ollama port.")

    run_id = datetime.now(benchmark.SEOUL).strftime("%Y%m%d_%H%M%S_%f")
    output = OUTPUT / run_id
    output.mkdir(parents=True, exist_ok=False)
    url = f"http://127.0.0.1:{args.ollama_port}"
    run = {
        "run_id": run_id, "started_at": benchmark.now(), "status": "preflight",
        "mode": "live" if args.live else "preflight_only", "server_url": url, "model": benchmark.MODEL,
        "generation_settings": benchmark.SETTINGS, "context_window": benchmark.WINDOW,
        "headroom_tokens": INPUT_HEADROOM_TOKENS, "input_budget": benchmark.BUDGET, "automatic_retries": 0,
        "groups": GROUPS, "comparisons": PAIRS, "planned_conditions": 72, "planned_model_calls": 36,
        "python": benchmark.platform.python_version(), "platform": benchmark.platform.platform(),
        "source_runs": {folder.name: str(folder.relative_to(benchmark.ROOT)) for folder in SOURCES},
        "runner_sha256": comparison.file_hash(Path(__file__)), "semantic_evaluation_performed": False,
        "request_sha256_format": "canonical UTF-8 JSON", "runtime_preflight": {}, "error": None,
    }
    preflight, results = {}, []
    write_json(output / "run.json", run)
    print(f"Run directory: {output}", flush=True)
    try:
        run["source_sha256"] = source_hashes()
        tokenizer = load_answer_tokenizer()
        run["tokenizer"] = {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"}
        preflight, results = prepare(tokenizer, run["source_sha256"])
        run["system_prompt_sha256"] = {
            version: data["sha256"] for version, data in preflight["prompt_check"]["prompts"].items()
        }
        run["expected_runtime"] = preflight["expected_runtime"]
        run["preflight_path"] = "preflight.json"
        run["execution_plan_sha256"] = sha(canonical(preflight["execution_plan"]))
        with httpx.Client(base_url=url, timeout=120, trust_env=False) as native:
            run["runtime_preflight"]["status"] = "pending"
            runtime_preflight(native, tokenizer, preflight["expected_runtime"], run["runtime_preflight"])
            preflight["status"] = "blocked" if preflight["over_budget"] else "pass"
            preflight["generation_eligible"] = preflight["status"] == "pass"
            print(f"Input budget: {preflight['input_budget_fit_count']}/36 requests fit", flush=True)
            write_json(output / "preflight.json", preflight)
            write_json(output / "results.json", results)
            if args.live and preflight["status"] == "pass":
                run["status"] = "running"
                write_json(output / "run.json", run)

                def save(result):
                    results.append(result)
                    write_json(output / "results.json", results)

                with OpenAI(base_url=url + "/v1", api_key="ollama", max_retries=0,
                            http_client=httpx.Client(timeout=120, trust_env=False)) as client:
                    execute(client, preflight, run_id,
                            lambda: check_runtime(native, tokenizer, preflight["expected_runtime"]), save)
                require(len(results) == 72, "The live run did not record all 72 conditions.")
            run["source_sha256_unchanged"] = source_hashes() == run["source_sha256"]
            require(run["source_sha256_unchanged"], "Historical source files changed during the run.")
        if preflight["over_budget"]:
            run["status"] = "blocked"
            run["error"] = "Fixed input budget exceeded. The 36-call generation plan is blocked."
            preflight["error"] = run["error"]
        elif args.live:
            new = [row for row in results if not GROUPS[row["group"]]["reuse"]]
            issues = any(not row["generation_success"] or row["local_server_input_tokens_match"] is not True
                         for row in new)
            run["status"] = "completed_with_errors" if issues else "completed"
        else:
            run["status"] = "preflight_completed"
    except BaseException as exc:
        run["status"] = "interrupted" if run["status"] == "running" else "blocked"
        run["error"] = f"{type(exc).__name__}: {exc}"
        if run["runtime_preflight"].get("status") == "pending":
            run["runtime_preflight"].update(status="blocked", error=run["error"])
        if preflight.get("status") != "pass":
            preflight.update(status="blocked", generation_eligible=False, error=run["error"])
        raise
    finally:
        run.update(completed_at=benchmark.now(), result_count=len(results))
        preflight["runtime_preflight"] = run["runtime_preflight"]
        write_json(output / "run.json", run)
        write_json(output / "preflight.json", preflight)
        write_json(output / "results.json", results)
        write_json(output / "summary.json", summarize(run, preflight, results))
    return int(args.live and run["status"] != "completed")


if __name__ == "__main__":
    raise SystemExit(main())
