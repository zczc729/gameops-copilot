"""Validate, mock, and run the paired GameOps Answer Context format benchmark."""

import argparse
import json
import os
import time
from collections import Counter
from datetime import datetime
from hashlib import sha256
from math import ceil
from pathlib import Path
from statistics import mean
from types import SimpleNamespace
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from openai import OpenAI
from tokenizers import Tokenizer

from scripts.answer_context_format_fixtures import DATASET, PROJECT, load_verified_dataset
from src.agent.answer import generate_answer
from src.agent.answer_benchmark import _summarize_scores, run_answer_benchmark
from src.agent.answer_context_format import FORMATS
from src.agent.prompts.answer import get_answer_prompt
from try_answer_benchmark import save_json

MODEL = "gemma4:e4b"
PROMPT_VERSION = "v2"
GENERATION_SETTINGS = {"temperature": 0, "reasoning_effort": "none", "max_tokens": 2048}
# Leave input headroom above the locally rendered length. This is a budget, not server usage.
INPUT_HEADROOM = 64
SERVER = "http://127.0.0.1:11434"
OUTPUT_ROOT = PROJECT / "data/evaluation/answer_context_format_evaluation"
SCORES = (
    "factual_correctness", "faithfulness", "numeric_accuracy", "unit_accuracy",
    "derived_value_accuracy", "source_reference_accuracy", "row_column_confusion",
    "citation_accuracy", "limitation_compliance", "hallucination", "overall_pass",
)
SEOUL = ZoneInfo("Asia/Seoul")


def load_tokenizer():
    model_root = Path(os.environ.get("OLLAMA_MODELS", "~/.ollama/models")).expanduser()
    manifest = (model_root / "manifests/registry.ollama.ai/library/gemma4/e4b").read_bytes()
    manifest_data = json.loads(manifest)

    def verify_blob(digest):
        path = model_root / "blobs" / digest.replace(":", "-")
        if "sha256:" + sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Ollama blob does not match its digest: {path.name}")
        return path

    config_path = verify_blob(manifest_data["config"]["digest"])
    config = json.loads(config_path.read_bytes())
    if config.get("renderer") != "gemma4" or manifest_data.get("runner") != "mlx":
        raise ValueError("Preflight supports the installed Gemma 4 MLX renderer and tokenizer manifest.")
    layers = manifest_data["layers"]
    (tokenizer_digest,) = [item["digest"] for item in layers if item.get("name") == "tokenizer.json"]
    (model_digest,) = [item["digest"] for item in layers
                       if item["mediaType"] == "application/vnd.docker.distribution.manifest.v2+json"]
    # Verify the installed model digest also binds the exact tokenizer selected above.
    original = json.loads(verify_blob(model_digest).read_bytes())
    if not any(item.get("name") == "tokenizer.json" and item["digest"] == tokenizer_digest
               for item in original["layers"]):
        raise ValueError("Tag and original model manifests disagree on tokenizer.")
    tokenizer = Tokenizer.from_file(str(verify_blob(tokenizer_digest)))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer, {
        "local_model_digest": model_digest.removeprefix("sha256:"),
        "manifest_sha256": sha256(manifest).hexdigest(),
        "tokenizer_digest": tokenizer_digest,
        "tokenizer_vocab_size": tokenizer.get_vocab_size(),
        "renderer": config["renderer"],
    }


def plan_generations(questions):
    # An odd-sized Williams design uses its five rotations and their reversals.
    base = (0, 1, 4, 2, 3)
    offsets = [(shift, reverse) for shift in range(5) for reverse in (False, True)]
    offsets.extend(((0, False), (1, False)))
    plan = []
    for question, (shift, reverse) in zip(questions, offsets, strict=True):
        order = base[::-1] if reverse else base
        for position, index in enumerate(order, start=1):
            fmt = FORMATS[(index + shift) % len(FORMATS)]
            plan.append({
                "question_id": question["question_id"], "context_format": fmt,
                "execution_order": len(plan) + 1, "format_position": position,
                "category": question["category"],
            })
    return plan


def expected_request(question, context):
    return {
        "model": MODEL, "messages": [
            {"role": "system", "content": get_answer_prompt(PROMPT_VERSION)},
            {"role": "user", "content": f"[User Question]\n{question}\n\n[Evidence Context]\n{context}"},
        ], **GENERATION_SETTINGS,
    }


