"""검증된 SQL을 읽기 전용으로 실행하고 반환 결과의 행 수와 크기를 제한한다."""

from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from src.sql_tool.sql_validator import validate_sql, SQLValidationError

from dataclasses import dataclass

import json
from dataclasses import asdict

from copy import deepcopy


class SQLExecutionError(RuntimeError):
    """DB 연결·실행의 SQLAlchemy 오류를 감싼다. 원본 예외는 __cause__에 보존한다."""

    pass


@dataclass
class SQLExecutionResult:
    """컬럼명과 행을 담는 조회 결과다. 값은 DB 드라이버가 반환한 타입을 유지한다.

    Attributes:
        columns: 조회 결과의 컬럼명 목록.
        rows: 컬럼명을 키로 사용하는 행 목록.
        truncated: 행 수 또는 바이트 제한으로 결과 일부가 제외되었는지 여부.
    """

    columns: List[str]
    rows: List[Dict[str, Any]]
    truncated: bool
    executed_sql: Optional[str] = None


MAX_ROWS = 500
MAX_RESULT_BYTES = 1024 * 1024


def execute_read_query(
    engine: Engine,
    sql: str,
) -> SQLExecutionResult:
    """SQL을 검증한 뒤 읽기 전용 트랜잭션에서 실행하고 결과를 제한한다.

    Args:
        engine: 전용 Reader 권한으로 구성된 Engine. 이 함수는 계정을 확인하지 않는다.
        sql: 허용된 분석 뷰를 조회할 단일 SELECT 문자열.

    Returns:
        최대 500행이면서 measure_result_bytes 기준 1MiB 이하인 결과.
        제한으로 행이 제거되면 truncated가 True다. SQL 자체에 LIMIT를 추가하지 않는다.

    Raises:
        SQLValidationError: 검증 실패. DB 연결 전에 원래 예외를 그대로 전달한다.
        SQLExecutionError: SQLAlchemy 실행 오류 또는 조회 결과의 컬럼명 중복.
        ValueError: 행을 모두 제거해도 결과 메타데이터가 크기 제한을 초과한 경우.

    연결과 트랜잭션은 호출 안에서 종료한다. DB 오류 시 롤백하며,
    바이트 제한은 조회 결과를 가져온 뒤 적용하므로 수신 메모리 상한이 아니다.
    """

    validated_sql = validate_sql(sql)

    try:
        with engine.connect() as connection:
            with connection.begin():
                # 커서를 여는 SELECT보다 먼저 보안 설정을 적용하고 트랜잭션 종료 시 복원한다.
                connection.execute(text("SET TRANSACTION READ ONLY"))
                connection.execute(text("SET LOCAL statement_timeout = '5s'"))
                connection.execute(text("SET LOCAL lock_timeout = '2s'"))

                result = connection.execution_options(
                    yield_per=100,
                    no_parameters=True,
                ).exec_driver_sql(validated_sql)

                columns = list(result.keys())

                if len(columns) != len(set(columns)):
                    raise SQLExecutionError("조회 결과에 중복된 컬럼명이 존재합니다.")

                # 한 행을 더 읽어 정확히 500행인 결과와 초과 결과를 구분한다.
                fetched_rows = result.mappings().fetchmany(MAX_ROWS + 1)

                truncated = MAX_ROWS < len(fetched_rows)

                limited_rows = fetched_rows[:MAX_ROWS]

                rows = [dict(row) for row in limited_rows]
    except SQLAlchemyError as exc:
        raise SQLExecutionError("PostgreSQL 조회 실행 중 오류가 발생했습니다.") from exc

    execution_result = SQLExecutionResult(
        columns=columns,
        rows=rows,
        truncated=truncated,
        executed_sql=validated_sql,
    )

    limit_result = limit_result_bytes(execution_result)

    return limit_result


def measure_result_bytes(result: SQLExecutionResult) -> int:
    """결과 전체를 JSON으로 직렬화한 UTF-8 바이트 수를 반환한다.

    Args:
        result: 컬럼·행·잘림 여부를 포함한 조회 결과.

    Returns:
        한글을 이스케이프하지 않고 기본 JSON 공백을 포함해 계산한 크기.
        Decimal·날짜 등 JSON 기본 미지원 값은 str로 변환해 측정한다.
    """

    dict_result = {
        "columns": result.columns,
        "rows": result.rows,
        "truncated": result.truncated,
    }

    return len(
        json.dumps(
            dict_result,
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    )


def limit_result_bytes(
    result: SQLExecutionResult,
    max_bytes: int = MAX_RESULT_BYTES,
) -> SQLExecutionResult:
    """원본을 깊은 복사한 뒤 마지막 행부터 제거해 결과 크기를 제한한다.

    Args:
        result: 원본을 변경하지 않고 제한할 조회 결과.
        max_bytes: measure_result_bytes 기준 최대 크기. 기본값은 1MiB다.

    Returns:
        크기 제한을 충족한 복사본. 행을 제거하면 truncated가 True다.

    Raises:
        ValueError: 모든 행을 제거해도 컬럼 등 메타데이터가 제한을 초과한 경우.
    """

    result_copy = deepcopy(result)

    while max_bytes < measure_result_bytes(result_copy):
        if not result_copy.rows:
            raise ValueError("SQL 조회 결과가 최대 크기를 초과했습니다.")

        result_copy.rows.pop()
        result_copy.truncated = True

    return result_copy
