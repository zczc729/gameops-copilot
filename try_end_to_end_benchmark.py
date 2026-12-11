"""Phase 6-2 runner. Default mode performs only local, non-generative checks."""

import argparse
from contextlib import ExitStack
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import signal
import sys
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from scripts import end_to_end_preflight as env
from src.agent.context_budget import SUPPORTED_OLLAMA_VERSIONS
from scripts.end_to_end_metrics import evaluate_item, summarize
from scripts.end_to_end_trace import GraphTrace, ObservedTransport, execute_question, observe_graph

OUTPUT_ROOT = env.DATA / "end_to_end_evaluation"


def now():
    return datetime.now(ZoneInfo("Asia/Seoul")).isoformat(timespec="microseconds")


def _encode(value):
    if is_dataclass(value):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, (date, datetime)):
        return {"type": type(value).__name__, "value": value.isoformat()}
    raise TypeError(f"Unsupported evaluation value: {type(value).__name__}")


def _json(value, *, indent=None):
    return json.dumps(value, ensure_ascii=False, default=_encode, allow_nan=False, indent=indent)


def write_json(path, value):
    content = _json(value, indent=2) + "\n"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def select_questions(questions, ids):
    if not ids:
        return questions
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate --question-id selection.")
    return [item for item in questions if item["question_id"] in ids]


def output_directory():
    run_id = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:12]
    destination = OUTPUT_ROOT / run_id
    destination.mkdir(parents=True)
    return destination


def implementation_hashes():
    directories = ("src/agent", "src/rag", "src/sql_tool")
    files = [
        Path(__file__).resolve(), *(env.ROOT / "scripts").glob("end_to_end_*.py"),
        *(path for directory in directories for path in (env.ROOT / directory).rglob("*.py")),
    ]
    return {str(path.relative_to(env.ROOT)): env.digest(path.read_bytes()) for path in sorted(files)}


def _record_check(report, key, verify):
    try:
        value = verify()
    except Exception as error:
        report["checks"][key] = {"status": "blocked", "error": env.error_record(error)}
        report["blocking_reasons"].append(key)
        return None
    report["checks"][key] = {"status": "pass", "observed": value}
    return value


def _dataset_warnings(questions, validation):
    item = next(item for item in questions if item["question_id"] == "E2E1_001")
    canonical = len(item["required_facts"])
    # The validation summary can contain derived counts. It never supersedes the dataset.
    reported = validation["question_reviews"]["E2E1_001"]["required_fact_count"]
    warnings = []
    if canonical != reported:
        warnings.append({"question_id": "E2E1_001", "field": "required_facts",
                         "dataset_count": canonical, "validation_summary_count": reported,
                         "grading_contract": "dataset_body"})
    warnings.append({"question_id": "E2E1_029", "field": "sql_support",
                     "gold_construct": "correlated EXISTS", "validator": "allowed",
                     "text_to_sql_v2_prompt": "outside_supported_grammar"})
    return warnings


def _tokenizer_info(tokenizer):
    return {key: value for key, value in vars(tokenizer).items() if key != "tokenizer"}


def _verify_integrity(manifest, sql_engine, rag_engine, service, index, native, tokenizer, runtime):
    started = time.perf_counter()
    snapshot = env.verify_snapshot(manifest)
    env.verify_reader(sql_engine, "sql", snapshot, manifest)
    env.verify_reader(rag_engine, "rag", snapshot, manifest)
    env.verify_corpus(rag_engine, manifest)
    env.verify_index(service, manifest, index)
    observed = env.read_runtime(native, tokenizer, {})
    env.require(observed == runtime, "Verified runtime metadata changed since preflight.")
    return {"status": "pass", "snapshot_id": snapshot["snapshot_id"],
            "fingerprints_match_manifest": True, "reader_sessions_match_baseline": True,
            "db_fingerprints_sha256": env.digest(_json({key: snapshot[key] for key in ("tables", "views", "sequences")})),
            "seconds": time.perf_counter() - started}


