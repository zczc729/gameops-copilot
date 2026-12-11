import time
from typing import List

from dataclasses import dataclass
from typing import Optional

from openai import OpenAI
from sqlalchemy.engine import Engine

from src.agent.prompts.text_to_sql import DEFAULT_PROMPT_VERSION
from src.agent.text_to_sql import (
    generate_sql,
    SQLGenerationRejectedError,
)
from src.sql_tool.sql_executor import (
    execute_read_query,
    SQLExecutionError,
)
from src.sql_tool.sql_validator import SQLValidationError
from src.sql_tool.evaluation_dataset import (
    TextToSQLEvaluationQuestion,
)
from src.sql_tool.evaluation_metrics import compare_query_results




@dataclass(frozen=True)
class TextToSQLEvaluationResult:
    """문항별 생성·검증·실행·채점 결과와 SQL 생성 소요 시간(초)."""

    question_id: str
    category: str
    answerable: bool

    generated_sql: Optional[str]

    generation_success: bool
    validation_passed: bool
    execution_success: bool

    rejected: bool

    correct: bool
    truncated: bool

    latency_seconds: float

    error_type: Optional[str]
    error_message: Optional[str]


def evaluate_question(
    question: TextToSQLEvaluationQuestion,
    client: OpenAI,
    engine: Engine,
    schema_context: str,
    model: str,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> TextToSQLEvaluationResult:
    """문항 하나에서 SQL 생성부터 채점까지 수행해 단계별 결과를 반환한다.

    응답 가능 문항의 생성 SQL과 Gold SQL을 동일한 Reader Engine으로 실행해
    허용된 `ops` 분석 View의 읽기 전용 결과를 비교한다. 응답 불가능 문항은
    명시적 거부만 정답으로 집계한다. 지연 시간은 생성 호출 구간을 측정한다.

    생성 SQL의 검증·실행 실패나 잘림은 오답으로 기록한다. Gold SQL 누락·
    검증·실행 오류 및 결과 잘림은 채점 기준을 사용할 수 없어 예외로 전파된다.
    """
    question_id = question.id
    category = question.category

    generated_sql = None
    generation_success = False
    rejected = False
    correct = False

    validation_passed = False
    execution_success = False
    truncated = False

    error_type = None
    error_message = None

    start_time = time.perf_counter()

    try:
        generated_sql = generate_sql(
            client,
            question.question,
            schema_context,
            model,
            prompt_version=prompt_version,
        )
        generation_success = True

    except SQLGenerationRejectedError as e:
        rejected = True

        if not question.answerable:
            correct = True
        else:
            error_type = "unexpected_rejection"
            error_message = str(e)

    except Exception as e:
        error_type = "generation_error"
        error_message = str(e)

    latency_seconds = time.perf_counter() - start_time

    if generation_success and generated_sql is not None:

        if not question.answerable:
            error_type = "unexpected_generation"
            error_message = (
                "SQL was generated for an unanswerable question."
            )

        else:
            try:
                actual_result = execute_read_query(
                    engine,
                    generated_sql,
                )

                validation_passed = True
                execution_success = True
                truncated = actual_result.truncated

            except SQLValidationError as e:
                error_type = "validation_error"
                error_message = str(e)

            except SQLExecutionError as e:
                validation_passed = True
                error_type = "execution_error"
                error_message = str(e)

            else:
                if truncated:
                    error_type = "truncated_result"
                    error_message = (
                        "Generated SQL result was truncated."
                    )

                else:
                    if question.expected_sql is None:
                        raise ValueError(
                            f"[{question_id}] Gold SQL is missing."
                        )

                    expected_result = execute_read_query(
                        engine,
                        question.expected_sql,
                    )

                    if expected_result.truncated:
                        raise RuntimeError(
                            f"[{question_id}] Gold SQL result "
                            "was truncated."
                        )

                    correct = compare_query_results(
                        expected_rows=expected_result.rows,
                        expected_columns=expected_result.columns,
                        actual_rows=actual_result.rows,
                        actual_columns=actual_result.columns,
                        order_sensitive=question.order_sensitive,
                    )

                    if not correct:
                        error_type = "result_mismatch"
                        error_message = (
                            "Generated SQL result does not "
                            "match the Gold SQL result."
                        )

    return TextToSQLEvaluationResult(
        question_id=question_id,
        category=category,
        answerable=question.answerable,
        generated_sql=generated_sql,
        generation_success=generation_success,
        validation_passed=validation_passed,
        execution_success=execution_success,
        rejected=rejected,
        correct=correct,
        truncated=truncated,
        latency_seconds=latency_seconds,
        error_type=error_type,
        error_message=error_message,
    )




def evaluate_dataset(
    questions: List[TextToSQLEvaluationQuestion],
    client: OpenAI,
    engine: Engine,
    schema_context: str,
    model: str,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> List[TextToSQLEvaluationResult]:
    """같은 모델·프롬프트로 문항을 순서대로 평가하고 결과와 진행 상황을 제공한다.

    문항별 결과 목록을 입력 순서대로 반환하고 진행 상태를 stdout에 출력한다.
    채점 기준 관련 예외는 호출자에게 전파된다.
    """

    result = []

    for i, question in enumerate(questions, start=1):
        eval_result = evaluate_question(
            question,
            client,
            engine,
            schema_context,
            model,
            prompt_version=prompt_version,
        )

        result.append(eval_result)

        if eval_result.correct:
            status = "PASS"
        else:
            status = f"FAIL | {eval_result.error_type}"

        print(f"[{i}/{len(questions)}] {question.id} | {status}")

    return result
