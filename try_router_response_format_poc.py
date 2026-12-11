"""Compare Router response formats on five fixed questions. Default is offline."""

import argparse
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from jsonschema import Draft202012Validator
from openai import APIError, OpenAI

from src.agent.context_budget import load_answer_tokenizer, verify_answer_runtime
from src.agent.prompts.router import get_router_prompt
from src.agent.router import ROUTER_RESPONSE_SCHEMA, build_router_response_format, classify_route
from try_router_benchmark import save_json


DATA = Path(__file__).resolve().parent / "data/evaluation"
DATASET = DATA / "end_to_end_questions_v1.json"
OUTPUT_DIR = DATA / "router_response_format_poc"
BASELINE_RUN = "20261207_102031_898a6dc4e3f8"
QUESTION_IDS = ("E2E1_003", "E2E1_012", "E2E1_022", "E2E1_011", "E2E1_017")
FORMATS = {"A": "json_object", "B": "json_schema"}
FIELDS = {"route", "sql_question", "rag_question"}
FIELDS_BY_ROUTE = {"sql": {"sql_question"}, "rag": {"rag_question"},
                   "both": {"sql_question", "rag_question"}}
MODEL = "gemma4:e4b"
MODEL_DIGEST = "eb2177adf7646d15faead94fdad6d3e170dc8015653418a3b7d5d52a6380be5b"
OLLAMA_VERSION = "0.40.21"
CONTEXT_WINDOW = 8192
PROMPT_VERSION = "v1"
KST = ZoneInfo("Asia/Seoul")


class HTTPTrace:
    """Capture actual request bodies and HTTP responses without recording headers."""

    def __init__(self, records):
        self.records = records
        self.started = None

    def request(self, request):
        body = request.read().decode("utf-8")
        self.records.append({"method": request.method, "url": str(request.url), "http_status": None,
                             "request_body": body or None, "request": json.loads(body) if body else None})
        self.started = perf_counter()

    def response(self, response):
        record = self.records[-1]
        record["http_status"] = response.status_code
        try:
            response.read()
            record["response_body"] = response.text
        finally:
            record["wall_seconds"] = perf_counter() - self.started

    def hooks(self):
        return {"request": [self.request], "response": [self.response]}


def raw_contract(content, validator):
    """Check the same raw contract for each arm, before Router normalization."""
    checks = {name: None for name in ("is_object", "required_fields", "valid_route",
                                     "active_strings", "active_nonblank", "inactive_null",
                                     "no_additional_fields")}
    result = {"json_parsed": False, **checks, "schema_valid": None, "schema_errors": [],
              "raw_contract_pass": False, "model_route": None}
    if content is None:
        return result
    if not isinstance(content, str):
        result["json_error"] = "Expected model content to be a string."
        return result
    try:
        value = json.loads(content)
    except json.JSONDecodeError as exc:
        result["json_error"] = str(exc)
        return result

    errors = list(validator.iter_errors(value))
    result.update(json_parsed=True, is_object=isinstance(value, dict), schema_valid=not errors,
                  schema_errors=[error.message for error in errors])
    if not isinstance(value, dict):
        return result

    route = value.get("route")
    active = FIELDS_BY_ROUTE.get(route) if isinstance(route, str) else None
    result.update(required_fields=FIELDS <= value.keys(), valid_route=active is not None,
                  no_additional_fields=value.keys() <= FIELDS, model_route=route)
    if active is not None:
        active_values = [value.get(field) for field in active]
        inactive = FIELDS - active - {"route"}
        result.update(active_strings=all(isinstance(question, str) for question in active_values),
                      active_nonblank=all(isinstance(question, str) and question.strip()
                                          for question in active_values),
                      inactive_null=all(field in value and value[field] is None for field in inactive))
    result["raw_contract_pass"] = result["schema_valid"] and all(result[name] for name in checks)
    return result


def error_record(exc):
    return {"type": type(exc).__name__, "message": str(exc),
            "cause": str(exc.__cause__) if exc.__cause__ is not None else None}


