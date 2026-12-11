from concurrent.futures import ThreadPoolExecutor
import logging
from threading import Event

import pytest

from src.agent.answer_context import prepare_answer_context
from src.agent.evidence_processor import process_answer_evidence
from src.api.main import app as production_app
from src.api.schemas import AskResponse
from src.services import agent_service
from src.services.agent_service import AgentService
from src.sql_tool.sql_executor import SQLExecutionResult

from .support import ANSWER, PRIVATE_ROW, PRIVATE_SQL, QUESTION, WAIT_SECONDS, assert_error


@pytest.fixture
def answer_evidence(graph):
    state = {
        "route": "sql",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": SQLExecutionResult(
            ["private_output_alias"], [{"private_output_alias": 7}], False,
            "SELECT COUNT(*) AS private_output_alias FROM ops.v_stage_attempt_details WHERE stage_code = '1-1'",
        ),
    }
    evidence = process_answer_evidence(prepare_answer_context(state))
    graph.invoke.return_value["answer_evidence"] = evidence
    return evidence


@pytest.mark.parametrize("route", ["sql", "both", "rag"])
def test_ask_uses_only_final_evidence_and_retains_answer_and_request_id(
    api_app, api_client, graph, answer_evidence, route,
):
    graph.invoke.return_value["route"] = route
    api_app.state.agent_service = AgentService(graph)

    response = api_client.post("/api/v1/ask", json={"question": QUESTION})
    assert response.status_code == 200
    body = response.json()
    assert body["request_id"] == response.headers["x-request-id"]
    assert body["answer"] == ANSWER
    assert body["route"] == route
    assert PRIVATE_ROW not in response.text and PRIVATE_SQL not in response.text
    assert "private_output_alias" not in response.text and "stage_code" not in response.text
    chart = AskResponse.model_validate_json(response.content).visualization
    if route == "rag":
        assert chart is None
    else:
        assert chart.type == "kpi"
        assert chart.data[0].value == 7
        assert chart.source_views == ("ops.v_stage_attempt_details",)
    graph.invoke.assert_called_once_with({"question": QUESTION})


def test_expected_omission_returns_answer_without_error_log(api_app, api_client, graph, answer_evidence, caplog):
    answer_evidence.prepared.sql_evidence.status = "execution_failed"
    api_app.state.agent_service = AgentService(graph)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error.gameops"):
        response = api_client.post("/api/v1/ask", json={"question": QUESTION})
    assert response.status_code == 200
    assert response.json()["answer"] == ANSWER
    assert response.json()["visualization"] is None
    assert "visualization_build_failed" not in caplog.text
    graph.invoke.assert_called_once()


def test_visualization_internal_error_logs_only_safe_diagnostic_and_unlocks(
    api_app, api_client, graph, answer_evidence, caplog, monkeypatch,
):
    api_app.state.agent_service = AgentService(graph)
    with monkeypatch.context() as patch:
        def fail(evidence):
            assert evidence is answer_evidence
            raise RuntimeError(f"{PRIVATE_SQL} {PRIVATE_ROW} {QUESTION}")

        patch.setattr(agent_service, "build_visualization", fail)
        with caplog.at_level(logging.WARNING, logger="uvicorn.error.gameops"):
            response = api_client.post("/api/v1/ask", json={"question": QUESTION})
    assert response.status_code == 200
    assert response.json()["answer"] == ANSWER
    assert response.json()["visualization"] is None
    assert response.json()["request_id"] == response.headers["x-request-id"]
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING] == [
        "visualization_build_failed route=sql",
    ]
    for content in (PRIVATE_SQL, PRIVATE_ROW, QUESTION, "RuntimeError"):
        assert content not in response.text
        assert content not in caplog.text
    graph.invoke.assert_called_once()
    recovery = api_client.post("/api/v1/ask", json={"question": QUESTION})
    assert recovery.status_code == 200
    assert recovery.json()["visualization"]["type"] == "kpi"
    assert graph.invoke.call_count == 2


def test_lock_holds_through_visualization_and_uses_graph_only_timing(
    api_app, api_client, graph, answer_evidence, monkeypatch,
):
    start = Event()
    release = Event()
    original = agent_service.build_visualization

    def blocked(evidence):
        start.set()
        assert release.wait(WAIT_SECONDS)
        return original(evidence)

    times = iter([1.0, 1.125])
    monkeypatch.setattr(agent_service, "time", type("Clock", (), {"perf_counter": staticmethod(lambda: next(times))}))
    monkeypatch.setattr(agent_service, "build_visualization", blocked)
    api_app.state.agent_service = AgentService(graph)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(api_client.post, "/api/v1/ask", json={"question": QUESTION})
        try:
            assert start.wait(WAIT_SECONDS)
            busy = api_client.post("/api/v1/ask", json={"question": QUESTION})
            assert_error(busy, 503, "AGENT_BUSY", "Agent is already running.")
            graph.invoke.assert_called_once()
        finally:
            release.set()
        response = future.result(timeout=WAIT_SECONDS)
    assert response.status_code == 200
    assert response.json()["elapsed_ms"] == 125
    assert response.json()["visualization"]["type"] == "kpi"


def test_production_openapi_response_declares_required_nullable_visualization():
    schema = production_app.openapi()
    component = schema["components"]["schemas"]
    ask = component["AskResponse"]
    visualization = ask["properties"]["visualization"]
    variants = [part for part in visualization["anyOf"] if "discriminator" in part][0]
    assert variants["discriminator"]["propertyName"] == "type"
    assert set(variants["discriminator"]["mapping"]) == {"kpi", "bar", "line", "table"}
    assert {"type": "null"} in visualization["anyOf"]
    assert "visualization" in ask["required"]
    assert "visualization" not in component["ErrorResponse"]["properties"]
    route = schema["paths"]["/api/v1/ask"]["post"]["responses"]
    assert route["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/AskResponse")
