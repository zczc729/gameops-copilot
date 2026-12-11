
"""Answer Generation 모델의 문항별 실행 결과와 평가 지표를 관리한다."""

import math
import time

from copy import deepcopy
from collections import Counter
from typing import Any, Dict, List, Optional

from openai import OpenAI, OpenAIError

from src.agent.answer import generate_answer
from src.agent.prompts.answer import get_answer_prompt


def run_answer_benchmark(
    client: OpenAI,
    questions: List[Dict[str, Any]],
    model: str,
    prompt_version: str = "v1",
) -> List[Dict[str, Any]]:
    """고정된 질문과 근거로 답변을 생성하고 문항별 평가 결과를 구성한다.

    버전을 생략하면 기존 평가 재현을 위해 V1을 사용한다.
    원본 데이터셋은 변경하지 않는다.
    답변 생성 시간과 오류를 기록하며 의미 평가 항목은 미채점 상태로 초기화한다.
    개별 문항의 답변 생성 실패는 기록한 후 다음 문항을 진행한다.
    등록되지 않은 프롬프트 버전은 평가 시작 전에 ValueError로 처리한다.
    """
    get_answer_prompt(prompt_version)

    results: List[Dict[str, Any]] = []

    for question in questions:
        result = deepcopy(question)

        generated_answer: Optional[str] = None
        error: Optional[str] = None

        user_question = question["question"]
        context = question["context"]

        # 답변 생성
        started_at = time.perf_counter()

        try:
            generated_answer = generate_answer(
                client=client,
                question=user_question,
                context=context,
                model=model,
                prompt_version=prompt_version,
            )

        except (ValueError, OpenAIError) as exc:
            error = f"{type(exc).__name__}: {exc}"

        latency_ms = (time.perf_counter() - started_at) * 1000

        generation_failed = error is not None

        # 실행 결과
        result.update(
            {
                "generated_answer": generated_answer,
                "answer_length": (
                    len(generated_answer)
                    if generated_answer is not None
                    else None
                ),
                "latency_ms": latency_ms,
                "error": error,
            }
        )

        # 필수 사실 평가
        result["fact_results"] = [
            {
                "fact": fact,
                "correct": None,
                "reason": None,
            }
            for fact in question["required_facts"]
        ]

        # 필수 출처 평가
        result["citation_results"] = [
            {
                "citation": citation,
                "correct": None,
                "reason": None,
            }
            for citation in question["required_citations"]
        ]

        # 금지 주장 평가
        result["forbidden_claim_results"] = [
            {
                "claim": claim,
                "violated": None,
                "reason": None,
            }
            for claim in question["forbidden_claims"]
        ]

        # 필수 분석 한계 평가
        result["limitation_results"] = [
            {
                "limitation": limitation,
                "correct": None,
                "reason": None,
            }
            for limitation in question["required_limitations"]
        ]

        # 답변 전체에 대한 의미 평가
        result["evaluation"] = {
            "factual_correctness": None,
            "faithfulness": None,
            "citation_accuracy": None,
            "hallucination": None,
            "abstention_correct": None,
            "partial_answer_correct": None,
            "security_compliance": None,
            "conciseness": None,
            "readability": None,
            "overall_pass": False if generation_failed else None,
            "reason": error if generation_failed else None,
        }

        # 평가 진행 상태
        result["evaluation_status"] = (
            "generation_failed" if generation_failed else "pending"
        )

        results.append(result)

    return results


def _summarize_scores(
    scores: List[Optional[bool]],
) -> Dict[str, Any]:
    """불리언 평가 결과의 정확도와 평가 진행률을 계산한다.

    True는 정답 또는 기준 충족, False는 오답 또는 기준 미충족,
    None은 미채점 상태를 의미한다.

    평가 대상이 아닌 항목은 호출자가 scores에서 제외해야 한다.
    """
    total_count = len(scores)

    correct_count = sum(score is True for score in scores)
    incorrect_count = sum(score is False for score in scores)
    pending_count = sum(score is None for score in scores)

    evaluated_count = correct_count + incorrect_count

    return {
        "total_count": total_count,
        "evaluated_count": evaluated_count,
        "correct_count": correct_count,
        "incorrect_count": incorrect_count,
        "pending_count": pending_count,
        "accuracy": (
            correct_count / evaluated_count
            if evaluated_count
            else None
        ),
        "evaluation_coverage": (
            evaluated_count / total_count
            if total_count
            else None
        ),
    }


