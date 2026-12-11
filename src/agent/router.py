import json
from typing import Literal, Optional, TypedDict
from openai import OpenAI
from openai.types.chat import ChatCompletion

from src.agent.prompts.router import DEFAULT_PROMPT_VERSION, get_router_prompt


class RouterResult(TypedDict):
    """선택한 경로와 각 Node에 전달할 질문. 사용하지 않는 질문은 None이다."""

    route: Literal["rag", "sql", "both"]
    sql_question: Optional[str]
    rag_question: Optional[str]

class RouterResponseError(ValueError):
    """Router 모델 응답이 유효하지 않거나 출력 계약을 위반한 경우 발생한다."""

ROUTER_RESPONSE_SCHEMA = {
    "anyOf": [
        {
            "type": "object",
            "properties": {
                "route": {"enum": ["sql"]},
                "sql_question": {
                    "type": "string",
                    "minLength": 1,
                },
                "rag_question": {"type": "null"},
            },
            "required": [
                "route",
                "sql_question",
                "rag_question",
            ],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "route": {"enum": ["rag"]},
                "sql_question": {"type": "null"},
                "rag_question": {
                    "type": "string",
                    "minLength": 1,
                },
            },
            "required": [
                "route",
                "sql_question",
                "rag_question",
            ],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "route": {"enum": ["both"]},
                "sql_question": {
                    "type": "string",
                    "minLength": 1,
                },
                "rag_question": {
                    "type": "string",
                    "minLength": 1,
                },
            },
            "required": [
                "route",
                "sql_question",
                "rag_question",
            ],
            "additionalProperties": False,
        },
    ],
}

RouterResponseFormat = Literal["json_object", "json_schema"]

DEFAULT_ROUTER_RESPONSE_FORMAT: RouterResponseFormat = "json_object"


def classify_route(
    client: OpenAI,
    question: str,
    model: str = "gemma4:e4b",
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    response_format: RouterResponseFormat = DEFAULT_ROUTER_RESPONSE_FORMAT,
) -> RouterResult:
    """LLM 호출 한 번으로 경로와 질문을 구성해 RouterResult를 반환한다.

    단독 경로는 활성 질문에 원문을 보존한다.
    both는 두 하위 질문을 비어 있지 않은 문자열로 검증하고
    앞뒤 공백을 제거한다.

    잘못된 모델 응답은 RouterResponseError를 발생시킨다.
    지원하지 않는 프롬프트 버전이나 출력 방식은
    LLM 호출 전에 ValueError를 발생시킨다.
    """
    system_prompt = get_router_prompt(prompt_version)

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ],
        temperature=0,
        response_format=build_router_response_format(response_format),
        reasoning_effort="none",
        max_tokens=512,
    )

    content = extract_router_response_content(response)

    return parse_router_response(content, question)


def build_router_response_format(
    response_format: RouterResponseFormat = DEFAULT_ROUTER_RESPONSE_FORMAT,
) -> dict:
    """출력 방식에 해당하는 Router API 응답 형식 설정을 반환한다."""

    if response_format == "json_object":
        return {"type": "json_object"}

    if response_format == "json_schema":
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "router_result",
                "strict": True,
                "schema": ROUTER_RESPONSE_SCHEMA,
            },
        }

    raise ValueError(f"Invalid router response format: {response_format!r}.")


def extract_router_response_content(
    response: ChatCompletion,
) -> str:
    """정상 종료된 Router 모델 응답에서 비어 있지 않은 원문을 추출한다."""

    if not response.choices:
        raise RouterResponseError("LLM returned no choices.")

    choice = response.choices[0]

    if choice.finish_reason != "stop":
        raise RouterResponseError(f"Unexpected finish reason: {choice.finish_reason}.")

    content = choice.message.content

    if content is None or not content.strip():
        raise RouterResponseError("LLM returned empty content.")

    return content


def parse_router_response(
    content: str,
    question: str,
) -> RouterResult:
    """JSON 응답을 파싱하고 Router 출력 계약을 검증한다."""

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise RouterResponseError("LLM returned invalid JSON.") from exc
    
    if not isinstance(data, dict):
        raise RouterResponseError("LLM response must be a JSON object.")

    route = data.get("route")

    if route not in ["rag", "sql", "both"]:
        raise RouterResponseError(f"Invalid route: {route!r}. Expected 'rag', 'sql', or 'both'.")

    if "sql_question" not in data or "rag_question" not in data:
        raise RouterResponseError("Required question fields are missing.")

    sql_question = data.get("sql_question")
    rag_question = data.get("rag_question")

    if route == "sql":
        sql_question = question
        rag_question = None
    elif route == "rag":
        rag_question = question
        sql_question = None
    else:
        if not isinstance(sql_question, str) or not isinstance(rag_question, str):
            raise RouterResponseError("Both sql_question and rag_question must be strings.")
        if not rag_question.strip() or not sql_question.strip():
            raise RouterResponseError("Decomposed questions must not be empty.")
        sql_question = sql_question.strip()
        rag_question = rag_question.strip()

    return RouterResult(
        route=route,
        sql_question=sql_question,
        rag_question=rag_question,
    )