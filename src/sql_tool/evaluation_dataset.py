import json
from pathlib import Path
from typing import List

from dataclasses import dataclass
from typing import Optional

@dataclass(frozen=True)
class TextToSQLEvaluationQuestion:
    """문항과 Gold SQL 메타데이터. 거부 문항의 Gold SQL과 기대 View는 None이다."""

    id: str
    category: str
    question: str
    expected_sql: Optional[str]
    expected_view: Optional[str]
    answerable: bool
    order_sensitive: bool  # 실행 결과에서 행 순서까지 비교할지 지정한다.


def load_evaluation_dataset(
    path: Path,
) -> List[TextToSQLEvaluationQuestion]:
    """UTF-8 JSON 배열을 읽어 문항 객체 목록으로 변환한다.

    최상위 값이 배열이 아니면 ValueError가 발생한다. 문항 값의 검증은
    `validate_evaluation_dataset()`에서 수행한다.
    """
    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    if not isinstance(data, list):
        raise ValueError("Evaluation dataset must be a list.")

    return [TextToSQLEvaluationQuestion(**d) for d in data]


ALLOWED_CATEGORIES = frozenset({
    "basic",
    "filter",
    "group",
    "temporal_complex",
    "unsupported",
})

ALLOWED_VIEWS = frozenset({
    "ops.v_user_payment_summary",
    "ops.v_stage_attempt_details",
    "ops.v_session_details",
    "ops.v_user_cohort_base",
    "ops.v_crash_event_details",
    "ops.v_commerce_events",
})
    

def validate_evaluation_dataset(
    questions: List[TextToSQLEvaluationQuestion],
) -> None:
    """문항 ID·유형·질문·비교 설정과 Gold SQL·View 필드의 일관성을 검증한다.

    입력이 비어 있거나 첫 규칙 위반을 발견하면 ValueError가 발생한다.
    확인 범위는 데이터셋 값과 허용 View 목록이다.
    """
    if not questions:
        raise ValueError("Evaluation dataset is empty.")

    seen_ids = set()

    for q in questions:
        if not isinstance(q.id, str) or not q.id.strip():
            raise ValueError("Question ID must be a non-empty string.")

        if q.id in seen_ids:
            raise ValueError(f"Duplicate question ID: {q.id}")

        seen_ids.add(q.id)

        if (
            not isinstance(q.category, str)
            or q.category not in ALLOWED_CATEGORIES
        ):
            raise ValueError(f"[{q.id}] Invalid category: {q.category}")

        if not isinstance(q.question, str) or not q.question.strip():
            raise ValueError(f"[{q.id}] Question must be a non-empty string.")

        if not isinstance(q.answerable, bool):
            raise ValueError(f"[{q.id}] answerable must be a boolean.")

        if not isinstance(q.order_sensitive, bool):
            raise ValueError(f"[{q.id}] order_sensitive must be a boolean.")

        if q.answerable != (q.category != "unsupported"):
            raise ValueError(
                f"[{q.id}] Inconsistent category and answerable."
            )

        if q.answerable:
            if (
                not isinstance(q.expected_sql, str)
                or not q.expected_sql.strip()
            ):
                raise ValueError(
                    f"[{q.id}] expected_sql must be a non-empty string."
                )

            if (
                not isinstance(q.expected_view, str)
                or q.expected_view not in ALLOWED_VIEWS
            ):
                raise ValueError(
                    f"[{q.id}] Invalid expected_view: {q.expected_view}"
                )

        else:
            if q.expected_sql is not None:
                raise ValueError(
                    f"[{q.id}] expected_sql must be None."
                )

            if q.expected_view is not None:
                raise ValueError(
                    f"[{q.id}] expected_view must be None."
                )
