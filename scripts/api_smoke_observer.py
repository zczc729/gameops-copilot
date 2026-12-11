"""Metadata-only CPython monitoring for the real Uvicorn smoke test."""

from dataclasses import asdict
import json
import os
import runpy
import sys
import time

import httpx
from langgraph.pregel.main import Pregel
from openai import DefaultHttpxClient
from sqlalchemy.engine import Engine
from uvicorn.protocols.http.h11_impl import H11Protocol

from src.agent.answer_provenance import build_sql_provenance
from src.agent.context_budget import verify_answer_runtime
from src.api.lifespan import create_agent_graph, create_rag_search_service
from src.api.routes import ask
from src.rag.service_factory import embed_documents, create_bge_m3_model, create_reranker_model
from src.sql_tool.sql_executor import execute_read_query

# The observer installs no wrappers and passes no alternate dependencies to Uvicorn.
monitor = sys.monitoring
events = monitor.events
tool = monitor.PROFILER_ID
path, port, origin = sys.argv[1:]
fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
active_id = None
stages = {512: "router", 1024: "text_to_sql", 2048: "answer"}

targets = {
    function.__code__: name
    for function, name in (
        (ask, "ask"),
        (Pregel.invoke, "graph"),
        (verify_answer_runtime, "runtime"),
        (httpx.Client._send_single_request, "ollama"),
        (DefaultHttpxClient._send_single_request, "ollama"),
        (H11Protocol.connection_lost, "connection_lost"),
        (create_agent_graph, "compile_graph"),
        (create_rag_search_service, "rag_service"),
        (create_bge_m3_model, "embedding_model"),
        (create_reranker_model, "reranker_model"),
        (embed_documents, "embed_documents"),
        (execute_read_query, "sql_query"),
        (Engine.dispose, "dispose_engine"),
        (httpx.Client.close, "close_client"),
        (httpx.Client.__exit__, "close_client"),
        (DefaultHttpxClient.close, "close_client"),
        (DefaultHttpxClient.__exit__, "close_client"),
    )
}


def emit(name, phase, **fields):
    record = {"event": name, "phase": phase, "monotonic_ns": time.monotonic_ns(), **fields}
    os.write(fd, (json.dumps(record, ensure_ascii=False) + "\n").encode())


def observe(code, phase, frame, value=None):
    global active_id
    name = targets[code]
    loc = frame.f_locals
    fields = {}
    if name == "ask":
        request = loc["request"]
        fields = {"request_id": str(request.state.request_id), "client_port": request.client.port}
    elif name == "graph":
        # The only application caller is AgentService.run, inside its acquired Lock.
        request = frame.f_back.f_back.f_locals["request"]
        request_id = str(request.state.request_id)
        fields = {"request_id": request_id}
        if phase == "start":
            active_id = request_id
        else:
            active_id = None
        if phase == "return" and isinstance(value, dict):
            fields.update(route=value.get("route"), sql_status=value.get("sql_execution_status"),
                          sql_generation_status=value.get("sql_generation_status"))
    elif name == "connection_lost":
        protocol = loc["self"]
        cycle = getattr(protocol, "cycle", None)
        if not cycle or not protocol.client or phase != "start":
            return
        fields = {"client_port": protocol.client[1], "response_complete": cycle.response_complete}
    elif name == "ollama":
        request = loc["request"]
        if request.url.host != "127.0.0.1" or request.url.port != 11435:
            return
        fields = {"path": request.url.path, "method": request.method, "request_id": active_id,
                  "origin": f"{request.url.scheme}://{request.url.host}:{request.url.port}",
                  "trust_env": loc["self"].trust_env,
                  "transport_module": code.co_filename.split("/")[-2]}
        if request.url.path == "/v1/chat/completions":
            payload = json.loads(request.content)
            fields.update(stage=stages.get(payload.get("max_tokens"), "unknown"),
                          model=payload.get("model"), max_tokens=payload.get("max_tokens"),
                          temperature=payload.get("temperature"), reasoning_effort=payload.get("reasoning_effort"))
        if phase == "return":
            fields["http_status"] = value.status_code
    elif name == "runtime" and phase == "return":
        fields = {"request_id": active_id, "runtime": asdict(value)}
    elif name == "dispose_engine":
        fields = {"role": loc["self"].url.username}
    elif name == "close_client":
        url = str(loc["self"].base_url).rstrip("/")
        if url not in {origin, origin + "/v1"}:
            return
        fields = {"base_url": url, "is_closed": loc["self"].is_closed}
    elif name == "compile_graph" and phase == "start":
        client = loc["client"]
        fields = {"sdk_max_retries": client.max_retries, "sdk_timeout": client.timeout,
                  "sdk_base_url": str(client.base_url), "native_base_url": str(loc["runtime_client"].base_url),
                  "native_timeout": loc["runtime_client"].timeout.connect,
                  "sdk_transport_observer_bound": client._client._send_single_request.__func__.__code__ in targets,
                  "sdk_trust_env": client._client.trust_env,
                  "context_window": loc["expected_answer_context_window"]}
    elif name == "embed_documents" and phase == "return":
        fields = {"source_keys": [doc.source_key for doc in loc["documents"]], "shape": list(value.shape)}
    elif name == "sql_query":
        fields["request_id"] = active_id
    if phase == "unwind":
        fields["exception_type"] = type(value).__name__
    emit(name, phase, **fields)


def started(code, offset):
    observe(code, "start", sys._getframe(1))


# PY_UNWIND is a global event. Filter it before accessing the Python frame.
def unwind(code, offset, error):
    if code in targets:
        observe(code, "unwind", sys._getframe(1), error)


def returned(code, offset, value):
    frame = sys._getframe(1)
    if code is build_sql_provenance.__code__:
        evidence = frame.f_locals["evidence"]
        emit("provenance", "return", request_id=active_id, sql_views=value,
             sql_status=evidence.prepared.sql_evidence.status,
             rag_source_keys=[doc.source_key for doc in evidence.rag_metadata])
    else:
        observe(code, "return", frame, value)


monitor.use_tool_id(tool, "gameops-api-smoke")
monitor.register_callback(tool, events.PY_START, started)
monitor.register_callback(tool, events.PY_UNWIND, unwind)
monitor.register_callback(tool, events.PY_RETURN, returned)
for code in targets:
    monitor.set_local_events(tool, code, events.PY_START | events.PY_RETURN)
monitor.set_local_events(tool, build_sql_provenance.__code__, events.PY_RETURN)
monitor.set_events(tool, events.PY_UNWIND)
sys.argv = ["uvicorn", "src.api.main:app", "--host", "127.0.0.1", "--port", port,
            "--workers", "1", "--http", "h11"]
runpy.run_module("uvicorn", run_name="__main__")
