from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

from src.api.dependencies import get_agent_service
from src.services.agent_service import AgentBusyError, AgentService

from .support import PRIVATE_ROW, QUESTION, assert_error


ASK = "/api/v1/ask"
CLIENT_ID = "12345678-1234-4234-8234-123456789abc"


@pytest.mark.parametrize(
    ("status", "code", "message", "headers"),
    [
        (400, "BAD_REQUEST", "Bad request.", {"X-Fixture": "retained"}),
        (401, "HTTP_ERROR", "HTTP request failed.", {"WWW-Authenticate": "Bearer"}),
        (418, "HTTP_ERROR", "HTTP request failed.", {"X-Fixture": "retained"}),
        (503, "SERVICE_NOT_READY", "Service is not ready.", {"Retry-After": "1"}),
    ],
)
def test_http_exception_keeps_status_and_compatible_headers(api_app, api_client, status, code, message, headers):
    @api_app.get("/audit-http-error")
    async def endpoint():
        raise HTTPException(status, detail=PRIVATE_ROW, headers={**headers, "X-ReQuEsT-Id": CLIENT_ID})

    response = api_client.get("/audit-http-error", headers={"X-Request-ID": CLIENT_ID})

    server_id = assert_error(response, status, code, message)
    assert server_id != UUID(CLIENT_ID)
    assert response.headers.get_list("X-Request-ID") == [str(server_id)]
    for key, value in headers.items():
        assert response.headers[key] == value
    assert PRIVATE_ROW not in response.text


@pytest.mark.parametrize(
    ("method", "path", "status", "code", "message"),
    [
        ("GET", "/missing-audit-route", 404, "NOT_FOUND", "Resource not found."),
        ("GET", ASK, 405, "METHOD_NOT_ALLOWED", "Method not allowed."),
    ],
)
def test_router_errors_keep_request_id_and_allow_header(api_client, method, path, status, code, message):
    response = api_client.request(method, path, headers={"X-Request-ID": CLIENT_ID})
    assert assert_error(response, status, code, message) != UUID(CLIENT_ID)
    if status == 405:
        assert response.headers["Allow"] == "POST"


@pytest.mark.parametrize("failure_kind", ["invalid-fields", "invalid-json"])
def test_validation_error_omits_original_body_and_keeps_id(api_app, api_client, graph, failure_kind):
    api_app.state.agent_service = AgentService(graph)
    if failure_kind == "invalid-fields":
        response = api_client.post(
            ASK, json={"question": QUESTION, "private": PRIVATE_ROW}, headers={"X-Request-ID": CLIENT_ID},
        )
    else:
        response = api_client.post(
            ASK, content=f'{{"question":"{PRIVATE_ROW}"', headers={
                "Content-Type": "application/json", "X-Request-ID": CLIENT_ID,
            },
        )
    assert assert_error(response, 422, "VALIDATION_ERROR", "Request validation failed.") != UUID(CLIENT_ID)
    assert PRIVATE_ROW not in response.text
    assert QUESTION not in response.text
    graph.invoke.assert_not_called()


@pytest.mark.parametrize(
    ("error_type", "status", "code", "message"),
    [
        (AgentBusyError, 503, "AGENT_BUSY", "Agent is already running."),
        (RuntimeError, 500, "INTERNAL_ERROR", "An internal server error occurred."),
    ],
)
def test_dependency_failure_keeps_middleware_id(api_app, api_client, error_type, status, code, message):
    ids_seen = []

    async def fail_dependency(request: Request):
        ids_seen.append(request.state.request_id)
        raise error_type(PRIVATE_ROW)

    api_app.dependency_overrides[get_agent_service] = fail_dependency
    response = api_client.post(ASK, json={"question": QUESTION}, headers={"X-Request-ID": CLIENT_ID})

    server_id = assert_error(response, status, code, message)
    assert ids_seen == [server_id]
    assert server_id != UUID(CLIENT_ID)
    assert PRIVATE_ROW not in response.text


def test_internal_error_does_not_escape_even_when_server_exceptions_are_enabled(api_app):
    failure = RuntimeError(PRIVATE_ROW)

    async def fail_dependency():
        raise failure

    api_app.dependency_overrides[get_agent_service] = fail_dependency
    with TestClient(api_app, raise_server_exceptions=True) as client:
        response = client.post(ASK, json={"question": QUESTION})
    assert_error(response, 500, "INTERNAL_ERROR", "An internal server error occurred.")
    assert PRIVATE_ROW not in response.text


