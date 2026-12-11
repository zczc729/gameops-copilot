"""Text-to-SQL 평가 문항을 검증하고 응답 가능 여부와 유형별 개수를 출력한다."""

from pathlib import Path
from collections import Counter

from src.sql_tool.evaluation_dataset import (
    load_evaluation_dataset,
    validate_evaluation_dataset,
)

path = Path("data/evaluation/text_to_sql_questions_v1.json")

questions = load_evaluation_dataset(path)

validate_evaluation_dataset(questions)

print("Total :", len(questions))
print("Answerable :", sum(question.answerable for question in questions))
print("Unanswerable :", len(questions) - sum(question.answerable for question in questions))
print()
print("basic :", sum(question.category == "basic" for question in questions))
print("filter :", sum(question.category == "filter" for question in questions))
print("group :", sum(question.category == "group" for question in questions))
print("temporal_complex :", sum(question.category == "temporal_complex" for question in questions))
print("unsupported :", sum(question.category == "unsupported" for question in questions))