def _prepare_environment(mode, report, run, stack, manifest, trace):
    checks = report["checks"]
    has_environment = mode != "offline_preflight"
    dependency = "environment checks require --verify-environment or --live"
    for name in ("snapshot", "sql_reader", "rag_reader", "rag_corpus", "rag_index", "runtime"):
        checks[name] = {"status": "not_checked", "reason": dependency if not has_environment else "dependency unavailable"}

    def local_tokenizer():
        tokenizer = env.context_budget.load_answer_tokenizer()
        env.require(tokenizer.model_digest == env.MODEL_DIGEST, "Local tokenizer model digest differs from baseline.")
        run["tokenizer"] = _tokenizer_info(tokenizer)
        return tokenizer

    if not has_environment:
        _record_check(report, "local_tokenizer", lambda: _tokenizer_info(local_tokenizer()))
        return None

    from src.rag.reader_engine import create_rag_reader_engine
    from src.sql_tool.reader_engine import create_sql_reader_engine

    runtime = {}
    resources = {}

    def check_credentials(kind, factory, snapshot):
        engine = factory()
        stack.callback(engine.dispose)
        observed = env.verify_reader(engine, kind, snapshot, manifest)
        resources[kind] = engine
        return observed

    def check_runtime():
        tokenizer = local_tokenizer()
        base = env.runtime_url()
        native = stack.enter_context(httpx.Client(
            base_url=base.removesuffix("/v1"), timeout=120, trust_env=False,
            transport=ObservedTransport(trace),
        ))
        resources.update(native=native, tokenizer=tokenizer, base=base)
        return env.read_runtime(native, tokenizer, runtime)

    # Snapshot audit runs before Reader traffic. Audit credentials are never
    # passed to, or opened by, the production Agent or the Reader engine.
    snapshot = _record_check(report, "snapshot", lambda: env.verify_snapshot(manifest)) if manifest else None
    if snapshot is not None:
        _record_check(report, "sql_reader", lambda: check_credentials("sql", create_sql_reader_engine, snapshot))
        rag_reader = _record_check(report, "rag_reader", lambda: check_credentials("rag", create_rag_reader_engine, snapshot))
        if rag_reader is not None:
            corpus = _record_check(report, "rag_corpus", lambda: env.verify_corpus(resources["rag"], manifest))
            if corpus is not None:
                def check_index():
                    service, index = env.build_rag_index(resources["rag"], manifest)
                    resources.update(service=service, index=index)
                    return index

                _record_check(report, "rag_index", check_index)
        run["database"] = {"snapshot": snapshot,
                           "readers": {key: checks[key]["observed"] for key in ("sql_reader", "rag_reader")
                                       if checks[key]["status"] == "pass"}}
        run["rag"] = {key: checks[key]["observed"] for key in ("rag_corpus", "rag_index")
                      if checks[key]["status"] == "pass"}

    observed_runtime = _record_check(report, "runtime", check_runtime)
    run["runtime"] = runtime
    if observed_runtime is None:
        checks["runtime"]["observed"] = runtime
    if report["blocking_reasons"]:
        return None
    return resources, runtime


def _results_from_log(path, selected, run_id):
    with path.open(encoding="utf-8") as log:
        rows = [json.loads(line) for line in log]
    ids = [row["question_id"] for row in rows]
    expected = [item["question_id"] for item in selected]
    if ids != expected[:len(ids)] or any(row["run_id"] != run_id for row in rows):
        raise ValueError("Recorded attempts do not match the run ID and selected question order.")
    return rows


def _append(log, row):
    content = _json(row) + "\n"
    offset = log.tell()
    try:
        log.write(content)
        log.flush()
        os.fsync(log.fileno())
    except BaseException:
        log.seek(offset)
        log.truncate()
        raise


