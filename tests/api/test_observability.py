import json
import logging
from collections import deque
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from uvicorn.protocols.http.h11_impl import RequestResponseCycle

from src.api import main
from src.services import agent_service

from .support import ANSWER, PRIVATE_ROW, PRIVATE_SQL, QUESTION, assert_error


ASK = "/api/v1/ask"
LOGGER = "uvicorn.error.gameops"


def application_records(caplog):
    return [record for record in caplog.records if record.name == LOGGER]


def test_success_logs_correlate_request_and_distinguish_http_and_agent_time(
    monkeypatch, caplog, api_app, api_client, graph,
):
    http_clock = Mock(side_effect=[20.0, 20.5])
    agent_clock = Mock(side_effect=[10.0, 10.125])
    monkeypatch.setattr(main, "time", SimpleNamespace(perf_counter=http_clock))
    monkeypatch.setattr(agent_service, "time", SimpleNamespace(perf_counter=agent_clock))
    api_app.state.agent_service = agent_service.AgentService(graph)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        response = api_client.post(ASK, json={"question": QUESTION})

    assert response.status_code == 200
    request_id = response.headers["x-request-id"]
    assert response.json()["elapsed_ms"] == 125
    records = application_records(caplog)
    assert [(record.levelname, record.getMessage()) for record in records] == [
        ("INFO", f"request_started request_id={request_id} method=POST"),
        ("INFO", f"agent_completed request_id={request_id} route=sql elapsed_ms=125"),
        ("INFO", f"request_completed request_id={request_id} method=POST status_code=200 elapsed_ms=500"),
    ]
    assert http_clock.call_count == agent_clock.call_count == 2
    log_text = "\n".join(record.getMessage() for record in records)
    for private in (QUESTION, ANSWER, PRIVATE_SQL, PRIVATE_ROW):
        assert private.strip() not in log_text


def test_handled_error_logs_http_status_for_the_same_request(caplog, api_app, api_client, graph):
    api_app.state.agent_service = agent_service.AgentService(graph)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        response = api_client.post(ASK, json={"question": QUESTION, "private": PRIVATE_ROW})
    request_id = assert_error(response, 422, "VALIDATION_ERROR", "Request validation failed.")
    started, completed = application_records(caplog)
    assert started.getMessage() == f"request_started request_id={request_id} method=POST"
    assert completed.getMessage().startswith(
        f"request_completed request_id={request_id} method=POST status_code=422 elapsed_ms="
    )
    assert all(PRIVATE_ROW not in record.getMessage() for record in (started, completed))
    graph.invoke.assert_not_called()


def test_unhandled_error_log_uses_type_and_id_without_exception_text(
    monkeypatch, caplog, api_app, api_client, graph,
):
    clock = Mock(side_effect=[20.0, 20.25])
    monkeypatch.setattr(main, "time", SimpleNamespace(perf_counter=clock))
    graph.invoke.side_effect = RuntimeError(f"{QUESTION} {ANSWER} {PRIVATE_SQL} {PRIVATE_ROW}")
    api_app.state.agent_service = agent_service.AgentService(graph)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        response = api_client.post(ASK, json={"question": QUESTION})

    request_id = assert_error(response, 500, "INTERNAL_ERROR", "An internal server error occurred.")
    started, failed = application_records(caplog)
    assert started.getMessage() == f"request_started request_id={request_id} method=POST"
    assert failed.levelname == "ERROR"
    assert failed.getMessage() == (
        f"request_failed request_id={request_id} method=POST exception_type=RuntimeError elapsed_ms=250"
    )
    assert failed.exc_info is None
    for private in (QUESTION, ANSWER, PRIVATE_SQL, PRIVATE_ROW):
        assert private.strip() not in failed.getMessage()


@pytest.mark.anyio
async def test_uvicorn_does_not_log_or_receive_the_original_http_exception(api_app, graph, caplog):
    secret = "SYNTHETIC_INTERNAL_SECRET_DO_NOT_LOG"
    graph.invoke.side_effect = RuntimeError(secret)
    api_app.state.agent_service = agent_service.AgentService(graph)
    messages = iter([
        {"type": "http.request", "body": json.dumps({"question": QUESTION}).encode(), "more_body": False},
    ])
    sent = deque()
    cycle = SimpleNamespace(
        scope={
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.5"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": ASK, "raw_path": ASK.encode(), "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
        },
        logger=logging.getLogger("uvicorn.error"),
        response_started=False, response_complete=False, disconnected=False,
        transport=Mock(),
    )

    async def receive():
        return next(messages, {"type": "http.disconnect"})

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.start":
            cycle.response_started = True
        elif not message.get("more_body", False):
            cycle.response_complete = True

    cycle.receive = receive
    cycle.send = send
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        await RequestResponseCycle.run_asgi(cycle, api_app)

    start = sent.popleft()
    assert start["type"] == "http.response.start"
    assert start["status"] == 500
    body = b"".join(message["body"] for message in sent)
    assert secret.encode() not in body
    request_id = json.loads(body)["request_id"]
    assert (b"x-request-id", request_id.encode()) in start["headers"]
    assert "exception_type=RuntimeError" in caplog.text
    assert f"request_failed request_id={request_id}" in caplog.text
    assert secret not in caplog.text
    assert not [record for record in caplog.records if record.name == "uvicorn.error"]
    cycle.transport.close.assert_not_called()
