from fastapi import FastAPI, Request, HTTPException
from src.api.lifespan import lifespan
from src.api.routes import router
from uuid import uuid4
from collections.abc import Callable, Awaitable
from fastapi import Response
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from src.api.schemas import ErrorResponse

import logging
import time

from src.api.exceptions import (
    handle_agent_busy_error,
    handle_http_exception,
    handle_request_validation_error,
    handle_internal_error,
)
from src.services.agent_service import AgentBusyError

app = FastAPI(
    title="GameOps Copilot",
    description="게임 운영 데이터 및 문서 기반 AI 운영 분석 서비스",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(router)

app.add_exception_handler(
    AgentBusyError,
    handle_agent_busy_error,
)
app.add_exception_handler(
    StarletteHTTPException,
    handle_http_exception,
)
app.add_exception_handler(
    RequestValidationError,
    handle_request_validation_error,
)

logger = logging.getLogger("uvicorn.error.gameops")


@app.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get(
    "/ready",
    responses={
        503: {
            "model": ErrorResponse,
            "description": "Service is not ready.",
        },
        500: {
            "model": ErrorResponse,
            "description": "Internal server error.",
        },
    },
)
async def ready_check(request: Request) -> dict[str, str]:
    """Agent 서비스의 준비 상태를 확인한다."""

    agent_service = getattr(
        request.app.state,
        "agent_service",
        None,
    )

    if agent_service is None:
        raise HTTPException(status_code=503, detail="Service is not ready")

    return {"status": "ready"}


@app.middleware("http")
async def request_id_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """HTTP 요청마다 고유한 식별자를 부여한다."""

    request_id = uuid4()

    request.state.request_id = request_id

    started = time.perf_counter()

    logger.info(
        "request_started request_id=%s method=%s",
        request_id,
        request.method,
    )

    try:
        response = await call_next(request)

    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        logger.error(
            "request_failed request_id=%s method=%s exception_type=%s elapsed_ms=%d",
            request_id,
            request.method,
            type(exc).__name__,
            elapsed_ms,
        )

        return await handle_internal_error(request, exc)

    elapsed_ms = int((time.perf_counter() - started) * 1000)

    response.headers["X-Request-ID"] = str(request_id)

    logger.info(
        "request_completed request_id=%s method=%s status_code=%d elapsed_ms=%d",
        request_id,
        request.method,
        response.status_code,
        elapsed_ms,
    )

    return response
