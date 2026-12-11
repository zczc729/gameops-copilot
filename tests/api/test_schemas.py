import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from src.api.schemas import AskRequest, AskResponse, ErrorResponse


REQUEST_ID = UUID("12345678-1234-4234-8234-123456789abc")
ANSWER = "  ## 분석\n\n- 요약\n  - 근거\n\n"
ASK_FIELDS = {
    "request_id": REQUEST_ID, "route": "both", "answer": ANSWER, "elapsed_ms": 0, "visualization": None,
}
ERROR_FIELDS = {"request_id": REQUEST_ID, "error_code": "INTERNAL_ERROR", "message": "Internal error."}


@pytest.mark.parametrize(
    ("question", "expected"),
    [("운영 현황을 알려주세요", "운영 현황을 알려주세요"), (" \t질문\r\n", "질문"), ("가", "가"), ("가" * 1000, "가" * 1000)],
    ids=["normal", "trimmed", "min", "max"],
)
def test_ask_request_normalizes_valid_questions(question, expected):
    assert AskRequest(question=question).model_dump() == {"question": expected}


@pytest.mark.parametrize(
    ("payload", "error_type"),
    [
        ({"question": ""}, "string_too_short"),
        ({"question": " \t\n"}, "string_too_short"),
        ({"question": "가" * 1001}, "string_too_long"),
        ({"question": 10}, "string_type"),
        ({"question": True}, "string_type"),
        ({"question": None}, "string_type"),
        ({"question": ["질문"]}, "string_type"),
        ({"question": {"value": "질문"}}, "string_type"),
        ({}, "missing"),
        ({"question": "질문", "extra": 1}, "extra_forbidden"),
    ],
    ids=["empty", "blank", "over-limit", "number", "boolean", "null", "array", "object", "missing", "extra"],
)
def test_ask_request_rejects_invalid_payloads(payload, error_type):
    with pytest.raises(ValidationError) as caught:
        AskRequest.model_validate(payload)
    assert [error["type"] for error in caught.value.errors()] == [error_type]


@pytest.mark.parametrize("route", ["sql", "rag", "both"])
def test_ask_response_preserves_answer_layout_and_allows_zero_time(route):
    model = AskResponse(**{**ASK_FIELDS, "route": route})
    assert model.model_dump() == {**ASK_FIELDS, "route": route, "status": "completed"}
    body = json.loads(model.model_dump_json())
    assert body == {**model.model_dump(), "request_id": str(REQUEST_ID)}
    assert AskResponse.model_validate_json(model.model_dump_json()) == model


def test_error_response_serializes_uuid_and_failed_status():
    model = ErrorResponse(**ERROR_FIELDS)
    assert model.model_dump() == {**ERROR_FIELDS, "status": "failed"}
    body = json.loads(model.model_dump_json())
    assert body == {**model.model_dump(), "request_id": str(REQUEST_ID)}
    assert ErrorResponse.model_validate_json(model.model_dump_json()) == model


@pytest.mark.parametrize(
    ("field", "value", "error_type"),
    [
        ("request_id", str(REQUEST_ID), "is_instance_of"),
        ("status", "failed", "literal_error"),
        ("route", "other", "literal_error"),
        ("answer", "", "string_too_short"),
        ("elapsed_ms", -1, "greater_than_equal"),
        ("elapsed_ms", True, "int_type"),
        ("extra", "internal state", "extra_forbidden"),
    ],
)
def test_ask_response_rejects_invalid_fields(field, value, error_type):
    with pytest.raises(ValidationError) as caught:
        AskResponse.model_validate({**ASK_FIELDS, field: value})
    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [((field,), error_type)]


@pytest.mark.parametrize(
    ("field", "value", "error_type"),
    [
        ("request_id", str(REQUEST_ID), "is_instance_of"),
        ("status", "completed", "literal_error"),
        ("error_code", "", "string_too_short"),
        ("message", "", "string_too_short"),
        ("extra", "traceback", "extra_forbidden"),
    ],
)
def test_error_response_rejects_invalid_fields(field, value, error_type):
    with pytest.raises(ValidationError) as caught:
        ErrorResponse.model_validate({**ERROR_FIELDS, field: value})
    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [((field,), error_type)]
