
import math
import time
from typing import List, Dict, Any
from openai import OpenAI

from src.agent.prompts.router import DEFAULT_PROMPT_VERSION, get_router_prompt
from src.agent.router import classify_route


def run_router_benchmark(
    client: OpenAI,
    questions: List[Dict[str, Any]],
    model: str,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> List[Dict[str, Any]]:
    """지정한 프롬프트로 Router의 경로 분류, 질문 분해, 호출 시간 및 오류를 기록한다."""
    get_router_prompt(prompt_version)

    evaluation_result = []

    for question in questions:
        start_time = time.perf_counter()

        route = None
        sql_question = None
        rag_question = None
        error = None

        expected_route = question["expected_route"]

        try:
            router_result = classify_route(
                client,
                question["question"],
                model,
                prompt_version=prompt_version,
            )

            route = router_result["route"]
            sql_question = router_result["sql_question"]
            rag_question = router_result["rag_question"]

        except Exception as e:
            error = f"{type(e).__name__}: {e}"

        elapsed_ms = (time.perf_counter() - start_time) * 1000

        correct = error is None and expected_route == route

        # 예상 경로를 기준으로 각 Tool의 지원 가능 여부를 확인한다.
        answerable_values = []

        if expected_route in ("sql", "both"):
            answerable_values.append(
                question.get("sql_answerable")
            )

        if expected_route in ("rag", "both"):
            answerable_values.append(
                question.get("rag_answerable")
            )

        # 기존 평가 데이터셋에는 answerable 정보가 없을 수 있다.
        support_type = None

        if answerable_values and all(
            isinstance(value, bool)
            for value in answerable_values
        ):
            if all(answerable_values):
                support_type = "supported"

            elif any(answerable_values):
                support_type = "partial"

            else:
                support_type = "unsupported"

        # 질문 분해는 both 경로를 대상으로 평가한다.
        decomposition_required = expected_route == "both"

        # 경로 분류에 실패한 경우 질문 분해도 실패로 처리한다.
        # 정상적으로 분류된 경우 의미적 평가 전까지 None을 유지한다.
        decomposition_default = (
            False if decomposition_required and not correct else None
        )

        required_sql_conditions = question.get(
            "required_sql_conditions", []
        )

        required_rag_conditions = question.get(
            "required_rag_conditions", []
        )

        sql_condition_results = [
            {
                "condition": condition,
                "preserved": decomposition_default,
            }
            for condition in required_sql_conditions
        ] if decomposition_required else []

        rag_condition_results = [
            {
                "condition": condition,
                "preserved": decomposition_default,
            }
            for condition in required_rag_conditions
        ] if decomposition_required else []

        result = {
            "question_id": question["question_id"],
            "question": question["question"],
            "category": question.get("category"),
            "expected_route": expected_route,
            "predicted_route": route,
            "correct": correct,

            # Tool별 지원 가능 여부
            "sql_answerable": question.get("sql_answerable"),
            "rag_answerable": question.get("rag_answerable"),
            "support_type": support_type,

            # 질문 분해 평가
            "expected_sql_question": question.get(
                "expected_sql_question"
            ),
            "expected_rag_question": question.get(
                "expected_rag_question"
            ),
            "predicted_sql_question": sql_question,
            "predicted_rag_question": rag_question,
            "decomposition_required": decomposition_required,
            "sql_decomposition_correct": decomposition_default,
            "rag_decomposition_correct": decomposition_default,

            # 필수 조건 보존 평가
            "required_sql_conditions": required_sql_conditions,
            "required_rag_conditions": required_rag_conditions,
            "sql_condition_results": sql_condition_results,
            "rag_condition_results": rag_condition_results,

            # 실행 지표
            "latency_ms": elapsed_ms,
            "error": error,
        }

        evaluation_result.append(result)

    return evaluation_result


def summarize_router_benchmark(
    results: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """경로 분류, 질문 분해, 필수 조건 보존 및 실행 지표를 집계한다."""

    if not results:
        raise ValueError(
            "Router benchmark results cannot be empty."
        )

    total_questions = len(results)
    correct_count = sum(row["correct"] for row in results)

    accuracy = correct_count / total_questions

    # 예상 경로별 분류 정확도
    route_accuracy = {}

    for route in ("rag", "sql", "both"):
        route_results = [
            row for row in results
            if row["expected_route"] == route
        ]

        route_accuracy[route] = (
            sum(row["correct"] for row in route_results)
            / len(route_results)
            if route_results else None
        )

    # 지원 가능 여부에 따른 분류 정확도
    support_accuracy = {}

    for support_type in ("supported", "unsupported", "partial"):
        support_results = [
            row for row in results
            if row.get("support_type") == support_type
        ]

        support_accuracy[support_type] = (
            sum(row["correct"] for row in support_results)
            / len(support_results)
            if support_results else None
        )

    # 질문 분해 평가 대상
    decomposition_results = [
        row for row in results
        if row.get("decomposition_required", False)
    ]

    sql_decomposition_scores = [
        row["sql_decomposition_correct"]
        for row in decomposition_results
    ]

    rag_decomposition_scores = [
        row["rag_decomposition_correct"]
        for row in decomposition_results
    ]

    # SQL과 RAG 질문이 모두 정확해야 해당 문항의 분해 성공으로 판단한다.
    decomposition_scores = []

    for row in decomposition_results:
        sql_correct = row["sql_decomposition_correct"]
        rag_correct = row["rag_decomposition_correct"]

        if sql_correct is False or rag_correct is False:
            decomposition_scores.append(False)

        elif sql_correct is True and rag_correct is True:
            decomposition_scores.append(True)

        else:
            decomposition_scores.append(None)

    # 필수 조건별 보존 평가 결과
    sql_condition_scores = [
        condition["preserved"]
        for row in decomposition_results
        for condition in row.get("sql_condition_results", [])
    ]

    rag_condition_scores = [
        condition["preserved"]
        for row in decomposition_results
        for condition in row.get("rag_condition_results", [])
    ]

    # 응답 시간 및 오류 집계
    latencies = sorted(row["latency_ms"] for row in results)

    average_latency = sum(latencies) / total_questions

    p95_index = math.ceil(total_questions * 0.95) - 1
    p95_latency = latencies[p95_index]

    error_count = sum(
        row["error"] is not None
        for row in results
    )

    return {
        "total_questions": total_questions,
        "correct_count": correct_count,
        "accuracy": accuracy,
        "route_accuracy": route_accuracy,
        "support_accuracy": support_accuracy,

        "decomposition": {
            "overall": _summarize_scores(
                decomposition_scores
            ),
            "sql": _summarize_scores(
                sql_decomposition_scores
            ),
            "rag": _summarize_scores(
                rag_decomposition_scores
            ),
        },

        "condition_preservation": {
            "overall": _summarize_scores(
                sql_condition_scores + rag_condition_scores
            ),
            "sql": _summarize_scores(
                sql_condition_scores
            ),
            "rag": _summarize_scores(
                rag_condition_scores
            ),
        },

        "average_latency_ms": average_latency,
        "p95_latency_ms": p95_latency,
        "error_count": error_count,
        "error_rate": error_count / total_questions,
    }


def _summarize_scores(
    scores: List[Any],
) -> Dict[str, Any]:
    """평가 완료, 미평가 및 정답 건수를 구분하여 집계한다."""

    total_count = len(scores)

    evaluated_count = sum(
        score is not None for score in scores
    )

    correct_count = sum(
        score is True for score in scores
    )

    return {
        "total_count": total_count,
        "evaluated_count": evaluated_count,
        "correct_count": correct_count,
        "incorrect_count": evaluated_count - correct_count,
        "pending_count": total_count - evaluated_count,
        "accuracy": (
            correct_count / evaluated_count
            if evaluated_count else None
        ),
        "evaluation_coverage": (
            evaluated_count / total_count
            if total_count else None
        ),
    }
