from unittest.mock import Mock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from src.api import lifespan as lifecycle
from src.api.main import app as production_app


from .support import ANSWER, PRIVATE_ROW, PRIVATE_SQL, BlockingGraph


@pytest.fixture(autouse=True)
def prevent_unmocked_api_startup(monkeypatch):
    def fail():
        pytest.fail("API startup tests must replace production resource setup")

    monkeypatch.setattr(lifecycle, "load_api_settings", fail)


@pytest.fixture
def blocking_graph():
    graph = BlockingGraph()
    try:
        yield graph
    finally:
        graph.release.set()


@pytest.fixture
def graph():
    return Mock(
        spec_set=["invoke"],
        **{"invoke.return_value": {
            "route": "sql",
            "final_answer": ANSWER,
            "executed_sql": PRIVATE_SQL,
            "sql_result": [{"value": PRIVATE_ROW}],
        }},
    )


@pytest.fixture
def api_app():
    # Each test owns app state and may add test-specific routes. Retain the real
    # endpoint, dependency, exception and middleware implementations.
    app = FastAPI(
        title=production_app.title,
        version=production_app.version,
        description=production_app.description,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        exception_handlers=production_app.exception_handlers.copy(),
        middleware=list(production_app.user_middleware),
    )
    # The temporary router copies the routes without inheriting production lifespan.
    app.include_router(APIRouter(routes=production_app.router.routes))
    return app


@pytest.fixture
def api_client(api_app):
    with TestClient(api_app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def anyio_backend():
    return "asyncio"
