"""Observe the production Graph without replaying any node or request."""

from contextlib import ExitStack, contextmanager
import json
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from sqlalchemy import event

from scripts.end_to_end_preflight import INPUT_BUDGET, IntegrityError, digest, error_record, require


class GraphTrace:
    def __init__(self):
        self.reset()

    def reset(self):
        self.stage = None
        self.substage = None
        self.nodes = {}
        self.operations = {}
        self.requests = []
        self.state = {}
        self.error = None

    def observe(self, name, operation, before=None, after=None, *, node=False):
        def wrapped(*args, **kwargs):
            record = {"status": "started"}
            previous = self.stage
            previous_substage = self.substage
            self.substage = name
            if node:
                self.stage = name
                self.nodes[name] = record
            else:
                self.operations.setdefault(name, []).append(record)
            started = perf_counter()
            try:
                if before is not None:
                    record.update(before(*args, **kwargs))
                value = operation(*args, **kwargs)
                if node:
                    self.state.update(value)
                if after is not None:
                    record.update(after(value))
                record["status"] = "success"
                return value
            except Exception as error:
                record.update(status="failed", error=error_record(error))
                if node:
                    self.error = {"stage": name, **record["error"]}
                raise
            finally:
                record["seconds"] = perf_counter() - started
                self.stage = previous
                self.substage = previous_substage

        return wrapped

    def model_calls(self, stage=None):
        return [request for request in self.requests if request["kind"] == "generation"
                and (stage is None or request["stage"] == stage)]


class ObservedTransport(httpx.BaseTransport):
    """Capture physical completion requests, including those sent by the SDK."""

    def __init__(self, trace, transport=None, *, can_generate=False):
        self.trace = trace
        self.transport = transport if transport is not None else httpx.HTTPTransport(retries=0)
        self.can_generate = can_generate

    def handle_request(self, request):
        path = request.url.path
        if request.method == "POST":
            body = json.loads(request.read())
            if path == "/api/chat":
                require(body.get("messages") == [] and body.get("stream") is False,
                        "Only the production empty-message load is allowed on the native chat endpoint.")
                kind = "model_load"
            else:
                require(path == "/v1/chat/completions" and self.can_generate,
                        "Completion transport was opened outside authorized live evaluation.")
                kind = "generation"
        else:
            body, kind = None, "runtime_check"

        record = {"stage": self.trace.stage, "substage": self.trace.substage,
                  "kind": kind, "path": path, "request": body}
        self.trace.requests.append(record)
        started = perf_counter()
        try:
            response = self.transport.handle_request(request)
            try:
                response.read()
                record["http_status"] = response.status_code
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    record["response"] = payload
                if kind == "model_load" and response.is_success:
                    require(isinstance(payload, dict) and payload.get("done_reason") == "load",
                            "Ollama did not identify the empty-message request as model load.")
                return response
            except BaseException:
                response.close()
                raise
        except Exception as error:
            record["error"] = error_record(error)
            if isinstance(error, httpx.TransportError):
                record["error"]["environment_error"] = True
            raise
        finally:
            record["seconds"] = perf_counter() - started

    def close(self):
        self.transport.close()


def _timed_patch(stack, trace, module, name, label, **kwargs):
    stack.enter_context(patch.object(
        module, name, trace.observe(label, getattr(module, name), **kwargs)
    ))


