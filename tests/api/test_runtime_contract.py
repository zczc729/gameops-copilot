import json
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from src.api import lifespan as lifecycle
from src.api.config import APISettings

from .support import QUESTION, assert_error


@pytest.mark.parametrize(
    ("request_windows", "fit_called", "answer_called"),
    [
        pytest.param([4096], False, False, id="changed-since-startup"),
        pytest.param([8192, 16384], True, False, id="changed-before-generation"),
        pytest.param([8192, 8192], True, True, id="stable-8192"),
    ],
)
def test_api_enforces_startup_context_through_the_real_graph(
    api_app, monkeypatch, request_windows, fit_called, answer_called,
):
    answer_node = import_module("src.agent.answer_node")
    api_app.router.lifespan_context = lifecycle.lifespan
    settings = APISettings()
    tokenizer = SimpleNamespace(model_digest="a" * 64, runner="mlx", tokenizer=object())
    windows = iter([8192, *request_windows])
    native_calls = []

    def runtime_response(request):
        path = request.url.path
        native_calls.append((request.method, path))
        if path == "/api/chat":
            assert request.method == "POST" and json.loads(request.content)["messages"] == []
            return httpx.Response(200, json={"done": True, "done_reason": "load"})
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.21"})
        assert path == "/api/ps"
        return httpx.Response(200, json={"models": [{
            "name": "gemma4:e4b", "digest": tokenizer.model_digest, "runner": "mlx",
            "context_length": next(windows),
        }]})

    def native_client(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(runtime_response), **kwargs)

    sdk = Mock()
    route = json.dumps({"route": "rag", "sql_question": None, "rag_question": QUESTION})
    sdk.chat.completions.create.side_effect = [
        SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=content))])
        for content in (route, "합성 최종 답변")
    ]
    fit = Mock(return_value=SimpleNamespace(prepared=SimpleNamespace(context="합성 근거")))
    validate = Mock(return_value=SimpleNamespace(valid=True))
    render = Mock(side_effect=lambda *, answer, evidence: answer)
    monkeypatch.setattr(answer_node, "fit_answer_evidence_budget", fit)
    monkeypatch.setattr(answer_node, "validate_answer_evidence", validate)
    monkeypatch.setattr(answer_node, "render_answer_with_provenance", render)

    monkeypatch.setattr(lifecycle, "load_api_settings", lambda: settings)
    monkeypatch.setattr(lifecycle, "create_llm_client", lambda **_: nullcontext(sdk))
    monkeypatch.setattr(lifecycle, "httpx", SimpleNamespace(Client=native_client))
    monkeypatch.setattr(lifecycle, "load_answer_tokenizer", lambda: tokenizer)
    monkeypatch.setattr(lifecycle, "create_sql_reader_engine", Mock())
    monkeypatch.setattr(lifecycle, "create_rag_reader_engine", Mock())
    monkeypatch.setattr(lifecycle, "verify_reader_connection", Mock())
    monkeypatch.setattr(lifecycle, "create_rag_search_service", Mock(return_value=Mock(
        **{"search.return_value": []}
    )))

    with TestClient(api_app, raise_server_exceptions=True) as client:
        assert client.get("/ready").status_code == 200
        response = client.post("/api/v1/ask", json={"question": QUESTION})
        if answer_called:
            assert response.status_code == 200
            assert response.json()["answer"] == "합성 최종 답변"
        else:
            assert_error(response, 500, "INTERNAL_ERROR", "An internal server error occurred.")

    assert fit.call_count == validate.call_count == int(fit_called)
    assert render.call_count == int(answer_called)
    if fit_called:
        assert fit.call_args.kwargs["input_budget"] == 6080
        assert fit.call_args.kwargs["legacy_context"] is True
    assert sdk.chat.completions.create.call_count == 1 + int(answer_called)
    assert native_calls == [
        ("POST", "/api/chat"), ("GET", "/api/version"), ("GET", "/api/ps"),
        ("POST", "/api/chat"), ("GET", "/api/version"), ("GET", "/api/ps"),
        *([("GET", "/api/version"), ("GET", "/api/ps")] if len(request_windows) == 2 else []),
    ]
    assert next(windows, None) is None
