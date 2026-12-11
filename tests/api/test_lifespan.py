from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import lifespan as lifecycle
from src.api.config import APISettings
from src.api.main import app as production_app
from src.services.agent_service import AgentService


STARTUP = [
    "settings", "openai.create", "openai.enter", "native.create", "native.enter",
    "tokenizer", "warmup", "warmup.status", "runtime.verify", "sql.create",
    "sql.verify", "rag.create", "rag.verify", "rag.service", "graph", "agent.service",
]
CLEANUP = [
    ("rag.create", "rag.dispose"),
    ("sql.create", "sql.dispose"),
    ("native.enter", "native.exit"),
    ("openai.enter", "openai.exit"),
]


@pytest.fixture
def resources(monkeypatch):
    timeline = []
    settings = APISettings(ollama_base_url="https://ollama.example:11435", llm_timeout=37.25)
    runtime = SimpleNamespace(context_window=8192)
    fake = SimpleNamespace(
        app=FastAPI(lifespan=production_app.router.lifespan_context),
        settings=settings,
        runtime=runtime,
        tokenizer=object(),
        openai=object(),
        native=Mock(),
        response=Mock(),
        sql=Mock(),
        rag=Mock(),
        retrieval=object(),
        graph=Mock(),
        calls={},
        timeline=timeline,
        cleanup_registration_states=[],
    )
    fake.failure_at = None
    fake.failure = RuntimeError("synthetic startup failure")

    def record(name, return_value=None):
        def call(*args, **kwargs):
            timeline.append(name)
            if name == fake.failure_at:
                raise fake.failure
            if name in {cleanup for _, cleanup in CLEANUP}:
                fake.cleanup_registration_states.append(getattr(fake.app.state, "agent_service", None))
            return return_value

        spy = Mock(side_effect=call)
        fake.calls[name] = spy
        return spy

    def acquire_context(name, value):
        enter = record(f"{name}.enter", value)
        exit_resource = record(f"{name}.exit", False)

        class ResourceContext:
            def __enter__(self):
                return enter()

            def __exit__(self, exc_type, error, traceback):
                return exit_resource(exc_type, error, traceback)

        return ResourceContext()

    fake.native.post = record("warmup", fake.response)
    fake.response.raise_for_status = record("warmup.status")
    fake.sql.dispose = record("sql.dispose")
    fake.rag.dispose = record("rag.dispose")
    real_service = AgentService(fake.graph)
    replacements = {
        "load_api_settings": record("settings", settings),
        "create_llm_client": record("openai.create", acquire_context("openai", fake.openai)),
        "load_answer_tokenizer": record("tokenizer", fake.tokenizer),
        "verify_answer_runtime": record("runtime.verify", runtime),
        "create_sql_reader_engine": record("sql.create", fake.sql),
        "create_rag_reader_engine": record("rag.create", fake.rag),
        "create_rag_search_service": record("rag.service", fake.retrieval),
        "create_agent_graph": record("graph", fake.graph),
        "AgentService": record("agent.service", real_service),
    }
    for name, factory in replacements.items():
        monkeypatch.setattr(lifecycle, name, factory)

    native_client = record("native.create", acquire_context("native", fake.native))
    monkeypatch.setattr(lifecycle, "httpx", SimpleNamespace(Client=native_client))
    sql_verify = record("sql.verify")
    rag_verify = record("rag.verify")
    def verify_reader(engine, role):
        verifiers = {fake.sql: sql_verify, fake.rag: rag_verify}
        verifiers[engine](engine, role)

    monkeypatch.setattr(lifecycle, "verify_reader_connection", verify_reader)
    return fake


def test_startup_wireup_uses_one_graph_and_cleans_up_in_reverse_order(resources):
    fake = resources
    calls = fake.calls
    assert getattr(fake.app.state, "agent_service", None) is None

    with TestClient(fake.app):
        assert fake.timeline == STARTUP
        assert fake.app.state.settings is fake.settings
        assert isinstance(fake.app.state.agent_service, AgentService)
        assert fake.app.state.agent_service.graph is fake.graph

    for stage in STARTUP:
        assert calls[stage].call_count == 1
    calls["openai.create"].assert_called_once_with(
        base_url="https://ollama.example:11435/v1", api_key="ollama", timeout=37.25, max_retries=0, trust_env=False,
    )
    calls["native.create"].assert_called_once_with(
        base_url="https://ollama.example:11435", timeout=37.25, trust_env=False,
    )
    calls["warmup"].assert_called_once_with(
        "/api/chat", json={"model": "gemma4:e4b", "messages": [], "stream": False, "keep_alive": "5m"},
    )
    calls["runtime.verify"].assert_called_once_with(client=fake.native, answer_tokenizer=fake.tokenizer)
    calls["sql.verify"].assert_called_once_with(fake.sql, "gameops_sql_reader")
    calls["rag.verify"].assert_called_once_with(fake.rag, "gameops_rag_reader")
    calls["rag.service"].assert_called_once_with(fake.rag)
    calls["graph"].assert_called_once_with(
        client=fake.openai, rag_service=fake.retrieval, sql_engine=fake.sql,
        answer_tokenizer=fake.tokenizer, runtime_client=fake.native, expected_answer_context_window=8192,
    )
    calls["agent.service"].assert_called_once_with(graph=fake.graph)
    fake.graph.invoke.assert_not_called()
    assert fake.timeline == [*STARTUP, *(cleanup for _, cleanup in CLEANUP)]
    assert fake.app.state.agent_service is None
    assert fake.cleanup_registration_states == [None] * len(CLEANUP)
    calls["openai.exit"].assert_called_once_with(None, None, None)
    calls["native.exit"].assert_called_once_with(None, None, None)


