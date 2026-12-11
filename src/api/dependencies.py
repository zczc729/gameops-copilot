from fastapi import HTTPException, Request

from src.services.agent_service import AgentService


async def get_agent_service(request: Request) -> AgentService:
    """초기화된 AgentService 객체를 반환한다."""

    agent_service = getattr(request.app.state, "agent_service", None)

    if agent_service is None:
        raise HTTPException(
            status_code=503,
            detail="Service is not ready.",
        )

    return agent_service