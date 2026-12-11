from collections import Counter
from typing import List, Dict, Any, Tuple, TYPE_CHECKING
import math

if TYPE_CHECKING:
    from src.sql_tool.evaluation_runner import (
        TextToSQLEvaluationResult,
    )


def normalize_rows(
    rows: List[Dict[str, Any]],
    columns: List[str],
) -> List[Tuple[Any, ...]]:
    """각 행의 값을 지정한 컬럼 순서대로 튜플에 담는다."""
    return [tuple(row[column] for column in columns) for row in rows]


def compare_query_results(
    expected_rows: List[Dict[str, Any]],
    expected_columns: List[str],
    actual_rows: List[Dict[str, Any]],
    actual_columns: List[str],
    order_sensitive: bool = False,
) -> bool:
    """열 수·행 수와 열 위치별 값이 일치하는지 반환한다.

    `order_sensitive`가 True이면 행 순서를 비교한다. 나머지 경우에는 행의
    중복 횟수를 보존해 비교한다. 컬럼명은 각 행에서 값을 꺼낼 때 사용한다.
    """

    if len(expected_columns) != len(actual_columns):
        return False

    if len(expected_rows) != len(actual_rows):
        return False

    normalized_expected = normalize_rows(
        expected_rows,
        expected_columns,
    )

    normalized_actual = normalize_rows(
        actual_rows,
        actual_columns,
    )

    if order_sensitive:
        return normalized_expected == normalized_actual

    return Counter(normalized_expected) == Counter(normalized_actual)


def calculate_evaluation_metrics(
    results: List["TextToSQLEvaluationResult"],
) -> Dict[str, Any]:
    """문항별 결과를 집계해 단계별 성공률, 정확도, 생성 시간 통계를 반환한다.

    생성·검증·실행 및 실행 정확도는 응답 가능 문항, 거부 정확도는 응답
    불가능 문항, 전체 정확도와 평균·P95는 전체 문항이 분모다. 빈 하위 집합의
    비율은 None이며, 전체 결과가 비어 있으면 ValueError가 발생한다.
    """
    if not results:
        raise ValueError("Evaluation results must not be empty.")

    answerable_results = [
        result for result in results if result.answerable
    ]

    unanswerable_results = [
        result for result in results if not result.answerable
    ]

    total_questions = len(results)
    answerable_count = len(answerable_results)
    unanswerable_count = len(unanswerable_results)

    generation_success_rate = (
        sum(r.generation_success for r in answerable_results)
        / answerable_count
        if answerable_count else None
    )

    validation_pass_rate = (
        sum(r.validation_passed for r in answerable_results)
        / answerable_count
        if answerable_count else None
    )

    execution_success_rate = (
        sum(r.execution_success for r in answerable_results)
        / answerable_count
        if answerable_count else None
    )

    execution_accuracy = (
        sum(r.correct for r in answerable_results)
        / answerable_count
        if answerable_count else None
    )

    rejection_accuracy = (
        sum(r.rejected and r.correct for r in unanswerable_results)
        / unanswerable_count
        if unanswerable_count else None
    )

    overall_accuracy = (
        sum(r.correct for r in results) / total_questions
    )

    latencies = sorted(
        result.latency_seconds for result in results
    )

    mean_latency_seconds = sum(latencies) / total_questions

    # Nearest Rank는 올림한 순위를 사용하며 리스트 인덱스는 0부터 시작한다.
    p95_index = math.ceil(0.95 * total_questions) - 1
    p95_latency_seconds = latencies[p95_index]

    return {
        "total_questions": total_questions,
        "answerable_count": answerable_count,
        "unanswerable_count": unanswerable_count,
        "generation_success_rate": generation_success_rate,
        "validation_pass_rate": validation_pass_rate,
        "execution_success_rate": execution_success_rate,
        "execution_accuracy": execution_accuracy,
        "rejection_accuracy": rejection_accuracy,
        "overall_accuracy": overall_accuracy,
        "mean_latency_seconds": mean_latency_seconds,
        "p95_latency_seconds": p95_latency_seconds,
    }
