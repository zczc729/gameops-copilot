"""5433의 평가용 DB에서 정답 SQL로 허용된 `ops` 분석 View의 읽기 전용 조회를 검증한다."""

from pathlib import Path

from src.sql_tool.evaluation_dataset import (
    load_evaluation_dataset,
    validate_evaluation_dataset,
)
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import execute_read_query


path = Path("data/evaluation/text_to_sql_questions_v1.json")

questions = load_evaluation_dataset(path)
validate_evaluation_dataset(questions)

engine = create_sql_reader_engine()

passed = 0
failed = 0
skipped = 0
empty = 0

try:
    print("Database port:", engine.url.port)

    if engine.url.port != 5433:
        raise RuntimeError("Expected evaluation database on port 5433.")

    for question in questions:
        if not question.answerable:
            skipped += 1
            continue

        try:
            result = execute_read_query(
                engine,
                question.expected_sql,
            )

            if result.truncated:
                raise ValueError("Gold SQL result is truncated.")

            passed += 1

            if not result.rows:
                empty += 1

            print(
                f"[PASS] {question.id} | "
                f"columns={len(result.columns)} | "
                f"rows={len(result.rows)}"
            )

        except Exception as exc:
            failed += 1
            print(f"[FAIL] {question.id} | {exc}")

finally:
    engine.dispose()


print()
print("=== Gold SQL Validation ===")
print("Passed:", passed)
print("Failed:", failed)
print("Skipped:", skipped)
print("Empty results:", empty)