def evaluate(client, trace, item, arm, validator):
    start = perf_counter()
    router_result = router_error = api_error = None
    try:
        router_result = classify_route(client, item["question"], model=MODEL,
                                       prompt_version=PROMPT_VERSION, response_format=FORMATS[arm])
    except APIError as exc:
        api_error = error_record(exc)
        router_error = api_error
    except (ValueError, IndexError, AttributeError, TypeError) as exc:
        router_error = error_record(exc)
    router_seconds = perf_counter() - start
    records = trace.records
    if len(records) != 1:
        raise RuntimeError(f"Expected one completion HTTP request, observed {len(records)}.")

    http = records[0]
    if "wall_seconds" not in http:
        http["wall_seconds"] = perf_counter() - trace.started
    try:
        payload = json.loads(http.get("response_body", ""))
    except ValueError:
        payload = None
    payload = payload if isinstance(payload, dict) else {}
    choices = payload.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    contract = raw_contract(content, validator)
    route = router_result["route"] if router_result else None
    single_preserved = None
    if route in ("sql", "rag"):
        single_preserved = router_result[f"{route}_question"] == item["question"]

    return {"question_id": item["question_id"], "arm": arm, "response_format": FORMATS[arm],
            "expected_route": item["expected_route"], "generation_call_count": len(records),
            "http": http, "api_error": api_error, "finish_reason": choice.get("finish_reason"),
            "raw_model_response": content, "raw_contract": contract,
            "schema_request_error": (payload.get("error") or api_error) if arm == "B" else None,
            "router_result": router_result, "router_error": router_error, "router_seconds": router_seconds,
            "route_match": route == item["expected_route"],
            "model_route_match": contract["model_route"] == item["expected_route"],
            "single_route_preserved_original": single_preserved,
            "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
            "semantic_review": {"status": "pending"}}


def measurement(values):
    values = sorted(value for value in values if value is not None)
    if not values:
        return {"count": 0, "mean": None, "median": None, "p95": None, "max": None}
    return {"count": len(values), "mean": mean(values), "median": median(values),
            "p95": values[math.ceil(len(values) * 0.95) - 1], "max": values[-1]}


def summarize(rows, native_requests):
    arms = {}
    for arm in FORMATS:
        group = [row for row in rows if row["arm"] == arm]
        counts = {"raw_contract_pass": sum(row["raw_contract"]["raw_contract_pass"] for row in group),
                  "schema_valid": sum(row["raw_contract"]["schema_valid"] is True for row in group),
                  "router_returned": sum(row["router_result"] is not None for row in group),
                  "route_match": sum(row["route_match"] for row in group),
                  "model_route_match": sum(row["model_route_match"] for row in group)}
        arms[arm] = {"attempted": len(group), "counts": counts,
                     "rates": {metric: count / len(group) if group else None for metric, count in counts.items()},
                     "generation_call_count": sum(row["generation_call_count"] for row in group),
                     "api_error_count": sum(row["api_error"] is not None for row in group),
                     "model_response_count": sum(row["raw_model_response"] is not None for row in group),
                     "input_tokens": measurement([row["input_tokens"] for row in group]),
                     "output_tokens": measurement([row["output_tokens"] for row in group]),
                     "request_wall_seconds": measurement([row["http"].get("wall_seconds") for row in group]),
                     "router_seconds": measurement([row["router_seconds"] for row in group]),
                     "first_request_wall_seconds": group[0]["http"].get("wall_seconds") if group else None}
    return {"arms": arms, "generation_call_count": sum(arm["generation_call_count"] for arm in arms.values()),
            "model_load_request_count": sum(request["method"] == "POST" for request in native_requests),
            "p95_method": "nearest_rank", "semantic_review": {"status": "pending" if rows else "not_run"}}


def verify_runtime(client, tokenizer):
    runtime = verify_answer_runtime(client, tokenizer)
    if runtime.server_version != OLLAMA_VERSION or runtime.context_window != CONTEXT_WINDOW:
        raise RuntimeError(f"Unexpected Ollama runtime: {runtime!r}")
    return vars(runtime)


def run_live(run, preflight, rows, items, validator, output):
    base = os.environ.get("GAMEOPS_OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.path != "/v1" or any(part is not None for part in (url.username, url.password))
            or url.query or url.fragment):
        raise ValueError("Expected a loopback Ollama HTTP /v1 URL.")
    run["base_url"] = base
    tokenizer = load_answer_tokenizer()
    preflight["local_model_digest"] = tokenizer.model_digest
    preflight["local_model_manifest_sha256"] = tokenizer.manifest_sha256
    if tokenizer.model_digest != MODEL_DIGEST:
        raise RuntimeError(f"Unexpected installed model digest: {tokenizer.model_digest}")

    native_trace = HTTPTrace(preflight["native_requests"])
    timeout = httpx.Timeout(300, connect=5)
    with httpx.Client(base_url=base.removesuffix("/v1"), trust_env=False, timeout=timeout,
                      event_hooks=native_trace.hooks()) as native:
        response = native.get("/api/version")
        response.raise_for_status()
        preflight["server_version"] = response.json()["version"]
        if preflight["server_version"] != OLLAMA_VERSION:
            raise RuntimeError(f"Expected Ollama {OLLAMA_VERSION}, got {preflight['server_version']}")
        response = native.get("/api/ps")
        response.raise_for_status()
        loaded = response.json()["models"]
        if not any(row["name"] == MODEL for row in loaded):
            response = native.post("/api/chat", json={"model": MODEL, "messages": [], "stream": False})
            response.raise_for_status()
            load = response.json()
            if load.get("done_reason") != "load" or load.get("eval_count", 0):
                raise RuntimeError("Ollama did not confirm a load-only request.")
        run["runtime"] = preflight["runtime"] = verify_runtime(native, tokenizer)
        preflight["runtime_status"] = "pass"
        save_json(output / "preflight.json", preflight)
        save_json(output / "run.json", run)

        records = []
        trace = HTTPTrace(records)
        with httpx.Client(timeout=timeout, trust_env=False, event_hooks=trace.hooks()) as http:
            with OpenAI(api_key="ollama", base_url=base, max_retries=0, timeout=timeout,
                        http_client=http) as client:
                for step in run["schedule"]:
                    records.clear()
                    row = evaluate(client, trace, items[step["question_id"]], step["arm"], validator)
                    rows.append({"sequence": step["sequence"], **row})
                    save_json(output / "results.json", rows)
                    print(f"{step['sequence']:2}/10 {step['question_id']} {step['arm']} "
                          f"HTTP {row['http'].get('http_status')} ({row['router_seconds']:.3f}s)", flush=True)
        run["runtime_after"] = verify_runtime(native, tokenizer)


