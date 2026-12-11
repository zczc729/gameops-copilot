from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from fastapi import Request

from src.api.dependencies import get_agent_service
from src.api.schemas import AskResponse
from src.services.agent_service import AgentService

from .support import ANSWER, PRIVATE_ROW, PRIVATE_SQL, QUESTION, WAIT_SECONDS, assert_error


ASK = "/api/v1/ask"


def test_health_succeeds_without_service(api_app, api_client):
    assert not hasattr(api_app.state, "agent_service")
    response = api_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert UUID(response.headers["x-request-id"]).version == 4


def test_ready_succeeds_with_registered_service(api_app, api_client, graph):
    api_app.state.agent_service = AgentService(graph)
    response = api_client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    graph.invoke.assert_not_called()


@pytest.mark.parametrize("state_is_none", [False, True], ids=["missing", "none"])
@pytest.mark.parametrize("endpoint", ["/ready", ASK])
def test_service_unavailable(api_app, api_client, state_is_none, endpoint):
    if state_is_none:
        api_app.state.agent_service = None

    if endpoint == ASK:
        response = api_client.post(ASK, json={"question": QUESTION})
    else:
        response = api_client.get("/ready")
    assert_error(response, 503, "SERVICE_NOT_READY", "Service is not ready.")


@pytest.mark.parametrize("route", ["sql", "rag", "both"])
def test_ask_serializes_only_public_result_fields(api_app, api_client, graph, route):
    graph.invoke.return_value["route"] = route
    api_app.state.agent_service = AgentService(graph)
    response = api_client.post(ASK, json={"question": f"  {QUESTION}\n"})
    assert response.status_code == 200
    answer = AskResponse.model_validate_json(response.content)
    assert response.json() == {
        "request_id": response.headers["x-request-id"],
        "status": "completed",
        "route": route,
        "answer": ANSWER,
        "elapsed_ms": answer.elapsed_ms,
        "visualization": None,
    }
    assert answer.request_id.version == 4
    assert PRIVATE_SQL not in response.text
    assert PRIVATE_ROW not in response.text
    graph.invoke.assert_called_once_with({"question": QUESTION})


@pytest.mark.parametrize(
    "payload",
    [{"question": ""}, {"question": " "}, {"question": 5}, {}, {"question": "가" * 1001},
     {"question": QUESTION, "private": PRIVATE_ROW}],
    ids=["empty", "blank", "number", "missing", "too-long", "extra"],
)
def test_invalid_input_never_runs_graph(api_app, api_client, graph, payload):
    api_app.state.agent_service = AgentService(graph)
    response = api_client.post(ASK, json=payload)
    assert_error(response, 422, "VALIDATION_ERROR", "Request validation failed.")
    graph.invoke.assert_not_called()


def test_request_id_is_new_each_time_and_visible_on_request_state(api_app, api_client, graph):
    ids_seen = []
    service = AgentService(graph)

    async def capture_id(request: Request):
        ids_seen.append(request.state.request_id)
        return service

    api_app.dependency_overrides[get_agent_service] = capture_id
    supplied = "12345678-1234-4234-8234-123456789abc"
    ids_returned = []
    for _ in range(2):
        response = api_client.post(ASK, json={"question": QUESTION}, headers={"X-Request-ID": supplied})
        assert response.status_code == 200
        request_id = UUID(response.headers["X-Request-ID"])
        assert response.headers.get_list("X-Request-ID") == [str(request_id)]
        assert response.json()["request_id"] == str(request_id)
        assert request_id.version == 4
        assert str(request_id) != supplied
        ids_returned.append(request_id)

    assert ids_seen == ids_returned
    assert len(set(ids_returned)) == 2
    assert graph.invoke.call_count == 2


def test_busy_request_rejected_while_health_and_ready_remain_responsive(
    api_app, api_client, blocking_graph,
):
    api_app.state.agent_service = AgentService(blocking_graph)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(api_client.post, ASK, json={"question": "first"})
        try:
            assert blocking_graph.entered.wait(WAIT_SECONDS)
            assert api_client.get("/health").json() == {"status": "ok"}
            assert api_client.get("/ready").json() == {"status": "ready"}
            for question in ("busy", "still busy"):
                response = api_client.post(ASK, json={"question": question})
                assert_error(response, 503, "AGENT_BUSY", "Agent is already running.")
            assert blocking_graph.calls == [{"question": "first"}]
        finally:
            blocking_graph.release.set()
        assert first.result(timeout=WAIT_SECONDS).status_code == 200

    assert api_client.post(ASK, json={"question": "after release"}).status_code == 200
    assert blocking_graph.max_active == 1
    assert blocking_graph.calls == [{"question": "first"}, {"question": "after release"}]


def test_unexpected_graph_error_returns_sanitized_500_and_allows_next_request(api_app, api_client, graph):
    graph.invoke.side_effect = [RuntimeError(PRIVATE_ROW), graph.invoke.return_value]
    api_app.state.agent_service = AgentService(graph)
    response = api_client.post(ASK, json={"question": QUESTION})
    assert_error(response, 500, "INTERNAL_ERROR", "An internal server error occurred.")
    assert PRIVATE_ROW not in response.text
    assert QUESTION not in response.text
    assert api_client.post(ASK, json={"question": QUESTION}).status_code == 200
    assert graph.invoke.call_count == 2