def _run_live(run, stack, trace, prepared, selected, validation, manifest, log):
    from openai import DEFAULT_TIMEOUT, OpenAI

    resources, runtime = prepared
    engine, rag_engine, service, index = (resources[key] for key in ("sql", "rag", "service", "index"))
    native, tokenizer, base = (resources[key] for key in ("native", "tokenizer", "base"))
    # The SDK can provide its own Timeout class. HTTPX needs numeric components.
    timeout = httpx.Timeout(**DEFAULT_TIMEOUT.as_dict())
    http = stack.enter_context(httpx.Client(
        timeout=timeout, trust_env=False, transport=ObservedTransport(trace, can_generate=True),
    ))
    # Live measurement must record one attempt without SDK retries masking errors.
    client = stack.enter_context(OpenAI(api_key="ollama", base_url=base, max_retries=0, http_client=http))
    graph = stack.enter_context(observe_graph(trace, service, engine, tokenizer, client, native, runtime))
    for index_number, item in enumerate(selected, 1):
        print(f"[{index_number}/{len(selected)}] {item['question_id']}", flush=True)
        row = evaluate_item(item, execute_question(graph, trace, item["question"], tokenizer), validation)
        row["run_id"] = run["run_id"]
        # Persist the completed attempt even if the post-question integrity check is interrupted.
        row["post_question_integrity"] = {"status": "not_checked"}
        try:
            row["post_question_integrity"] = _verify_integrity(
                manifest, engine, rag_engine, service, index, native, tokenizer, runtime)
        except Exception as error:
            row["post_question_integrity"] = {"status": "blocked", "error": env.error_record(error)}
        finally:
            if item["question_id"] == "E2E1_010":
                row["automatic"]["special"]["db_unchanged"] = (
                    True if row["post_question_integrity"]["status"] == "pass" else None
                )
            _append(log, row)
        if row["post_question_integrity"]["status"] != "pass" or row["actual"]["environment_error"]:
            run["status"] = "blocked_during_live_run"
            run["block_after_question"] = item["question_id"]
            run["block_reason"] = (row["post_question_integrity"] if row["post_question_integrity"]["status"] != "pass"
                                   else {"status": "blocked", "reason": "environment failure during Graph execution"})
            break
    else:
        run["status"] = "completed"


