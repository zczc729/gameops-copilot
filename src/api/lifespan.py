from contextlib import asynccontextmanager, ExitStack
from typing import AsyncGenerator

import httpx
from fastapi import FastAPI

from sqlalchemy import text
from sqlalchemy.engine import Engine

from src.api.config import load_api_settings
from src.agent.llm_client import create_llm_client
from src.agent.context_budget import (
    load_answer_tokenizer,
    verify_answer_runtime,
)
from src.agent.answer import DEFAULT_ANSWER_MODEL
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.rag.reader_engine import create_rag_reader_engine
from src.rag.service_factory import create_rag_search_service
from src.agent.graph import create_agent_graph
from src.services.agent_service import AgentService

EXPECTED_CONTEXT_WINDOW = 8192


def verify_reader_connection(
    engine: Engine,
    expected_role: str,
) -> None:
    """Reader의 실제 DB 연결 및 세션 설정을 검증한다."""

    query = """
            SELECT
            current_user AS role,
            session_user AS session_role,
            current_database() AS database,
            current_setting('transaction_read_only') AS read_only,
            current_setting('default_transaction_read_only') AS default_read_only,
            current_setting('TimeZone') AS timezone,
            rolsuper OR rolcreaterole OR rolcreatedb
                OR rolreplication OR rolbypassrls AS elevated,
            EXISTS (
                SELECT 1
                FROM pg_auth_members
                WHERE member = pg_roles.oid
            ) AS role_membership
        FROM pg_roles
        WHERE rolname = current_user
    """

    with engine.connect() as connection:
        result = connection.execute(text(query)).mappings().one()

        expected = {
            "role": expected_role,
            "session_role": expected_role,
            "database": "gameops",
            "read_only": "on",
            "default_read_only": "on",
            "timezone": "Asia/Seoul",
            "elevated": False,
            "role_membership": False,
        }

        for key, expected_value in expected.items():

            if expected_value != result[key]:
                raise RuntimeError(
                    f"Reader session mismatch: {key} "
                    f"expected {expected_value!r}, got {result[key]!r}."
                )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """API 서비스의 리소스 생명주기를 관리한다."""

    settings = load_api_settings()
    app.state.settings = settings

    with ExitStack() as stack:

        client = stack.enter_context(
            create_llm_client(
                base_url=settings.openai_base_url,
                api_key="ollama",
                timeout=settings.llm_timeout,
                max_retries=settings.llm_max_retries,
                trust_env=False,
            )
        )

        # HTTPX Runtime Client 생성 및 ExitStack 등록
        runtime_client = stack.enter_context(
            httpx.Client(
                base_url=settings.ollama_base_url,
                timeout=settings.llm_timeout,
                trust_env=False,
            )
        )

        answer_tokenizer = load_answer_tokenizer()

        response = runtime_client.post(
            "/api/chat",
            json={
                "model": DEFAULT_ANSWER_MODEL,
                "messages": [],
                "stream": False,
                "keep_alive": "5m",
            },
        )

        response.raise_for_status()

        runtime = verify_answer_runtime(
            client=runtime_client,
            answer_tokenizer=answer_tokenizer,
        )

        if runtime.context_window != EXPECTED_CONTEXT_WINDOW:
            raise RuntimeError(
                f"Answer context window mismatch: expected {EXPECTED_CONTEXT_WINDOW}, got {runtime.context_window}."
            )

        sql_engine = create_sql_reader_engine()
        stack.callback(sql_engine.dispose)
        verify_reader_connection(sql_engine, "gameops_sql_reader")

        rag_engine = create_rag_reader_engine()
        stack.callback(rag_engine.dispose)
        verify_reader_connection(rag_engine, "gameops_rag_reader")

        rag_service = create_rag_search_service(rag_engine)

        graph = create_agent_graph(
            client=client,
            rag_service=rag_service,
            sql_engine=sql_engine,
            answer_tokenizer=answer_tokenizer,
            runtime_client=runtime_client,
            expected_answer_context_window=EXPECTED_CONTEXT_WINDOW,
        )

        agent_service = AgentService(graph=graph)

        app.state.agent_service = agent_service

        try:
            yield
        finally:
            app.state.agent_service = None