@pytest.mark.parametrize(
    ("header", "value", "expected"),
    [("Content-Type", "text/plain", "application/json"), ("Content-Length", "0", None)],
)
def test_forwarded_headers_cannot_override_the_json_representation(api_app, api_client, header, value, expected):
    @api_app.get("/audit-header-conflict")
    async def endpoint():
        raise HTTPException(400, detail=PRIVATE_ROW, headers={header: value, "X-Fixture": "retained"})

    response = api_client.get("/audit-header-conflict")
    assert response.headers["X-Fixture"] == "retained"
    assert response.headers[header] == (expected if expected is not None else str(len(response.content)))
    assert_error(response, 400, "BAD_REQUEST", "Bad request.")


def test_invalid_http_exception_header_does_not_replace_the_original_status(api_app, api_client):
    @api_app.get("/audit-unencodable-header")
    async def endpoint():
        raise HTTPException(400, detail=PRIVATE_ROW, headers={"X-Fixture": "한글"})

    response = api_client.get("/audit-unencodable-header")
    assert PRIVATE_ROW not in response.text
    assert_error(response, 400, "BAD_REQUEST", "Bad request.")


def test_undecodable_json_body_returns_bad_request_without_invoking_agent(api_app, api_client, graph):
    api_app.state.agent_service = AgentService(graph)
    response = api_client.post(
        ASK, content=b'{"question":"\xff"}', headers={"Content-Type": "application/json"},
    )
    assert_error(response, 400, "BAD_REQUEST", "Bad request.")
    graph.invoke.assert_not_called()


@pytest.mark.anyio
async def test_error_drops_framing_encoding_hop_by_hop_and_malformed_headers(api_app):
    discarded = {
        "CoNnEcTiOn": "keep-alive, X-Per-Hop",
        "X-Per-Hop": "discarded",
        "Keep-Alive": "timeout=1",
        "Transfer-Encoding": "chunked",
        "Content-Encoding": "gzip",
        "Content-Digest": "unused",
        "Trailer": "X-Fixture",
        "Invalid Header": "fixture",
        "X-Multiline": "bad\r\nline",
        "Upgrade": "fixture",
    }

    @api_app.get("/audit-framing")
    async def endpoint():
        raise HTTPException(
            503, detail=PRIVATE_ROW,
            headers={**discarded, "Retry-After": "1", "X-Fixture": "résumé"},
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api_app), base_url="http://testserver",
    ) as client:
        response = await client.get("/audit-framing")
    assert_error(response, 503, "SERVICE_NOT_READY", "Service is not ready.")
    assert not {header.lower() for header in discarded} & set(response.headers)
    assert response.headers["Retry-After"] == "1"
    assert (b"x-fixture", b"r\xe9sum\xe9") in response.headers.raw


@pytest.mark.parametrize(
    ("status", "header", "value"),
    [
        (307, "Location", "/health"),
        (416, "Content-Range", "bytes */500"),
        (426, "Upgrade", "HTTP/2.0"),
    ],
)
def test_error_preserves_headers_with_status_specific_meaning(api_app, status, header, value):
    @api_app.get("/audit-http-semantics")
    async def endpoint():
        raise HTTPException(status, detail=PRIVATE_ROW, headers={header: value})

    with TestClient(api_app, follow_redirects=False) as client:
        response = client.get("/audit-http-semantics")
    assert_error(response, status, "HTTP_ERROR", "HTTP request failed.")
    assert response.headers[header] == value
    if status == 426:
        assert response.headers["Connection"] == "Upgrade"


@pytest.mark.parametrize("status", [103, 204, 205, 304])
def test_status_without_body_keeps_request_id_and_metadata(api_app, api_client, status):
    @api_app.get("/audit-empty-response")
    async def endpoint():
        raise HTTPException(
            status, detail=PRIVATE_ROW,
            headers={"Content-Length": "20", "Content-Type": "text/plain", "ETag": '"fixture"'},
        )

    response = api_client.get("/audit-empty-response")
    assert response.status_code == status
    assert response.content == b""
    assert UUID(response.headers["X-Request-ID"]).version == 4
    assert response.headers["ETag"] == '"fixture"'
    assert "Content-Type" not in response.headers
    if status == 205:
        assert response.headers["Content-Length"] == "0"
    else:
        assert "Content-Length" not in response.headers
