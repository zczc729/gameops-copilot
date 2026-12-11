from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from uuid import UUID

from src.visualization.models import Visualization


class AskRequest(BaseModel):
    """게임 운영 분석 요청 데이터를 정의한다."""

    model_config = ConfigDict(
        str_strip_whitespace=True,
        extra="forbid",
        strict=True,
    )

    question: str = Field(
        min_length=1,
        max_length=1000,
        description="사용자 질문",
    )


class AskResponse(BaseModel):
    """게임 운영 분석 응답 데이터를 정의한다."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    request_id: UUID = Field(
        description="요청 고유 식별자",
    )
    status: Literal["completed"] = Field(
        default="completed",
        description="Agent 실행 완료 상태",
    )
    route: Literal["sql", "rag", "both"] = Field(
        description="Router가 선택한 분석 경로",
    )
    answer: str = Field(
        min_length=1,
        description="근거 출처를 포함한 최종 분석 답변",
    )
    elapsed_ms: int = Field(
        ge=0,
        description="Agent Graph 실행 소요 시간(ms). 시각화 후처리 시간은 포함하지 않습니다.",
    )

    visualization: Visualization | None = Field(
        description="답변에 제공된 SQL 근거의 시각화. 생성 조건을 충족하지 않으면 null.",
    )


class ErrorResponse(BaseModel):
    """API 실행 실패 응답 데이터를 정의한다."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
    )

    request_id: UUID = Field(
        description="요청 고유 식별자",
    )
    status: Literal["failed"] = Field(
        default="failed",
        description="API 실행 실패 상태",
    )
    error_code: str = Field(
        min_length=1,
        description="오류 식별 코드",
    )
    message: str = Field(
        min_length=1,
        description="사용자에게 전달할 오류 메시지",
    )