@contextmanager
def observe_graph(trace, service, engine, tokenizer, client, native, runtime):
    """Wrap the real node bindings and narrowly scoped internal calls.

    The benchmark runs one question at a time in a dedicated process. All
    bindings and engine events are restored when the benchmark exits.
    """
    from src.agent import answer_node, graph, router_node, sql_generation_node
    from src.agent import sql_node
    from src.rag import retrieval_ranking, retriever
    from src.sql_tool import sql_executor

    with ExitStack() as stack:
        for name in ("router_node", "sql_generation_node", "sql_node", "rag_node", "answer_node"):
            _timed_patch(stack, trace, graph, name, name.removesuffix("_node"), node=True)

        _timed_patch(stack, trace, router_node, "classify_route", "router_generation",
                     before=lambda **kwargs: {"question": kwargs["question"]})
        _timed_patch(stack, trace, sql_generation_node, "generate_sql", "text_to_sql",
                     before=lambda **kwargs: {"question": kwargs["question"]},
                     after=lambda value: {"sql": value})
        _timed_patch(stack, trace, sql_executor, "validate_sql", "sql_validator",
                     after=lambda value: {"normalized_sql": value})
        _timed_patch(stack, trace, sql_node, "execute_read_query", "sql_executor",
                     before=lambda engine, query: {"generated_sql": query})
        _timed_patch(stack, trace, answer_node, "fit_answer_evidence_budget", "evidence_processing",
                     before=lambda **kwargs: {"input_budget": kwargs["input_budget"]},
                     after=lambda value: {"evidence": value})
        _timed_patch(stack, trace, answer_node, "validate_answer_evidence", "evidence_validation",
                     after=lambda value: {"result": value})
        _timed_patch(stack, trace, answer_node, "generate_answer", "answer_generation",
                     before=lambda **kwargs: {"context": kwargs["context"]},
                     after=lambda value: {"raw_answer": value})
        _timed_patch(stack, trace, answer_node, "render_answer_with_provenance", "provenance",
                     before=lambda **kwargs: {"raw_answer": kwargs["answer"]},
                     after=lambda value: {"final_answer": value})

        original_runtime_check = answer_node.verify_answer_runtime

        def check_runtime(*args, **kwargs):
            try:
                actual = original_runtime_check(*args, **kwargs)
            except (ValueError, RuntimeError) as error:
                raise IntegrityError(str(error)) from error
            require(all(getattr(actual, key) == runtime[key] for key in (
                "model", "model_digest", "runner", "server_version", "context_window",
            )), "Answer runtime differs from the verified evaluation runtime.")
            return actual

        stack.enter_context(patch.object(answer_node, "verify_answer_runtime",
                                       trace.observe("answer_runtime_check", check_runtime)))
        _timed_patch(stack, trace, service, "search", "rag_search",
                     before=lambda question, top_k: {"question": question, "top_k": top_k},
                     after=lambda value: {"documents": value})
        _timed_patch(stack, trace, service.embedding_model, "encode_query", "rag_query_embedding")
        _timed_patch(stack, trace, service.reranker_model, "predict", "rag_predict",
                     after=lambda scores: {"scores": scores.tolist()})
        numpy = retrieval_ranking.np
        observe_dot = trace.observe("dense_dot_product", numpy.dot,
                                    after=lambda scores: {"scores": scores.tolist()})
        stack.enter_context(patch.object(retrieval_ranking, "np",
                                         SimpleNamespace(dot=observe_dot, argsort=numpy.argsort)))
        _timed_patch(stack, trace, retriever, "rank_document_indices", "dense_ranking",
                     after=lambda indices: {"indices": indices})
        _timed_patch(stack, trace, retriever, "rerank_documents", "rag_reranking",
                     before=lambda **kwargs: {"candidates": [doc.source_key for doc in kwargs["candidate_documents"]]},
                     after=lambda docs: {"ranked": [doc.source_key for doc in docs]})

        def record_select(conn, cursor, statement, parameters, context, executemany):
            validator = last(trace, "sql_validator")
            if trace.stage == "sql" and statement == validator.get("normalized_sql"):
                trace.operations.setdefault("sql_dispatched", []).append({"statement": statement})

        event.listen(engine, "before_cursor_execute", record_select)
        stack.callback(event.remove, engine, "before_cursor_execute", record_select)
        yield graph.create_agent_graph(client, service, engine, answer_tokenizer=tokenizer, runtime_client=native)