def measure_plan(questions, plan, tokenizer):
    questions_by_id = {entry["question_id"]: entry for entry in questions}
    measured = []
    for job in plan:
        entry = questions_by_id[job["question_id"]]
        question, context = entry["question"], entry["contexts"][job["context_format"]]
        request = expected_request(question, context)

        def capture(**kwargs):
            if kwargs != request:
                raise RuntimeError("Answer Generation request changed; review prompt and budget contract.")
            return SimpleNamespace(choices=[SimpleNamespace(
                finish_reason="stop", message=SimpleNamespace(content="Preflight capture"),
            )])

        generate_answer(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture))),
                        question, context, MODEL, PROMPT_VERSION)
        system, user = (message["content"].strip() for message in request["messages"])
        # Ollama v0.40.19 Gemma4Renderer, two text messages, no tools, thinking disabled.
        rendered = f"<bos><|turn>system\n{system}<turn|>\n<|turn>user\n{user}<turn|>\n<|turn>model\n"
        measured.append({
            **job, "context_chars": len(context), "context_bytes": len(context.encode("utf-8")),
            "context_tokens": len(tokenizer.encode(context, add_special_tokens=False).ids),
            "local_template_prompt_tokens": len(tokenizer.encode(rendered, add_special_tokens=False).ids),
        })
    return measured


def native_json(client, endpoint, body=None):
    response = client.get(endpoint) if body is None else client.post(endpoint, json=body)
    response.raise_for_status()
    return response.json()


def running_model_info(client, identity):
    models = native_json(client, "/api/ps")["models"]
    loaded = next((row for row in models if row.get("name") == MODEL), None)
    if loaded is None:
        raise RuntimeError(f"Ollama does not report a loaded runner for {MODEL}.")
    if loaded["digest"].removeprefix("sha256:") != identity["local_model_digest"] or loaded.get("runner") != "mlx":
        raise RuntimeError("Running model digest or runner differs from the local tokenizer manifest.")
    window = loaded.get("context_length")
    if type(window) is not int or window <= 0:
        raise RuntimeError("Ollama did not report an effective Context Window in /api/ps.")
    return window


def server_preflight(client, identity, required_window, keep_alive):
    version = native_json(client, "/api/version")["version"]
    tags = native_json(client, "/api/tags")["models"]
    installed = next((row for row in tags if row.get("name") == MODEL), None)
    if installed is None:
        raise RuntimeError(f"Ollama does not have the benchmark model installed: {MODEL}.")
    digest = installed["digest"].removeprefix("sha256:")
    if digest != identity["local_model_digest"]:
        raise RuntimeError("Installed server model digest differs from the local tokenizer manifest.")
    show = native_json(client, "/api/show", {"model": MODEL})
    if any(row.get("name") != MODEL for row in native_json(client, "/api/ps")["models"]):
        raise RuntimeError("Another Ollama model is loaded. Free its runner before this benchmark.")
    started = time.perf_counter()
    load = native_json(client, "/api/chat", {
        "model": MODEL, "messages": [], "stream": False, "keep_alive": keep_alive,
    })
    elapsed_ms = (time.perf_counter() - started) * 1000
    if load.get("done_reason") != "load" or load.get("message", {}).get("content") != "":
        raise RuntimeError("Empty Ollama chat request did not confirm a load-only operation.")
    window = running_model_info(client, identity)
    return {
        "server_url": str(client.base_url), "server_version": version, "server_model_digest": digest,
        "checked_at": datetime.now(SEOUL).isoformat(),
        "model_reported_max_context": show.get("model_info", {}).get("gemma4.context_length"),
        "effective_context_window": window, "required_context_window": required_window,
        "fits": window >= required_window, "load_request_wall_ms": elapsed_ms,
        "load_generation_count": 0, "initial_keep_alive": keep_alive,
    }


def run_generation(client, entry, job):
    question, context = entry["question"], entry["contexts"][job["context_format"]]
    expected = expected_request(question, context)
    response = None

    def capture(**kwargs):
        nonlocal response
        if kwargs != expected:
            raise RuntimeError("Unexpected Answer Generation request.")
        response = client.chat.completions.create(**kwargs)
        if not response.choices:
            raise ValueError("LLM returned no choices.")
        return response

    adapter = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture)))
    rubric = {name: entry[name] for name in (
        "answerability", "expected_answer", "required_facts", "required_citations",
        "required_limitations", "forbidden_claims", "expected_value_references", "metadata",
    )}
    (result,) = run_answer_benchmark(adapter, [{**rubric, "question": question, "context": context}], MODEL, PROMPT_VERSION)
    result.update(job)
    result["answer"] = result.pop("generated_answer")
    usage = getattr(response, "usage", None)
    result["prompt_tokens"] = getattr(usage, "prompt_tokens", None)
    result["completion_tokens"] = getattr(usage, "completion_tokens", None)
    result["finish_reason"] = response.choices[0].finish_reason if response and response.choices else None
    result["first_measured_response"] = job["execution_order"] == 1
    result["evaluation"] = {**dict.fromkeys(SCORES), "reason": result["error"]}
    return result


