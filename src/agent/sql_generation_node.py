from typing import Dict, Optional

from openai import OpenAI, OpenAIError

from src.agent.state import AgentState
from src.agent.schema_context import get_schema_context
from src.agent.prompts.text_to_sql import DEFAULT_PROMPT_VERSION

from src.agent.text_to_sql import (
    DEFAULT_TEXT_TO_SQL_MODEL,
    generate_sql,
    SQLGenerationRejectedError,
)


def sql_generation_node(
    state: AgentState,
    client: OpenAI,
    model: str = DEFAULT_TEXT_TO_SQL_MODEL,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> Dict[str, Optional[str]]:
    """SQL 질문을 생성기로 전달하고 `sql_query`, `sql_generation_status`를 반환한다.

    `sql_question` 키가 없으면 `question`을 사용한다. 선택된 질문이 문자열이
    아니거나 공백을 제외해 비어 있으면 ValueError가 발생한다. 모델이 명시적으로
    거부하면 `rejected`, 생성 중 ValueError나 OpenAIError가 발생하면 `failed`다.
    두 경우 `sql_query`는 None이다. 비어 있지 않은 SQL 문자열을 얻으면 `success`다.
    """
    question = state.get("sql_question", state["question"])

    if not isinstance(question, str):
        raise ValueError("SQL question must be a string.")

    if not question.strip():
        raise ValueError("SQL question must not be empty.")

    schema_context = get_schema_context()

    try:
        sql = generate_sql(
            client=client,
            question=question,
            schema_context=schema_context,
            model=model,
            prompt_version=prompt_version,
        )

        return {
            "sql_query": sql,
            "sql_generation_status": "success",
        }

    except SQLGenerationRejectedError:
        return {
            "sql_query": None,
            "sql_generation_status": "rejected",
        }

    except (ValueError, OpenAIError):
        return {
            "sql_query": None,
            "sql_generation_status": "failed",
        }