def run_poc(live=False):
    started = datetime.now(KST)
    run_id = f"{started:%Y%m%d_%H%M%S}_{uuid4().hex[:12]}"
    output = OUTPUT_DIR / run_id
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    run = {"run_id": run_id, "mode": "live" if live else "preflight", "status": "started",
           "started_at": started.isoformat(), "dataset": DATASET.name, "baseline_run_id": BASELINE_RUN,
           "model": MODEL, "expected_model_digest": MODEL_DIGEST, "expected_runner": "mlx",
           "expected_ollama_version": OLLAMA_VERSION, "expected_context_window": CONTEXT_WINDOW,
           "prompt_version": PROMPT_VERSION, "sdk_max_retries": 0, "temperature": 0,
           "reasoning_effort": "none", "max_tokens": 512,
           "openai_sdk_version": version("openai"), "httpx_version": version("httpx"),
           "response_formats": {arm: build_router_response_format(fmt) for arm, fmt in FORMATS.items()},
           "schedule": [{"sequence": index * 2 + offset, "question_id": question_id, "arm": arm}
                        for index, question_id in enumerate(QUESTION_IDS)
                        for offset, arm in enumerate("AB" if index % 2 == 0 else "BA", 1)]}
    preflight = {"schema_meta_validation": "not_checked", "runtime_status": "not_checked", "native_requests": []}
    print(f"Output directory: {output}", flush=True)
    try:
        dataset = DATASET.read_bytes()
        items = {item["question_id"]: item for item in json.loads(dataset)}
        if any(question_id not in items for question_id in QUESTION_IDS):
            raise ValueError("A selected E2E question is missing from the dataset.")
        schema = json.dumps(ROUTER_RESPONSE_SCHEMA, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        run.update(dataset_sha256=sha256(dataset).hexdigest(), schema_sha256=sha256(schema.encode()).hexdigest(),
                   prompt_sha256=sha256(get_router_prompt(PROMPT_VERSION).encode()).hexdigest())
        Draft202012Validator.check_schema(ROUTER_RESPONSE_SCHEMA)
        validator = Draft202012Validator(ROUTER_RESPONSE_SCHEMA)
        preflight.update(schema_meta_validation="pass", schema_draft="2020-12", jsonschema_version=version("jsonschema"),
                         schema_sha256_encoding="UTF-8 JSON, sorted keys, compact separators",
                         top_level_any_of=len(ROUTER_RESPONSE_SCHEMA["anyOf"]),
                         whitespace_only="minLength permits whitespace; raw contract checks strip()")
        if live:
            run_live(run, preflight, rows, items, validator, output)
        run["status"] = "completed"
    except (Exception, KeyboardInterrupt) as exc:
        run.update(status="failed", error=error_record(exc))
        if preflight["schema_meta_validation"] != "pass":
            preflight["schema_meta_validation"] = "failed"
        elif live and preflight["runtime_status"] != "pass":
            preflight["runtime_status"] = "failed"
        raise
    finally:
        run["ended_at"] = datetime.now(KST).isoformat()
        save_json(output / "run.json", run)
        save_json(output / "preflight.json", preflight)
        save_json(output / "results.json", rows)
        save_json(output / "summary.json", {"run_id": run_id, "status": run["status"],
                                            **summarize(rows, preflight["native_requests"])})
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true", help="Run static verification only (default).")
    mode.add_argument("--live", action="store_true", help="Run the ten local Ollama completion requests.")
    run_poc(live=parser.parse_args().live)


if __name__ == "__main__":
    main()
