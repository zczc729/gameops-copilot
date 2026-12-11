from fastapi import APIRouter, Depends, Request
import logging
from src.api.dependencies import get_agent_service
from src.api.schemas import AskRequest, AskResponse, ErrorResponse
from src.services.agent_service import AgentService

router = APIRouter(
    prefix="/api/v1",
    tags=["Agent"],
)

logger = logging.getLogger("uvicorn.error.gameops")


@router.post(
    "/ask",
    response_model=AskResponse,
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Bad request.",
        },
        422: {
            "model": ErrorResponse,
            "description": "Request validation failed.",
        },
        503: {
            "model": ErrorResponse,
            "description": "Service is not ready or Agent is already running.",
        },
        500: {
            "model": ErrorResponse,
            "description": "Internal server error.",
        },
    },
)
def ask(
    request: Request,
    payload: AskRequest,
    agent_service: AgentService = Depends(get_agent_service),
) -> AskResponse:
    """사용자 질문을 기반으로 게임 운영 분석을 수행한다."""

    request_id = request.state.request_id
    agent_result = agent_service.run(payload.question)

    logger.info(
       "agent_completed request_id=%s route=%s elapsed_ms=%d",
        request_id,
        agent_result.route,
        agent_result.elapsed_ms,
    )

    return AskResponse(
        request_id=request_id,
        status="completed",
        route=agent_result.route,
        answer=agent_result.answer,
        elapsed_ms=agent_result.elapsed_ms,
        visualization=agent_result.visualization,
    )