def last(trace, name):
    records = trace.operations.get(name)
    return records[-1] if records else {}


def _choice(request):
    response = request.get("response", {})
    choices = response.get("choices")
    return choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}


def _content(choice):
    message = choice.get("message")
    return message.get("content") if isinstance(message, dict) else None


def build_trace(trace, tokenizer):
    from src.agent.context_budget import count_answer_input_tokens

    state = trace.state
    result = state.get("sql_result")
    generated = last(trace, "text_to_sql")
    validated = last(trace, "sql_validator")
    executed = last(trace, "sql_executor")
    sql_calls = trace.model_calls("sql_generation")
    raw_sql = None
    if sql_calls:
        content = _content(_choice(sql_calls[-1]))
        try:
            payload = json.loads(content) if content is not None else None
        except (ValueError, TypeError):
            payload = None
        if isinstance(payload, dict):
            raw_sql = payload.get("sql")

    generation_status = state.get("sql_generation_status")
    execution_status = state.get("sql_execution_status")
    sql_status = execution_status or {
        "rejected": "rejected", "failed": "generation_failed", "success": "not_executed",
    }.get(generation_status, "generation_failed" if "sql_generation" in trace.nodes else "not_requested")

    search = last(trace, "rag_search")
    reranking = last(trace, "rag_reranking")
    candidates = reranking.get("candidates")
    index_order = last(trace, "dense_ranking").get("indices")
    dense_scores = last(trace, "dense_dot_product").get("scores")
    rerank_scores = last(trace, "rag_predict").get("scores")
    ranked = reranking.get("ranked")
    dense_rows = None
    if candidates is not None:
        dense_rows = [
            {"source_key": key, "rank": index + 1,
             "score": dense_scores[index_order[index]] if dense_scores is not None and index_order is not None else None}
            for index, key in enumerate(candidates)
        ]
    rerank_rows = None
    if ranked is not None:
        scores_by_key = dict(zip(candidates, rerank_scores)) if rerank_scores is not None else {}
        rerank_rows = [{"source_key": key, "rank": index + 1, "score": scores_by_key.get(key)}
                       for index, key in enumerate(ranked)]

    answer_calls = trace.model_calls("answer")
    completion = answer_calls[-1] if answer_calls else {}
    choice = _choice(completion)
    messages = completion.get("request", {}).get("messages")
    response = completion.get("response", {})
    usage = response.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    model_content = _content(choice)
    answer = last(trace, "answer_generation")
    fitted = last(trace, "evidence_processing")
    evidence = fitted.get("evidence")
    original = answer.get("raw_answer")
    final = state.get("final_answer")
    local_tokens = None
    token_error = None
    if messages is not None:
        try:
            local_tokens = count_answer_input_tokens(tokenizer.tokenizer, messages)
        except (ValueError, TypeError) as error:
            token_error = error_record(error)
    output_limited = choice.get("finish_reason") == "length"
    graph_error = trace.error
    if final is not None and original is not None:
        answer_status = "success"
    elif output_limited:
        answer_status = "output_limit_exceeded"
    elif answer:
        answer_status = "failed"
    elif fitted.get("status") == "success" and evidence is None:
        answer_status = "insufficient_input_budget"
    else:
        answer_status = "not_reached"

    durations = {key: sum(row.get("seconds", 0) for row in rows)
                 for key, rows in trace.operations.items() if key != "sql_dispatched"}
    if validated.get("status") == "success" and "sql_executor" in durations:
        durations["sql_execution_after_validation"] = durations["sql_executor"] - durations["sql_validator"]
    for request in trace.requests:
        if request["kind"] in {"model_load", "generation"}:
            key = f"http.{request['stage']}.{request['kind']}"
            durations[key] = durations.get(key, 0.0) + request["seconds"]

    actual = {
        "router": {"question": last(trace, "router_generation").get("question"),
                   "route": state.get("route"), "sql_question": state.get("sql_question"),
                   "rag_question": state.get("rag_question"),
                   "status": trace.nodes.get("router", {}).get("status", "not_reached"),
                   "generation_calls": len(trace.model_calls("router"))},
        "sql": {
            "status": sql_status, "question": generated.get("question"),
            "model_sql": raw_sql, "generated_sql": state.get("sql_query"),
            "generation_status": generation_status, "generation_calls": len(sql_calls),
            "generation_error": generated.get("error"),
            "validator_status": validated.get("status", "not_run"),
            "validation_error": validated.get("error"),
            "normalized_sql": validated.get("normalized_sql"),
            "dispatched_sql": last(trace, "sql_dispatched").get("statement"),
            "execution_status": execution_status, "execution_error": executed.get("error") if execution_status != "validation_failed" else None,
            "result": result, "returned_row_count": len(result.rows) if result is not None else None,
            "executor_truncated": result.truncated if result is not None else None,
        },
        "rag": {
            "question": search.get("question"), "top_k": search.get("top_k"),
            "dense_candidates": dense_rows, "reranked_candidates": rerank_rows,
            "documents": state.get("rag_documents", search.get("documents")),
            "status": ("no_documents" if search.get("status") == "success" and not search.get("documents")
                       else search.get("status", "not_requested")),
            "error": search.get("error"),
        },
        "evidence": {
            "processed": evidence, "candidate_context": evidence.prepared.context if evidence else None,
            "answer_context": answer.get("context") if messages is not None else None,
            "validation": last(trace, "evidence_validation").get("result"),
            "input_budget": fitted.get("input_budget"),
            "local_input_tokens": local_tokens, "local_token_error": token_error,
            "server_input_tokens": usage.get("prompt_tokens"),
            "fits_input_budget": local_tokens <= INPUT_BUDGET if local_tokens is not None else None,
        },
        "answer": {
            "status": answer_status, "request": completion.get("request"),
            "response_model": response.get("model"),
            "model_message_content": model_content,
            "model_message_sha256": digest(model_content) if isinstance(model_content, str) else None,
            "raw_answer": original, "final_answer": final,
            "finish_reason": choice.get("finish_reason"), "output_limit_exceeded": output_limited,
            "usage": usage, "inference_http_seconds": completion.get("seconds"),
            "server_eval_duration_nanoseconds": response.get("eval_duration"),
            "error": (answer.get("error") or graph_error) if answer_status != "success" else None,
        },
        "nodes": trace.nodes, "requests": trace.requests,
        "operation_seconds": durations,
        "calls": {
            "router_generation": len(trace.model_calls("router")),
            "text_to_sql_generation": len(sql_calls),
            "answer_generation": len(answer_calls),
            "generation": len(trace.model_calls()),
            "provenance_generation": sum(call["stage"] == "answer" for call in trace.model_calls()
                                         if call.get("substage") == "provenance"),
            "model_load_requests": sum(req["kind"] == "model_load" for req in trace.requests),
            "rag_query_embedding": len(trace.operations.get("rag_query_embedding", [])),
            "rag_reranker": len(trace.operations.get("rag_predict", [])),
        },
        "environment_error": bool(graph_error and graph_error["environment_error"])
                             or any(row.get("error", {}).get("environment_error", False)
                                 for records in (*trace.operations.values(), trace.requests)
                                 for row in records),
    }
    return actual


def execute_question(graph, trace, question, tokenizer):
    trace.reset()
    started = perf_counter()
    try:
        # The caller passes a string. No grading item is in graph state or closure.
        trace.state.update(graph.invoke({"question": question}))
        completed = True
    except Exception as error:
        completed = False
        if trace.error is None:
            trace.error = {"stage": "graph", **error_record(error)}
    seconds = perf_counter() - started
    actual = build_trace(trace, tokenizer)
    return {"graph_completed": completed, "graph_seconds": seconds, "error": trace.error, "actual": actual}
