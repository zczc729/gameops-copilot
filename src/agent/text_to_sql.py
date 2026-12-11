from openai import OpenAI
from openai.types.chat import ChatCompletion
import json

from src.agent.prompts.text_to_sql import (
    DEFAULT_PROMPT_VERSION,
    get_text_to_sql_prompt,
)

DEFAULT_TEXT_TO_SQL_MODEL = "gemma4:e4b"


class SQLGenerationRejectedError(ValueError):
    """LLM이 `{"sql": null}`로 SQL 생성을 명시적으로 거부했다."""

    pass


class SQLGenerationResponseError(ValueError):
    """SQL 생성 모델의 응답이 유효하지 않거나 출력 계약을 위반한 경우 발생한다."""


def generate_sql(
    client: OpenAI,
    question: str,
    schema_context: str,
    model: str = DEFAULT_TEXT_TO_SQL_MODEL,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> str:
    """질문과 스키마 설명으로 SQL을 생성해 앞뒤 공백을 제거한 문자열을 반환한다.

    명시적 생성 거부는 SQLGenerationRejectedError,
    잘못된 모델 응답은 SQLGenerationResponseError를 발생시킨다.
    지원하지 않는 프롬프트 버전은 ValueError로 처리하며,
    모델 호출 오류는 그대로 전파한다.

    호출자는 반환된 SQL을 실행 전에 검증해야 한다.
    """
    
    system_prompt = get_text_to_sql_prompt(schema_context, prompt_version)

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ],
        temperature=0,
        response_format={"type": "json_object"},
        reasoning_effort="none",
        max_tokens=1024,
    )

    content = extract_sql_response_content(response)

    return parse_sql_response(content)


def extract_sql_response_content(
    response: ChatCompletion,
) -> str:
    """정상 종료된 SQL 생성 응답에서 비어 있지 않은 원문을 추출한다."""

    if not response.choices:
        raise SQLGenerationResponseError("LLM returned no choices.")

    choice = response.choices[0]

    if choice.finish_reason != "stop":
        raise SQLGenerationResponseError(
            f"Unexpected finish reason: {choice.finish_reason!r}."
        )

    content = choice.message.content

    if content is None or not content.strip():
        raise SQLGenerationResponseError("LLM returned empty content.")

    return content


def parse_sql_response(content: str) -> str:
    """JSON 응답을 파싱하고 SQL 생성 출력 계약을 검증한다."""

    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise SQLGenerationResponseError("LLM returned invalid JSON.") from exc

    if not isinstance(data, dict):
        raise SQLGenerationResponseError("LLM response must be a JSON object.")

    if "sql" not in data:
        raise SQLGenerationResponseError("LLM response must contain a 'sql' key.")

    sql = data.get("sql")

    if sql is None:
        raise SQLGenerationRejectedError("LLM explicitly declined to generate SQL.")

    if not isinstance(sql, str) or not sql.strip():
        raise SQLGenerationResponseError(
            "LLM response must contain a non-empty SQL string."
        )

    return sql.strip()