@pytest.mark.parametrize("stage", STARTUP)
def test_startup_failure_runs_cleanup_only_for_acquired_resources(resources, stage):
    fake = resources
    fake.failure_at = stage
    with pytest.raises(RuntimeError) as caught:
        with TestClient(fake.app):
            pytest.fail("startup registered an incomplete service")

    assert caught.value is fake.failure
    reached = STARTUP[:STARTUP.index(stage)]
    cleanup = [name for acquisition, name in CLEANUP if acquisition in reached]
    assert fake.timeline == [*reached, stage, *cleanup]
    assert getattr(fake.app.state, "agent_service", None) is None
    assert fake.cleanup_registration_states == [None] * len(cleanup)


def test_context_window_mismatch_aborts_before_readers(resources):
    fake = resources
    fake.runtime.context_window = 4096
    with pytest.raises(RuntimeError, match="expected 8192, got 4096"):
        with TestClient(fake.app):
            pytest.fail("startup accepted a mismatched context window")
    assert fake.timeline == [*STARTUP[:9], "native.exit", "openai.exit"]
    assert getattr(fake.app.state, "agent_service", None) is None


def test_cleanup_continues_if_one_resource_dispose_raises(resources):
    fake = resources
    with pytest.raises(RuntimeError) as caught:
        with TestClient(fake.app):
            fake.failure_at = "rag.dispose"
    assert caught.value is fake.failure
    assert fake.timeline == [*STARTUP, *(cleanup for _, cleanup in CLEANUP)]
    assert fake.app.state.agent_service is None


VALID_SESSION = {
    "role": "gameops_sql_reader",
    "session_role": "gameops_sql_reader",
    "database": "gameops",
    "read_only": "on",
    "default_read_only": "on",
    "timezone": "Asia/Seoul",
    "elevated": False,
    "role_membership": False,
}


@pytest.fixture
def reader():
    engine = Mock()
    connection_context = MagicMock()
    connection = connection_context.__enter__.return_value
    engine.connect.return_value = connection_context
    row = VALID_SESSION.copy()
    connection.execute.return_value.mappings.return_value.one.return_value = row
    return engine, connection_context, connection, row


@pytest.mark.parametrize("role", ["gameops_sql_reader", "gameops_rag_reader"])
def test_reader_verifier_checks_session_and_closes_connection(reader, role):
    engine, connection_context, connection, row = reader
    row.update(role=role, session_role=role)

    lifecycle.verify_reader_connection(engine, role)

    engine.connect.assert_called_once_with()
    connection.execute.assert_called_once()
    query = str(connection.execute.call_args.args[0])
    for expression in ["current_user", "session_user", "current_database()", "pg_auth_members", "pg_roles"]:
        assert expression in query
    connection.execute.return_value.mappings.return_value.one.assert_called_once_with()
    connection_context.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("role", "unexpected_reader"),
        ("session_role", "unexpected_login"),
        ("database", "wrong_db"),
        ("read_only", "off"),
        ("default_read_only", "off"),
        ("timezone", "UTC"),
        ("elevated", True),
        ("role_membership", True),
    ],
)
def test_reader_verifier_rejects_session_mismatch(reader, field, value):
    engine, connection_context, _, row = reader
    row[field] = value

    with pytest.raises(RuntimeError, match=f"Reader session mismatch: {field}") as caught:
        lifecycle.verify_reader_connection(engine, "gameops_sql_reader")
    connection_context.__exit__.assert_called_once_with(RuntimeError, caught.value, ANY)


@pytest.mark.parametrize("startup_fails", [False, True], ids=["shutdown", "startup-failure"])
def test_lifespan_closes_real_sdk_and_native_transports(resources, monkeypatch, startup_fails):
    import httpx

    from src.agent.llm_client import create_llm_client

    clients = {}
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("NO_PROXY", "")

    def sdk_factory(**kwargs):
        clients["sdk"] = create_llm_client(**kwargs)
        return clients["sdk"]

    def native_factory(**kwargs):
        native = httpx.Client(**kwargs)
        clients["native"] = native
        return native

    def mock_send(self, request, **kwargs):
        assert request.url.path == "/api/chat"
        return httpx.Response(200, request=request, json={"done_reason": "load"})

    monkeypatch.setattr(httpx.Client, "send", mock_send)
    monkeypatch.setattr(lifecycle, "create_llm_client", sdk_factory)
    monkeypatch.setattr(lifecycle, "httpx", SimpleNamespace(Client=native_factory))
    fake = resources
    if startup_fails:
        fake.failure_at = "tokenizer"
        with pytest.raises(RuntimeError) as caught:
            with TestClient(fake.app):
                pytest.fail("startup should abort")
        assert caught.value is fake.failure
    else:
        with TestClient(fake.app):
            assert not clients["sdk"].is_closed()
            assert not clients["native"].is_closed
    assert clients["sdk"]._client.trust_env is clients["native"].trust_env is False
    assert clients["sdk"].is_closed()
    assert clients["native"].is_closed
