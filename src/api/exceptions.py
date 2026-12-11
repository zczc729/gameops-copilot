import re

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.utils import is_body_allowed_for_status_code
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.api.schemas import ErrorResponse
from src.services.agent_service import AgentBusyError


# The outgoing response owns its representation, framing, and request ID.
_MANAGED_HEADERS = {
    "connection", "keep-alive", "proxy-connection", "te", "trailer", "transfer-encoding",
    "content-type", "content-length", "content-encoding", "content-language",
    "content-location", "content-disposition", "content-md5", "content-digest",
    "digest", "repr-digest", "x-request-id",
}
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_INVALID_HEADER_VALUE = re.compile(r"[^\t\x20-\x7e\x80-\xff]")


def build_error_response(
    request: Request,
    status_code: int,
    error_code: str,
    message: str,
) -> JSONResponse:
    """공통 오류 응답을 생성한다."""

    request_id = request.state.request_id

    error = ErrorResponse(
        request_id=request_id,
        error_code=error_code,
        message=message,
    )

    return JSONResponse(
        status_code=status_code,
        content=error.model_dump(mode="json"),
        headers={"X-Request-ID": str(request_id)},
    )


async def handle_agent_busy_error(
    request: Request,
    exc: AgentBusyError,
) -> JSONResponse:
    """Agent 동시 실행 제한 오류를 처리한다."""

    return build_error_response(
        request=request,
        status_code=503,
        error_code="AGENT_BUSY",
        message="Agent is already running.",
    )


async def handle_http_exception(
    request: Request,
    exc: StarletteHTTPException,
) -> Response:
    """HTTPException을 공통 오류 응답으로 변환한다."""

    error_mapping = {
        400: ("BAD_REQUEST", "Bad request."),
        404: ("NOT_FOUND", "Resource not found."),
        405: ("METHOD_NOT_ALLOWED", "Method not allowed."),
        422: ("VALIDATION_ERROR", "Request validation failed."),
        503: ("SERVICE_NOT_READY", "Service is not ready."),
    }

    error_code, message = error_mapping.get(
        exc.status_code, ("HTTP_ERROR", "HTTP request failed.")
    )

    if is_body_allowed_for_status_code(exc.status_code):
        response = build_error_response(
            request=request,
            status_code=exc.status_code,
            error_code=error_code,
            message=message,
        )
    else:
        response = Response(
            status_code=exc.status_code,
            headers={"X-Request-ID": str(request.state.request_id)},
        )

    exception_headers = {
        name.lower(): value
        for name, value in (exc.headers or {}).items()
        if _HEADER_NAME.fullmatch(name)
    }
    connection_fields = {
        field.strip().lower() for field in exception_headers.get("connection", "").split(",")
    }
    for name, value in exception_headers.items():
        if name in _MANAGED_HEADERS:
            continue
        if name in connection_fields and name != "upgrade":
            continue
        # These headers describe protocol negotiation or the target resource in these statuses.
        if name == "upgrade" and exc.status_code != 426:
            continue
        if name == "content-range" and exc.status_code != 416:
            continue
        if _INVALID_HEADER_VALUE.search(value):
            continue
        response.headers[name] = value.strip(" \t")
        if name == "upgrade":
            response.headers["Connection"] = "Upgrade"

    return response


async def handle_request_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """요청 데이터 검증 오류를 처리한다."""

    return build_error_response(
        request=request,
        status_code=422,
        error_code="VALIDATION_ERROR",
        message="Request validation failed.",
    )


async def handle_internal_error(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """예상하지 못한 내부 실행 오류를 처리한다."""

    return build_error_response(
        request=request,
        status_code=500,
        error_code="INTERNAL_ERROR",
        message="An internal server error occurred.",
    )