def summarize(plan, results):
    pairing = {job["question_id"]: {} for job in plan}
    planned_by_order = {job["execution_order"]: job for job in plan}
    completed = set()
    for result in results:
        order = result["execution_order"]
        if order in completed or any(result[key] != planned_by_order[order][key] for key in (
            "question_id", "context_format", "format_position", "category",
        )):
            raise ValueError(f"Result does not match paired plan: {order}")
        if any(result["evaluation"][key] is not None and type(result["evaluation"][key]) is not bool for key in SCORES):
            raise ValueError(f"Scores must be true, false or null: {order}")
        completed.add(order)
    for job in plan:
        pairing[job["question_id"]][job["context_format"]] = {
            "execution_order": job["execution_order"], "format_position": job["format_position"],
            "completed": job["execution_order"] in completed,
        }
    for result in results:
        pair = pairing[result["question_id"]][result["context_format"]]
        fields = ("error", "context_tokens", "prompt_tokens", "completion_tokens", "latency_ms")
        pair.update({field: result[field] for field in fields})
        pair["evaluation"] = {metric: result["evaluation"][metric] for metric in SCORES}

    def latency(items):
        values = sorted(row["latency_ms"] for row in items)
        return {"n": len(values), "mean": mean(values) if values else None,
                "p50": values[ceil(len(values) * 0.50) - 1] if values else None,
                "p95": values[ceil(len(values) * 0.95) - 1] if values else None}

    by_format = {}
    for fmt in FORMATS:
        group = [row for row in results if row["context_format"] == fmt]
        successful = [row for row in group if row["error"] is None]
        score_summary = {}
        for key in SCORES:
            count = _summarize_scores([row["evaluation"][key] for row in successful])
            score_summary[key] = {
                "rate": count["accuracy"], "evaluated_count": count["evaluated_count"],
                "true_count": count["correct_count"], "false_count": count["incorrect_count"],
                "unscored_or_not_applicable": count["pending_count"],
            }
        token_stats = {}
        for key in ("prompt_tokens", "completion_tokens"):
            values = [row[key] for row in successful if row[key] is not None]
            token_stats[key] = {"n": len(values), "mean": mean(values) if values else None}
        planned_count = sum(job["context_format"] == fmt for job in plan)
        overall = score_summary["overall_pass"]
        by_format[fmt] = {
            "planned_count": planned_count,
            "attempt_count": len(group), "success_count": len(successful),
            "generation_success_rate": len(successful) / len(group) if group else None,
            "overall_pass_rate_all_attempts": (
                overall["true_count"] / planned_count
                if len(group) == planned_count and overall["evaluated_count"] == len(successful) else None
            ),
            "semantic_scores": score_summary, "tokens_success": token_stats,
            "latency_success_ms": latency(successful),
            "steady_state_latency_success_ms": latency([
                row for row in successful if row["question_id"] != plan[0]["question_id"]
            ]),
        }
    return {"by_format": by_format, "paired_by_question": pairing,
            "first_measured_latency_ms": next((row["latency_ms"] for row in results if row["first_measured_response"]), None)}


def execute_run(client, questions, plan, manifest, output_dir, verify_server=None):
    entries = {e["question_id"]: e for e in questions}
    results = []
    manifest.update(status="running", error=None, result_count=0, started_at=datetime.now(SEOUL).isoformat())
    output_dir.mkdir(parents=True, exist_ok=False)
    save_json(output_dir / "run.json", manifest)
    save_json(output_dir / "results.json", results)
    try:
        for job in plan:
            result = run_generation(client, entries[job["question_id"]], job)
            results.append(result)
            save_json(output_dir / "results.json", results)
            if verify_server:
                verify_server(result)
        manifest["status"] = "completed"
    except BaseException as exc:
        manifest.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                        error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        manifest.update(completed_at=datetime.now(SEOUL).isoformat(), result_count=len(results))
        save_json(output_dir / "run.json", manifest)
        save_json(output_dir / "summary.json", summarize(plan, results))