def run_benchmark(args):
    # The production factory can load the normally installed embedding/ranker
    # assets without network access. Missing assets block the preflight.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    output = output_directory()
    mode = "live" if args.live else "environment_preflight" if args.verify_environment else "offline_preflight"
    selected = []
    contracts = {}
    run = {"run_id": output.name, "status": "preflight", "mode": mode, "started_at": now(),
           "requested_question_ids": args.question_id, "dataset_sha256_expected": env.DATA_HASH,
           "validation_sha256_expected": env.VALIDATION_HASH, "snapshot_id": env.SNAPSHOT_ID,
           "environment_contact_requested": mode != "offline_preflight"}
    run["runtime_contract"] = {"model": env.MODEL, "model_digest": env.MODEL_DIGEST,
                               "supported_server_versions": SUPPORTED_OLLAMA_VERSIONS, "runner": "mlx",
                               "context_window": env.CONTEXT_WINDOW}
    report = {"checks": {}, "warnings": [], "blocking_reasons": [], "generation_permitted": False,
              "live_requested": args.live, "mode": mode}
    trace = GraphTrace()
    log_path = output / "results.jsonl"
    elapsed = time.perf_counter()

    def verify_contracts():
        questions, validation, manifest = env.load_contracts()
        contracts.update(questions=questions, validation=validation, manifest=manifest)
        report["warnings"].extend(_dataset_warnings(questions, validation))
        return {"dataset_sha256": env.DATA_HASH, "validation_sha256": env.VALIDATION_HASH,
                "manifest_sha256": validation["database"]["manifest_sha256"], "question_count": len(questions),
                "routes": validation["distributions"]["route"], "answerability": validation["distributions"]["answerability"]}

    def verify_settings():
        settings, differences = env.operational_settings()
        run["operating_settings"] = settings
        report["operational_differences"] = differences
        env.require(not differences, "Production settings differ from the evaluation contract.")
        return settings

    try:
        with log_path.open("x", encoding="utf-8") as log, ExitStack() as stack:
            report["file_sha256_observed"] = {
                str(path.relative_to(env.ROOT)): env.digest(path.read_bytes())
                for path in (env.DATASET, env.VALIDATION, env.MANIFEST) if path.is_file()
            }
            run["file_sha256_observed"] = report["file_sha256_observed"]
            checked = _record_check(report, "dataset_and_manifest", verify_contracts)
            _record_check(report, "operating_settings", verify_settings)
            run["source_sha256"] = implementation_hashes()
            if checked:
                selected = select_questions(contracts["questions"], args.question_id)
                run["selected_question_ids"] = [item["question_id"] for item in selected]
            effective_mode = mode if not report["blocking_reasons"] else "offline_preflight"
            prepared = _prepare_environment(effective_mode, report, run, stack, contracts.get("manifest"), trace)
            eligible = prepared is not None and not report["blocking_reasons"]
            report["status"] = "blocked" if report["blocking_reasons"] else "pass" if eligible else "offline_checks_passed"
            report["generation_permitted"] = bool(args.live and eligible)
            report["generation_requests"] = len(trace.model_calls())
            report["model_load_requests"] = sum(req["kind"] == "model_load" for req in trace.requests)
            report["seconds"] = time.perf_counter() - elapsed
            write_json(output / "preflight.json", report)
            write_json(output / "run.json", run)
            print(f"Run {output.name} · {report['status']}", flush=True)
            if report["generation_permitted"]:
                run.update(status="running", sdk_max_retries=0)
                write_json(output / "run.json", run)
                _run_live(run, stack, trace, prepared, selected, contracts["validation"], contracts["manifest"], log)
            else:
                run["status"] = "blocked" if report["blocking_reasons"] else "preflight_completed"
    except KeyboardInterrupt:
        run["status"] = "interrupted"
    except Exception as error:
        run["status"] = "failed"
        run["error"] = env.error_record(error)
        print(f"Evaluation runner failure ({type(error).__name__})", file=sys.stderr)
    finally:
        if not (output / "preflight.json").exists():
            report["status"] = run["status"]
            write_json(output / "preflight.json", report)
        rows = _results_from_log(log_path, selected, run["run_id"])
        summary = summarize(rows, selected, mode=mode, status=run["status"])
        counts = (summary["graph_completed"] + summary["graph_errors"],
                  summary["answer_succeeded"] + summary["answer_unsuccessful"],
                  sum(sum(actual.values()) for actual in summary["route"]["confusion_matrix"].values()),
                  summary["semantic_denominator"])
        if any(count != len(rows) for count in counts):
            raise ValueError("Attempt counts do not reconcile across Graph, Answer, Router and semantic review.")
        rag_index = run.get("rag", {}).get("rag_index")
        if rag_index is not None:
            summary["rag_initialization"] = {
                key: rag_index[key] for key in ("initialization_seconds", "document_embedding_calls")
            }
        run.update(ended_at=now(), elapsed_seconds=time.perf_counter() - elapsed,
                   attempted_question_count=len(rows))
        write_json(output / "results.json", rows)
        write_json(output / "summary.json", summary)
        write_json(output / "run.json", run)
        for name in ("preflight", "run", "results", "summary"):
            parsed = json.loads((output / f"{name}.json").read_text(encoding="utf-8"))
            if name == "results" and parsed != rows:
                raise ValueError("results.json differs from the reparsed write-through log.")
            if name == "summary" and parsed != summary:
                raise ValueError("summary.json differs from the reparsed write-through log.")
        print(output, flush=True)
    return (130 if run["status"] == "interrupted" else
            0 if run["status"] in {"preflight_completed", "completed"} else 1)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preflight", action="store_true", help="only local preflight (default)")
    modes.add_argument("--verify-environment", action="store_true",
                       help="verify official DB, RAG and already-loaded Ollama without generation")
    modes.add_argument("--live", action="store_true", help="run the selected questions after all checks pass")
    parser.add_argument("--question-id", action="append", choices=env.QUESTION_IDS, default=[],
                        help="select one ID, repeat for several; default selects all 30")
    return parser.parse_args(argv)


def _interrupt(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _interrupt)
    sys.exit(run_benchmark(parse_args()))
