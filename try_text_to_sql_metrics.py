"""DB 연결 없이 Gold·생성 SQL의 결과 비교 규칙을 예제 데이터로 검증한다."""

from decimal import Decimal

from src.sql_tool.evaluation_metrics import compare_query_results


# Case 1. 컬럼 별칭이 다른 경우
assert compare_query_results(
    expected_rows=[{"total": 100}],
    expected_columns=["total"],
    actual_rows=[{"user_count": 100}],
    actual_columns=["user_count"],
) is True


# Case 2. 컬럼 개수가 다른 경우
assert compare_query_results(
    expected_rows=[{"total": 100}],
    expected_columns=["total"],
    actual_rows=[{"total": 100, "extra": 1}],
    actual_columns=["total", "extra"],
) is False


# Case 3. 행 개수가 다른 경우
assert compare_query_results(
    expected_rows=[{"total": 0}],
    expected_columns=["total"],
    actual_rows=[],
    actual_columns=["total"],
) is False


# Case 4. 행 순서가 다름 - 순서 무시
assert compare_query_results(
    expected_rows=[{"value": 1}, {"value": 2}],
    expected_columns=["value"],
    actual_rows=[{"value": 2}, {"value": 1}],
    actual_columns=["value"],
    order_sensitive=False,
) is True


# Case 5. 행 순서가 다름 - 순서 비교
assert compare_query_results(
    expected_rows=[{"value": 1}, {"value": 2}],
    expected_columns=["value"],
    actual_rows=[{"value": 2}, {"value": 1}],
    actual_columns=["value"],
    order_sensitive=True,
) is False


# Case 6. 중복 행의 분포가 다른 경우
assert compare_query_results(
    expected_rows=[{"value": 1}, {"value": 1}, {"value": 2}],
    expected_columns=["value"],
    actual_rows=[{"value": 1}, {"value": 2}, {"value": 2}],
    actual_columns=["value"],
) is False


# Case 7. 실제 값이 다른 경우
assert compare_query_results(
    expected_rows=[{"total": 100}],
    expected_columns=["total"],
    actual_rows=[{"total": 200}],
    actual_columns=["total"],
) is False


# Case 8. 양쪽 모두 빈 결과인 경우
assert compare_query_results(
    expected_rows=[],
    expected_columns=["total"],
    actual_rows=[],
    actual_columns=["total"],
) is True


# Case 9. None 값 비교
assert compare_query_results(
    expected_rows=[{"total": None}],
    expected_columns=["total"],
    actual_rows=[{"total": None}],
    actual_columns=["total"],
) is True


# Case 10. int와 Decimal 비교
assert compare_query_results(
    expected_rows=[{"total": 100}],
    expected_columns=["total"],
    actual_rows=[{"total": Decimal("100.0")}],
    actual_columns=["total"],
) is True


print("All comparison tests passed.")
