"""Compare production Router V1/V4 and JSON formats on frozen questions."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import signal
from time import perf_counter
import unicodedata
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from httpx import Client as HTTPClient
from jsonschema import Draft202012Validator
from openai import APIError, OpenAI

from scripts.router_regression_metrics import FOCUS_IDS, ROUTES, preservation, summarize
from src.agent.context_budget import (
    calculate_input_token_budget,
    count_answer_input_tokens,
    load_answer_tokenizer,
)
from src.agent.prompts.router import DEFAULT_PROMPT_VERSION, get_router_prompt
from src.agent.router import (
    DEFAULT_ROUTER_RESPONSE_FORMAT,
    ROUTER_RESPONSE_SCHEMA,
    RouterResponseError,
    build_router_response_format,
    classify_route,
)
from try_router_response_format_poc import (
    CONTEXT_WINDOW,
    DATA,
    HTTPTrace,
    KST,
    MODEL,
    MODEL_DIGEST,
    OLLAMA_VERSION,
    error_record,
    raw_contract,
    verify_runtime,
)

DATASETS = {
    "router": ("router_questions_v2.json", 60, "384a7da67ad129edd765aa0a026e1969504f2d1f06eed36738db963c9b176dcc"),
    "e2e": ("end_to_end_questions_v1.json", 30, "bd092b335825cf110de51315ddc8dd1dad5d3f797cc87bde470aff35b78f83f2"),
}
GROUPS = {"A": ("v1", "json_object"), "B": ("v4", "json_object"), "C": ("v4", "json_schema")}
SETTINGS = {"model": MODEL, "temperature": 0, "reasoning_effort": "none", "max_tokens": 512}
OUTPUT_DIR = DATA / "router_regression_evaluation"
DEFAULT_BASE_URL = "http://127.0.0.1:11435/v1"
ROOT = Path(__file__).resolve().parent
HISTORY = {
    "router_v1_v3": "reports/evaluation/GameOps_Copilot_Router_Evaluation_Report.ko.md",
    "e2e": "data/evaluation/end_to_end_evaluation/20261207_102031_898a6dc4e3f8",
    "schema_poc": "data/evaluation/router_response_format_poc/20261207_112149_72568516917c",
}


class IntegrityError(RuntimeError):
    """The comparison cannot continue with the observed request or runtime."""


class CompletionTrace(HTTPTrace):
    def __init__(self, endpoint):
        super().__init__([])
        self.endpoint = endpoint
        self.expected = None
        self.integrity_error = None

    def prepare(self, expected):
        self.records.clear()
        self.started = None
        self.expected = expected
        self.integrity_error = None

    def request(self, request):
        # The PoC captures the exact serialized request, raw response and elapsed time.
        super().request(request)
        record = self.records[-1]
        record["generation_request_number"] = None
        if (len(self.records) != 1 or request.method != "POST" or str(request.url) != self.endpoint
                or record["request"] != self.expected):
            self.integrity_error = IntegrityError("Completion endpoint, call count or payload violated the plan.")
            raise self.integrity_error
        record["submitted_to_http_transport"] = True


def now():
    return datetime.now(KST).isoformat()


def digest(content):
    return sha256(content).hexdigest()


def file_digest(path):
    return digest(path.read_bytes())


def load_datasets():
    items, metadata = {}, {}
    for dataset, (name, count, expected_digest) in DATASETS.items():
        path = DATA / name
        source = path.read_bytes()
        actual_digest = digest(source)
        if actual_digest != expected_digest:
            raise IntegrityError(f"Frozen evaluation dataset changed: {name} ({actual_digest}).")
        questions = json.loads(source)
        if not isinstance(questions, list) or len(questions) != count:
            raise ValueError(f"Expected {count} questions in {name}.")
        seen = set()
        for item in questions:
            qid, question = item["question_id"], item["question"]
            if (qid in seen or not isinstance(qid, str) or not qid or not isinstance(question, str)
                    or not question.strip() or item["expected_route"] not in ROUTES):
                raise ValueError(f"Invalid or duplicate evaluation item in {name}: {qid}.")
            seen.add(qid)
            items[dataset, qid] = item
        metadata[dataset] = {
            "file": str(path.relative_to(ROOT)), "sha256": actual_digest, "count": count,
            "by_route": dict(Counter(item["expected_route"] for item in questions)),
            "by_category": dict(Counter(item["category"] for item in questions)),
            "by_difficulty": dict(Counter(item.get("difficulty", "not_provided") for item in questions)),
            "independent_holdout": False,
        }
    return items, metadata


def check_duplicates(items):
    """Record exact matches, plus NFKC/case/whitespace-normalized matches."""
    normalized = defaultdict(list)
    for (dataset, qid), item in items.items():
        question = item["question"]
        key = " ".join(unicodedata.normalize("NFKC", question).casefold().split())
        normalized[key].append((dataset, qid, question))
    matches = []
    for candidates in normalized.values():
        for index, (dataset, qid, question) in enumerate(candidates):
            for other_dataset, other_id, other in candidates[index + 1:]:
                if dataset != other_dataset:
                    matches.append({"router_question_id": qid, "e2e_question_id": other_id,
                                    "exact": question == other})
    return {"method": "exact; NFKC, casefold and collapsed whitespace", "cross_dataset_pairs": matches,
            "exact_count": sum(match["exact"] for match in matches), "normalized_count": len(matches)}


def make_plan(items, datasets, ids, groups):
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate --question-id selection.")
    eligible = {(dataset, qid): item for (dataset, qid), item in items.items() if dataset in datasets}
    available = {qid for _, qid in eligible}
    if unknown := set(ids) - available:
        raise ValueError(f"Question IDs outside the selected datasets: {', '.join(sorted(unknown))}.")
    plan = []
    for index, ((dataset, qid), item) in enumerate(items.items()):
        if dataset not in datasets or (ids and qid not in ids):
            continue
        # Use the original dataset index so a filtered repeat preserves arm order.
        order = tuple(GROUPS)
        start = index % len(order)
        rotation = [group for group in order[start:] + order[:start] if group in groups]
        for position, group in enumerate(rotation, 1):
            prompt, fmt = GROUPS[group]
            plan.append({
                "sequence": len(plan) + 1, "order_in_question": position,
                "dataset": dataset, "question_id": qid, "group": group,
                "category": item["category"], "difficulty": item.get("difficulty"),
                "expected_route": item["expected_route"], "prompt_version": prompt, "response_format": fmt,
            })
    return plan


def expected_request(step, question):
    return {**SETTINGS, "messages": [
        {"role": "system", "content": get_router_prompt(step["prompt_version"])},
        {"role": "user", "content": question},
    ], "response_format": build_router_response_format(step["response_format"])}


def local_base_url():
    base = os.environ.get("GAMEOPS_OLLAMA_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.path != "/v1" or url.username is not None or url.password is not None
            or url.query or url.fragment):
        raise ValueError("Expected a loopback Ollama HTTP /v1 endpoint.")
    return base


def static_preflight(run, preflight, args):
    items, metadata = load_datasets()
    Draft202012Validator.check_schema(ROUTER_RESPONSE_SCHEMA)
    validator = Draft202012Validator(ROUTER_RESPONSE_SCHEMA)
    schema_bytes = json.dumps(ROUTER_RESPONSE_SCHEMA, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode()
    groups = [group for group in GROUPS if not args.group or group in args.group]
    datasets = [dataset for dataset in DATASETS if not args.dataset or dataset in args.dataset]
    plan = make_plan(items, datasets, args.question_id or [], groups)
    if (DEFAULT_PROMPT_VERSION, DEFAULT_ROUTER_RESPONSE_FORMAT) != GROUPS["A"]:
        raise IntegrityError("The production defaults differ from the Phase 6-5 control configuration.")
    if any(("e2e", qid) not in items for qid in FOCUS_IDS):
        raise IntegrityError("The frozen E2E dataset lacks a focus question.")
    run.update(
        groups={group: {"prompt_version": GROUPS[group][0], "response_format": GROUPS[group][1],
                        "response_format_payload": build_router_response_format(GROUPS[group][1])}
                for group in groups},
        datasets=metadata, selected_datasets=datasets, schedule=plan,
        scope="full" if len(plan) == 270 else "partial",
        prompt_sha256={prompt: digest(get_router_prompt(prompt).encode())
                       for prompt in ("v1", "v2", "v3", "v4")},
        schema_sha256=digest(schema_bytes),
        implementation_sha256={str(path.relative_to(ROOT)): file_digest(path)
                               for path in (Path(__file__).resolve(),
                                            ROOT / "scripts/router_regression_metrics.py",
                                            ROOT / "try_router_response_format_poc.py",
                                            ROOT / "src/agent/router.py",
                                            ROOT / "src/agent/prompts/router.py",
                                            ROOT / "src/agent/context_budget.py")},
    )
    preflight.update(offline_status="pass", datasets=metadata, overlaps=check_duplicates(items),
                     prompt_sha256=run["prompt_sha256"], request_settings=SETTINGS,
                     schema_draft="2020-12", schema_sha256=run["schema_sha256"],
                     schema_sha256_encoding="UTF-8 JSON, sorted keys, compact separators",
                     schema_meta_validation="pass",
                     schema_active_question_whitespace="Checked separately with str.strip().",
                     production_defaults={"prompt_version": DEFAULT_PROMPT_VERSION,
                                          "response_format": DEFAULT_ROUTER_RESPONSE_FORMAT},
                     rotation_counts=dict(Counter(f"{s['group']}:{s['order_in_question']}" for s in plan)))
    return items, validator


def _as_object(value):
    return value if isinstance(value, dict) else {}


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}.")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        # Raw content remains recorded verbatim even for numbers outside float range.
        raise ValueError("JSON number exceeds the supported finite float range.")
    return number


def _json_value(content):
    if not isinstance(content, str):
        return None
    try:
        return json.loads(content, parse_constant=_invalid_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return None


def evaluate(client, trace, step, item, validator, local_input, generation_count):
    question = item["question"]
    trace.prepare(expected_request(step, question))
    started_at = now()
    started = perf_counter()
    result = error = issue = None
    try:
        result = classify_route(client, question, model=MODEL, prompt_version=step["prompt_version"],
                                response_format=step["response_format"])
    except (Exception, KeyboardInterrupt) as exc:
        error = exc
    router_seconds = perf_counter() - started
    sent = [record for record in trace.records if record.get("submitted_to_http_transport")]
    if sent:
        sent[0]["generation_request_number"] = generation_count + 1
    http = trace.records[0] if trace.records else {}
    if sent and "wall_seconds" not in http:
        http["wall_seconds"] = perf_counter() - trace.started
    payload = _as_object(_json_value(http.get("response_body")))
    choices = payload.get("choices")
    choice = _as_object(choices[0]) if isinstance(choices, list) and choices else {}
    finish = choice.get("finish_reason")
    content = _as_object(choice.get("message")).get("content")
    usage = _as_object(payload.get("usage"))
    parsed = _json_value(content)
    try:
        contract = raw_contract(content, validator)
    except (ValueError, RecursionError) as exc:
        contract = raw_contract(None, validator)
        contract["json_error"] = str(exc)
    if contract["json_parsed"] and parsed is None and content.strip() != "null":
        contract = raw_contract(None, validator)
        contract["json_error"] = "Output contains an unsupported JSON number."
    http_status = http.get("http_status")
    http_success = http_status is not None and 200 <= http_status < 300
    response_model = payload.get("model")
    if trace.integrity_error is not None:
        issue = trace.integrity_error
    elif isinstance(error, KeyboardInterrupt):
        issue = error
    elif len(sent) != 1:
        issue = IntegrityError(f"Expected one traced completion, observed {len(sent)}.")
    elif http_success and response_model is not None and response_model != MODEL:
        issue = IntegrityError(f"Completion reported a different model: {response_model!r}.")
    error = issue if issue is not None else error
    raw_route = contract["model_route"]
    final_route = result["route"] if result is not None else None
    raw_outcome = raw_route if raw_route in ROUTES else "invalid" if http_success else "failed"
    final_outcome = final_route if final_route in ROUTES else (
        "invalid" if isinstance(error, RouterResponseError) else "failed"
    )
    error_kind, stage = failure(error, http_success, finish, content, contract)
    if issue is not None:
        # An invalid comparison must not contribute a successful normalized result.
        raw_outcome = final_outcome = "failed"
    server_keys = ("total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
                   "eval_count", "eval_duration", "cache_hit", "cached_tokens", "timings")
    row = {
        **step, "started_at": started_at, "question": question, "gold": item,
        "generation_request_count": len(sent),
        "generation_request_number": http.get("generation_request_number"),
        "http": http or None, "blocked_http_requests": trace.records[len(sent):],
        "http_success": http_success, "response_model": response_model,
        "finish_reason": finish, "raw_model_response": content, "raw_parsed_output": parsed,
        "raw_route": raw_route, "raw_sql_question": _as_object(parsed).get("sql_question"),
        "raw_rag_question": _as_object(parsed).get("rag_question"), "raw_contract": contract,
        "usage": usage, "server_timing": {key: payload[key] for key in server_keys if key in payload},
        "server_fingerprint": payload.get("system_fingerprint"),
        "router_returned": result is not None,
        "router_result": result, "error": error_record(error) if error is not None else None,
        "error_kind": error_kind, "failure_stage": stage,
        "raw_outcome": raw_outcome, "final_outcome": final_outcome,
        "raw_route_match": raw_outcome == step["expected_route"],
        "final_route_match": final_outcome == step["expected_route"],
        "preservation": {"raw": preservation(parsed, question), "final": preservation(result, question)},
        "cost": {
            "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "cached_input_tokens": _as_object(usage.get("prompt_tokens_details")).get("cached_tokens"),
            "request_wall_seconds": http.get("wall_seconds"), "router_wall_seconds": router_seconds,
            "local_input_tokens": local_input,
            "local_input_token_match": local_input == usage["prompt_tokens"]
            if local_input is not None and usage.get("prompt_tokens") is not None else None,
        },
        "semantic_review": {"status": "pending" if content is not None or result is not None else "not_evaluated"},
    }
    return row, issue


def failure(error, http_success, finish, content, contract):
    if error is None:
        return None, None
    if isinstance(error, (IntegrityError, KeyboardInterrupt)):
        return ("interrupted" if isinstance(error, KeyboardInterrupt) else "integrity"), "execution_integrity"
    if isinstance(error, APIError):
        return "sdk", "sdk_response" if http_success else "http_request"
    if isinstance(error, RouterResponseError):
        if finish != "stop" or not isinstance(content, str) or not content.strip():
            return "router_response", "response_extraction"
        return "router_response", "router_validation" if contract["json_parsed"] else "json_parsing"
    return "other", "classify_route"


def prepare_runtime(native, tokenizer, preflight):
    response = native.get("/api/version")
    response.raise_for_status()
    preflight["observed_server_version"] = response.json().get("version")
    if preflight["observed_server_version"] != OLLAMA_VERSION:
        raise IntegrityError(f"Expected Ollama {OLLAMA_VERSION}, got {preflight['observed_server_version']!r}.")
    response = native.get("/api/tags")
    response.raise_for_status()
    installed = next((row for row in response.json()["models"] if row.get("name") == MODEL), {})
    preflight["observed_server_model_tag"] = installed
    if installed.get("digest", "").removeprefix("sha256:") != MODEL_DIGEST:
        raise IntegrityError(f"Unexpected server model tag digest for {MODEL}.")
    response = native.get("/api/ps")
    response.raise_for_status()
    if not any(row.get("name") == MODEL for row in response.json()["models"]):
        response = native.post("/api/chat", json={"model": MODEL, "messages": [], "stream": False})
        response.raise_for_status()
        load = response.json()
        if load.get("done_reason") != "load" or load.get("eval_count", 0):
            raise IntegrityError("Ollama did not confirm an empty-message load without generation.")
    return verify_runtime(native, tokenizer)


def verify_between_questions(native, tokenizer, preflight, before, sequence):
    checkpoint = {"after_sequence": sequence, "observed_at": now(),
                  "native_request_start": len(preflight["native_requests"])}
    preflight["runtime_checkpoints"].append(checkpoint)
    try:
        current = verify_runtime(native, tokenizer)
        checkpoint["runtime"] = current
        if current != before:
            raise IntegrityError("Runtime changed during the comparison.")
    except Exception as exc:
        preflight["runtime_status"] = "failed"
        checkpoint["error"] = error_record(exc)
        raise
    return current


def run_runtime(run, preflight, items, validator, output, journal):
    base = local_base_url()
    run.update(base_url=base, completion_endpoint=f"{base}/chat/completions")
    save_json(output / "run.json", run)
    tokenizer = load_answer_tokenizer()
    preflight["local_tokenizer"] = {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"}
    if tokenizer.model_digest != MODEL_DIGEST or tokenizer.runner != "mlx":
        raise IntegrityError(f"Unexpected installed model digest or runner: {tokenizer.model_digest} / {tokenizer.runner}.")
    native_trace = HTTPTrace(preflight["native_requests"])
    timeout = httpx.Timeout(300, connect=5)
    with HTTPClient(base_url=base.removesuffix("/v1"), trust_env=False, timeout=timeout,
                      event_hooks=native_trace.hooks()) as native:
        before = prepare_runtime(native, tokenizer, preflight)
        preflight["runtime_before"] = before
        budget = calculate_input_token_budget(CONTEXT_WINDOW, max_output_tokens=SETTINGS["max_tokens"])
        local_tokens = {}
        for step in run["schedule"]:
            item = items[step["dataset"], step["question_id"]]
            messages = expected_request(step, item["question"])["messages"]
            local_tokens[step["sequence"]] = count_answer_input_tokens(tokenizer.tokenizer, messages)
        if len(local_tokens) == 0 or max(local_tokens.values()) > budget:
            raise IntegrityError("The schedule is empty or exceeds the local input context budget.")
        preflight["token_budget"] = {"limit": budget, "min_input": min(local_tokens.values()),
                                     "max_input": max(local_tokens.values()), "by_sequence": local_tokens}
        preflight["runtime_status"] = "pass"
        save_json(output / "preflight.json", preflight)
        if run["mode"] != "live":
            preflight["runtime_after"] = verify_between_questions(native, tokenizer, preflight, before, 0)
            return
        trace = CompletionTrace(run["completion_endpoint"])
        generation_count = 0
        sequence = 0
        try:
            with HTTPClient(timeout=timeout, trust_env=False, event_hooks=trace.hooks()) as http:
                with OpenAI(api_key="ollama", base_url=base, max_retries=0, timeout=timeout,
                            http_client=http) as client:
                    for index, step in enumerate(run["schedule"]):
                        sequence = step["sequence"]
                        row, issue = evaluate(client, trace, step, items[step["dataset"], step["question_id"]],
                                              validator, local_tokens[sequence], generation_count)
                        append_attempt(journal, {"run_id": run["run_id"], **row})
                        generation_count += row["generation_request_count"]
                        status = (row["http"] or {}).get("http_status")
                        print(f"{sequence}/{len(run['schedule'])} {step['question_id']} {step['group']} "
                              f"HTTP {status} ({row['cost']['router_wall_seconds']:.3f}s)", flush=True)
                        if issue is not None:
                            raise issue
                        following = run["schedule"][index + 1:index + 2]
                        if not following or following[0]["order_in_question"] == 1:
                            verify_between_questions(native, tokenizer, preflight, before, sequence)
        finally:
            checkpoints = preflight["runtime_checkpoints"]
            if not checkpoints or checkpoints[-1]["after_sequence"] != sequence:
                try:
                    verify_between_questions(native, tokenizer, preflight, before, sequence)
                except Exception as exc:
                    preflight["runtime_after_error"] = error_record(exc)
            preflight["runtime_after"] = preflight["runtime_checkpoints"][-1].get("runtime")


def save_json(path, value):
    temporary = path.with_suffix(".json.tmp")
    with temporary.open("w", encoding="utf-8", errors="backslashreplace") as output:
        json.dump(value, output, ensure_ascii=False, allow_nan=False, indent=2)
        output.write("\n")
    temporary.replace(path)


def append_attempt(journal, row):
    content = json.dumps(row, ensure_ascii=True, allow_nan=False) + "\n"
    offset = journal.tell()
    try:
        journal.write(content)
        journal.flush()
        os.fsync(journal.fileno())
    except BaseException:
        journal.seek(offset)
        journal.truncate()
        raise


def read_journal(path, run):
    with path.open(encoding="utf-8") as journal:
        rows = [json.loads(line) for line in journal]
    if len(rows) > len(run["schedule"]) or any(
        row["run_id"] != run["run_id"] or any(row[key] != value for key, value in step.items())
        for row, step in zip(rows, run["schedule"])
    ):
        raise IntegrityError("The journal does not match the scheduled run.")
    return rows


def run_benchmark(args):
    started = datetime.now(KST)
    started_clock = perf_counter()
    run_id = f"{started:%Y%m%d_%H%M%S}_{uuid4().hex[:12]}"
    output = OUTPUT_DIR / run_id
    output.mkdir(parents=True, exist_ok=False)
    mode = "live" if args.live else "runtime_preflight" if args.runtime_preflight else "offline_preflight"
    run = {"run_id": run_id, "mode": mode, "status": "started", "scope": None, "started_at": started.isoformat(),
           "schedule": [], "groups": {}, "historical_references": HISTORY,
           "expected_runtime": {"model": MODEL, "digest": MODEL_DIGEST, "runner": "mlx",
                                "version": OLLAMA_VERSION, "context_window": CONTEXT_WINDOW},
           "request_settings": SETTINGS, "sdk_max_retries": 0, "completion_concurrency": 1,
           "timeout_seconds": {"connect": 5, "read_write_pool": 300},
           "dependencies": {name: version(name) for name in ("openai", "httpx", "jsonschema")}}
    preflight = {"offline_status": "not_checked", "runtime_status": "not_checked", "native_requests": [],
                 "runtime_checkpoints": []}
    log_path = output / "results.jsonl"
    print(f"Output directory: {output}", flush=True)
    try:
        with log_path.open("x", encoding="utf-8") as journal:
            items, validator = static_preflight(run, preflight, args)
            save_json(output / "run.json", run)
            save_json(output / "preflight.json", preflight)
            if mode != "offline_preflight":
                run_runtime(run, preflight, items, validator, output, journal)
        run["status"] = "completed"
    except (Exception, KeyboardInterrupt) as exc:
        run.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed", error=error_record(exc))
        if preflight["offline_status"] != "pass":
            preflight["offline_status"] = "failed"
        elif mode != "offline_preflight" and preflight["runtime_status"] == "not_checked":
            preflight["runtime_status"] = "failed"
        print(f"{type(exc).__name__}: {exc}", flush=True)
    finally:
        run.update(ended_at=now(), wall_seconds=perf_counter() - started_clock)
        rows = read_journal(log_path, run)
        save_json(output / "results.json", rows)
        save_json(output / "summary.json", summarize(run, rows, preflight))
        save_json(output / "preflight.json", preflight)
        save_json(output / "run.json", run)
    return output, run["status"]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preflight", action="store_true", help="Static verification (default).")
    modes.add_argument("--runtime-preflight", action="store_true", help="Verify the local server without generation.")
    modes.add_argument("--live", action="store_true", help="Run completion requests against the verified local server.")
    parser.add_argument("--dataset", action="append", choices=DATASETS, help="Select a dataset. Repeat to select both.")
    parser.add_argument("--question-id", action="append", help="Select a question ID. Repeat for multiple IDs.")
    parser.add_argument("--group", action="append", choices=GROUPS, help="Select a group. Repeat for multiple groups.")
    return parser.parse_args(argv)


def _interrupt(signum, frame):
    raise KeyboardInterrupt(f"Signal {signum}")


def main():
    signal.signal(signal.SIGTERM, _interrupt)
    _, status = run_benchmark(parse_args())
    return {"completed": 0, "interrupted": 130, "failed": 1}[status]


if __name__ == "__main__":
    raise SystemExit(main())