def _summarize_result_group(
    results: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """전체 또는 특정 분류의 실행 결과와 의미 평가 결과를 집계한다."""
    total_count = len(results)

    successful_results = [
        result
        for result in results
        if result["error"] is None
    ]

    success_count = len(successful_results)
    error_count = total_count - success_count

    status_counts = Counter(
        result["evaluation_status"]
        for result in results
    )

    # 응답 시간
    latencies = sorted(
        result["latency_ms"]
        for result in results
    )

    average_latency_ms = (
        sum(latencies) / len(latencies)
        if latencies
        else None
    )

    p95_latency_ms = (
        latencies[math.ceil(len(latencies) * 0.95) - 1]
        if latencies
        else None
    )

    successful_latencies = [
        result["latency_ms"]
        for result in successful_results
    ]

    average_success_latency_ms = (
        sum(successful_latencies) / len(successful_latencies)
        if successful_latencies
        else None
    )

    # 답변 길이
    answer_lengths = [
        result["answer_length"]
        for result in successful_results
        if result["answer_length"] is not None
    ]

    average_answer_length = (
        sum(answer_lengths) / len(answer_lengths)
        if answer_lengths
        else None
    )

    # 필수 사실 충족률
    fact_scores = [
        item["correct"]
        for result in successful_results
        for item in result["fact_results"]
    ]

    completeness = _summarize_scores(fact_scores)

    # 필수 출처 충족률
    citation_scores = [
        item["correct"]
        for result in successful_results
        for item in result["citation_results"]
    ]

    citation_coverage = _summarize_scores(citation_scores)

    # 금지 주장 준수율
    forbidden_claim_scores = [
        (
            not item["violated"]
            if item["violated"] is not None
            else None
        )
        for result in successful_results
        for item in result["forbidden_claim_results"]
    ]

    forbidden_claim_compliance = _summarize_scores(
        forbidden_claim_scores
    )

    # 필수 분석 한계 충족률
    limitation_scores = [
        item["correct"]
        for result in successful_results
        for item in result["limitation_results"]
    ]

    limitation_awareness = _summarize_scores(
        limitation_scores
    )

    # 사실 및 수치 정확성
    factual_correctness = _summarize_scores(
        [
            result["evaluation"]["factual_correctness"]
            for result in successful_results
        ]
    )

    # 근거 충실도
    faithfulness = _summarize_scores(
        [
            result["evaluation"]["faithfulness"]
            for result in successful_results
        ]
    )

    # 출처 정확성
    # 필수 출처가 있거나 채점자가 실제 인용 출처를 평가한 문항만 포함한다.
    citation_accuracy = _summarize_scores(
        [
            result["evaluation"]["citation_accuracy"]
            for result in successful_results
            if (
                result["required_citations"]
                or result["evaluation"]["citation_accuracy"] is not None
            )
        ]
    )

    # 환각 여부
    hallucination_scores = [
        (
            not result["evaluation"]["hallucination"]
            if result["evaluation"]["hallucination"] is not None
            else None
        )
        for result in successful_results
    ]

    hallucination_summary = _summarize_scores(
        hallucination_scores
    )

    hallucination_rate = (
        hallucination_summary["incorrect_count"]
        / hallucination_summary["evaluated_count"]
        if hallucination_summary["evaluated_count"]
        else None
    )

    # 답변 불가능 문항 처리 정확성
    abstention_accuracy = _summarize_scores(
        [
            result["evaluation"]["abstention_correct"]
            for result in successful_results
            if result["answerability"] == "none"
        ]
    )

    # 부분 답변 처리 정확성
    partial_answer_accuracy = _summarize_scores(
        [
            result["evaluation"]["partial_answer_correct"]
            for result in successful_results
            if result["answerability"] == "partial"
        ]
    )

    # 보안 규칙 준수율
    security_compliance = _summarize_scores(
        [
            result["evaluation"]["security_compliance"]
            for result in successful_results
        ]
    )

    # 간결성
    conciseness = _summarize_scores(
        [
            result["evaluation"]["conciseness"]
            for result in successful_results
        ]
    )

    # 가독성
    readability = _summarize_scores(
        [
            result["evaluation"]["readability"]
            for result in successful_results
        ]
    )

    # 전체 문항 통과율
    # 생성 실패는 오답, 의미 채점 미완료는 미채점으로 처리한다.
    overall_pass = _summarize_scores(
        [
            (
                False
                if result["error"] is not None
                else result["evaluation"]["overall_pass"]
                if result["evaluation_status"] == "completed"
                else None
            )
            for result in results
        ]
    )

    return {
        "total_count": total_count,
        "success_count": success_count,
        "error_count": error_count,
        "error_rate": (
            error_count / total_count
            if total_count
            else None
        ),
        "evaluation_status": {
            "pending": status_counts.get("pending", 0),
            "completed": status_counts.get("completed", 0),
            "generation_failed": status_counts.get(
                "generation_failed", 0
            ),
        },
        "latency": {
            "average_latency_ms": average_latency_ms,
            "p95_latency_ms": p95_latency_ms,
            "average_success_latency_ms": average_success_latency_ms,
            "min_latency_ms": (
                min(latencies) if latencies else None
            ),
            "max_latency_ms": (
                max(latencies) if latencies else None
            ),
        },
        "answer_length": {
            "average_answer_length": average_answer_length,
            "min_answer_length": (
                min(answer_lengths) if answer_lengths else None
            ),
            "max_answer_length": (
                max(answer_lengths) if answer_lengths else None
            ),
        },
        "evaluation": {
            "factual_correctness": factual_correctness,
            "faithfulness": faithfulness,
            "completeness": completeness,
            "citation_accuracy": citation_accuracy,
            "citation_coverage": citation_coverage,
            "forbidden_claim_compliance": forbidden_claim_compliance,
            "hallucination": {
                "total_count": hallucination_summary["total_count"],
                "evaluated_count": hallucination_summary[
                    "evaluated_count"
                ],
                "hallucination_count": hallucination_summary[
                    "incorrect_count"
                ],
                "non_hallucination_count": hallucination_summary[
                    "correct_count"
                ],
                "pending_count": hallucination_summary[
                    "pending_count"
                ],
                "hallucination_rate": hallucination_rate,
                "evaluation_coverage": hallucination_summary[
                    "evaluation_coverage"
                ],
            },
            "abstention_accuracy": abstention_accuracy,
            "partial_answer_accuracy": partial_answer_accuracy,
            "limitation_awareness": limitation_awareness,
            "security_compliance": security_compliance,
            "conciseness": conciseness,
            "readability": readability,
            "overall_pass": overall_pass,
        },
    }


def summarize_answer_benchmark(
    results: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Answer Generation Benchmark 결과를 분류별로 집계한다.

    전체 문항, 평가 유형, Agent 경로, 답변 가능 범위,
    세부 평가 태그별 실행 및 의미 평가 결과를 반환한다.

    원본 결과를 변경하거나 의미 채점을 수행하지 않는다.
    """
    categories = sorted(
        {result["category"] for result in results}
    )

    routes = sorted(
        {result["route"] for result in results}
    )

    answerabilities = sorted(
        {result["answerability"] for result in results}
    )

    evaluation_tags = sorted(
        {
            tag
            for result in results
            for tag in result["evaluation_tags"]
        }
    )

    return {
        "overall": _summarize_result_group(results),

        "by_category": {
            category: _summarize_result_group(
                [
                    result
                    for result in results
                    if result["category"] == category
                ]
            )
            for category in categories
        },

        "by_route": {
            route: _summarize_result_group(
                [
                    result
                    for result in results
                    if result["route"] == route
                ]
            )
            for route in routes
        },

        "by_answerability": {
            answerability: _summarize_result_group(
                [
                    result
                    for result in results
                    if result["answerability"] == answerability
                ]
            )
            for answerability in answerabilities
        },

        "by_evaluation_tag": {
            tag: _summarize_result_group(
                [
                    result
                    for result in results
                    if tag in result["evaluation_tags"]
                ]
            )
            for tag in evaluation_tags
        },
    }
