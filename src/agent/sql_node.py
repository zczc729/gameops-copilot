from typing import Any, Dict
from sqlalchemy.engine import Engine

from src.agent.state import AgentState
from src.sql_tool.sql_executor import (
    execute_read_query, 
    SQLExecutionError,
)
from src.sql_tool.sql_validator import SQLValidationError


def sql_node(
    state: AgentState,
    engine: Engine,
) -> Dict[str, Any]:
    """`sql_query`의 단일 SELECT를 검증하고 읽기 전용으로 실행한다.

    조회 성공 시 `sql_result`와 `success` 상태를 반환한다.
    SQL 검증 및 실행 오류는 `sql_result=None`과 각각의 실패 상태로 반환한다.
    쿼리가 누락되거나 비어 있거나 문자열이 아니면 ValueError를 발생시킨다.
    그 밖의 Executor 예외는 호출자에게 전파한다.
    """
    query = state.get("sql_query")

    if query is None or not isinstance(query, str) or not query.strip():
        raise ValueError("SQL query is missing or empty.")

    try:
        sql_result = execute_read_query(engine, query)
        sql_execution_status = "success"

    except SQLValidationError:
        sql_result = None
        sql_execution_status = "validation_failed"

    except SQLExecutionError:
        sql_result = None
        sql_execution_status = "execution_failed"


    return {
        "sql_result": sql_result,
        "sql_execution_status": sql_execution_status,
    }