def mock_transport(questions, plan):
    """Exercise the real OpenAI SDK serialization with three deterministic test cases."""
    entries = {e["question_id"]: e for e in questions}
    remaining = iter(plan)

    def handle(request):
        job = next(remaining)
        entry = entries[job["question_id"]]
        if request.url.path != "/v1/chat/completions" or json.loads(request.content) != expected_request(
            entry["question"], entry["contexts"][job["context_format"]]
        ):
            raise AssertionError("Unexpected SDK payload, including possible rubric leakage.")
        order = job["execution_order"]
        if order == 2:
            return httpx.Response(503, json={"error": {"message": "Injected mock API failure"}})
        payload = {
            "id": f"mock-{order}", "model": MODEL, "object": "chat.completion", "created": 0,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": " 모의 응답 "},
                         "finish_reason": "length" if order == 3 else "stop"}],
        }
        if order != 4:
            payload["usage"] = {"prompt_tokens": job["local_template_prompt_tokens"], "completion_tokens": 5,
                                "total_tokens": job["local_template_prompt_tokens"] + 5}
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Validate and measure locally without a server (default).")
    mode.add_argument("--check-server", action="store_true", help="Check the effective window using a load-only request.")
    mode.add_argument("--mock", action="store_true", help="Exercise all 60 requests with an offline SDK transport.")
    mode.add_argument("--run", action="store_true", help="Run 60 real generations after preflight passes.")
    mode.add_argument("--summarize", type=Path, metavar="RUN_DIR", help="Rebuild summary after human scoring.")
    parser.add_argument("--report", type=Path, help="Save the offline or server check report as JSON.")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    parser.add_argument("--server-url", default=SERVER, help="Base URL of a local Ollama instance.")
    args = parser.parse_args()

    if args.summarize:
        folder = args.summarize
        manifest = json.loads((folder / "run.json").read_bytes())
        results = json.loads((folder / "results.json").read_bytes())
        save_json(folder / "summary.json", summarize(manifest["plan"], results))
        print(folder / "summary.json")
        return

    url = urlsplit(args.server_url)
    if (url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.path not in ("", "/") or url.query or url.fragment or url.username is not None):
        parser.error("--server-url must be a loopback Ollama HTTP origin.")
    server_url = args.server_url.rstrip("/")

    dataset_bytes = DATASET.read_bytes()
    questions = load_verified_dataset(dataset_bytes)
    tokenizer, identity = load_tokenizer()
    plan = measure_plan(questions, plan_generations(questions), tokenizer)
    maximum = max(job["local_template_prompt_tokens"] for job in plan)
    required_window = maximum + GENERATION_SETTINGS["max_tokens"] + INPUT_HEADROOM
    run_mode = "mock" if args.mock else "live" if args.run else "check_server" if args.check_server else "check"
    manifest = {
        "mode": run_mode, "model": MODEL, "prompt_version": PROMPT_VERSION,
        **GENERATION_SETTINGS, "dataset": str(DATASET.relative_to(PROJECT)), "dataset_sha256": sha256(dataset_bytes).hexdigest(),
        "prompt_sha256": sha256(get_answer_prompt(PROMPT_VERSION).encode()).hexdigest(),
        "model_identity": identity, "server": None, "plan": plan,
        "question_count": len(questions), "planned_generation_count": len(plan),
        "category_counts": dict(Counter(q["category"] for q in questions)),
        "max_local_template_prompt_tokens": maximum, "input_headroom_tokens": INPUT_HEADROOM,
        "required_context_window": required_window,
    }
    if args.check_server or args.run:
        try:
            with httpx.Client(base_url=server_url, timeout=120, trust_env=False) as native:
                manifest["server"] = server_preflight(native, identity, required_window, "10m" if args.run else "30s")
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            manifest["server_preflight_error"] = f"{type(exc).__name__}: {exc}"
            if args.report:
                save_json(args.report, manifest)
            raise SystemExit(f"Ollama preflight could not verify model and window: {exc}. Zero evaluation generations.") from exc
    if args.report:
        save_json(args.report, manifest)
    if manifest["server"] is not None and not manifest["server"]["fits"]:
        raise SystemExit(f"Effective Context Window {manifest['server']['effective_context_window']:,} < "
                         f"required {required_window:,} tokens. Zero evaluation generations.")
    if not (args.mock or args.run):
        print(f"{len(questions)} questions, {len(plan)} verified contexts. Max rendered prompt: {maximum:,}. "
              f"Required window with output and headroom: {required_window:,} tokens.")
        return

    timestamp = datetime.now(SEOUL).strftime("%Y%m%d_%H%M%S_%f")
    manifest["run_id"] = ("mock_" if args.mock else "") + timestamp
    output = args.output_root / manifest["run_id"]
    transport = mock_transport(questions, plan) if args.mock else None
    with httpx.Client(base_url=server_url, timeout=120, trust_env=False) as native, OpenAI(
        base_url=server_url + "/v1", api_key="ollama", max_retries=0,
        http_client=httpx.Client(transport=transport, timeout=180, trust_env=False),
    ) as client:
        def verify_server(result):
            window = manifest["server"]["effective_context_window"]
            count = result["prompt_tokens"]
            if count is not None and count + GENERATION_SETTINGS["max_tokens"] > window:
                raise RuntimeError("Reported input usage plus output reservation exceeds the verified Context Window.")
            if result["execution_order"] in (1, len(plan)) and running_model_info(native, identity) != window:
                raise RuntimeError("The Ollama Context Window changed during the benchmark.")

        print(f"Saving {run_mode} run to {output}", flush=True)
        execute_run(client, questions, plan, manifest, output, verify_server if args.run else None)
    print(f"Saved {output / 'summary.json'}")


if __name__ == "__main__":
    main()
