
"""Answer Generation 모델 및 프롬프트 비교 평가를 실행한다."""

import hashlib
import json
import subprocess
import time

from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from openai import OpenAI

from src.agent.answer_benchmark import (
    run_answer_benchmark,
    summarize_answer_benchmark,
)
from src.agent.prompts.answer import get_answer_prompt


# ============================================================
# Benchmark 설정
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parent

DATASET_PATH = (
    PROJECT_ROOT
    / "data/evaluation/answer_generation_questions_v1.json"
)

OUTPUT_ROOT = (
    PROJECT_ROOT
    / "data/evaluation/answer_evaluation"
)

MODELS = [
    "gemma4:12b",
]

PROMPT_VERSIONS = [
    "v3",
]

BASE_URL = "http://localhost:11434/v1"
API_KEY = "ollama"

MODEL_STOP_TIMEOUT = 15


# ============================================================
# 공통 유틸리티
# ============================================================


def save_json(path: Path, data: Any) -> None:
    """임시 파일을 이용하여 JSON을 안전하게 저장한다."""
    path.parent.mkdir(parents=True, exist_ok=True)

    temporary_path = path.with_suffix(".json.tmp")

    with temporary_path.open("w", encoding="utf-8") as file:
        json.dump(
            data,
            file,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )

    temporary_path.replace(path)


def get_ollama_models(command: str) -> Dict[str, str]:
    """Ollama 모델 목록을 모델명과 ID의 딕셔너리로 반환한다."""
    if command not in ("list", "ps"):
        raise ValueError(f"Invalid Ollama command: {command}")

    result = subprocess.run(
        ["ollama", command],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )

    models = {}

    for line in result.stdout.splitlines()[1:]:
        fields = line.split()

        if len(fields) >= 2:
            models[fields[0]] = fields[1]

    return models


def validate_models(models: List[str]) -> Dict[str, str]:
    """평가 대상 모델의 설치 여부 및 초기 실행 상태를 검증한다."""
    installed_models = get_ollama_models("list")

    missing_models = [
        model
        for model in models
        if model not in installed_models
    ]

    if missing_models:
        raise ValueError(
            f"Models not installed: {missing_models}"
        )

    running_models = get_ollama_models("ps")

    if running_models:
        raise RuntimeError(
            "Ollama models are already running: "
            f"{list(running_models)}"
        )

    return installed_models


def stop_model(model: str) -> None:
    """사용한 모델을 언로드하고 메모리 해제를 확인한다."""
    running_models = get_ollama_models("ps")

    if model in running_models:
        subprocess.run(
            ["ollama", "stop", model],
            check=True,
            timeout=30,
        )

    deadline = time.monotonic() + MODEL_STOP_TIMEOUT

    while True:
        running_models = get_ollama_models("ps")

        if not running_models:
            print(f"Model unloaded: {model}")
            return

        if time.monotonic() >= deadline:
            raise RuntimeError(
                "Ollama model unload timeout. "
                f"Running models: {list(running_models)}"
            )

        time.sleep(0.5)


def validate_dataset(
    questions: List[Dict[str, Any]],
) -> None:
    """평가 실행에 필요한 기본 데이터셋 구조를 검증한다."""
    if not isinstance(questions, list):
        raise ValueError("Dataset must be a JSON array.")

    if len(questions) != 60:
        raise ValueError(
            f"Expected 60 questions, got {len(questions)}."
        )

    expected_categories = {
        "sql": 10,
        "rag": 10,
        "both": 10,
        "partial": 10,
        "unanswerable": 10,
        "truncated": 10,
    }

    required_fields = {
        "question_id",
        "category",
        "route",
        "question",
        "context",
        "answerability",
        "expected_answer",
        "required_facts",
        "required_citations",
        "forbidden_claims",
        "required_limitations",
        "evaluation_tags",
        "metadata",
    }

    question_ids = []

    for question in questions:
        if not isinstance(question, dict):
            raise ValueError(
                "Each question must be a dictionary."
            )

        missing_fields = required_fields - question.keys()

        if missing_fields:
            raise ValueError(
                f"Missing dataset fields: {missing_fields}"
            )

        question_id = question["question_id"]

        question_ids.append(question_id)

        if question["route"] not in ("sql", "rag", "both"):
            raise ValueError(
                f"Invalid route: {question_id}"
            )

        if question["answerability"] not in (
            "full",
            "partial",
            "none",
        ):
            raise ValueError(
                f"Invalid answerability: {question_id}"
            )

        for field in ("question", "context", "expected_answer"):
            value = question[field]

            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"Invalid {field}: {question_id}"
                )

        for field in (
            "required_facts",
            "required_citations",
            "forbidden_claims",
            "required_limitations",
            "evaluation_tags",
        ):
            value = question[field]

            if not isinstance(value, list) or not all(
                isinstance(item, str) and item.strip()
                for item in value
            ):
                raise ValueError(
                    f"Invalid {field}: {question_id}"
                )

        if not isinstance(question["metadata"], dict):
            raise ValueError(
                f"Invalid metadata: {question_id}"
            )

    if len(question_ids) != len(set(question_ids)):
        raise ValueError("Duplicate question IDs detected.")

    category_counts = Counter(
        question["category"]
        for question in questions
    )

    if dict(category_counts) != expected_categories:
        raise ValueError(
            f"Invalid category counts: {dict(category_counts)}"
        )


# ============================================================
# 출력
# ============================================================


def print_summary(summary: Dict[str, Any]) -> None:
    """의미 채점 전 확인 가능한 실행 성능을 출력한다."""
    overall = summary["overall"]

    latency = overall["latency"]
    answer_length = overall["answer_length"]

    print("-" * 80)

    print(f"Total questions: {overall['total_count']}")
    print(f"Successful answers: {overall['success_count']}")
    print(f"Errors: {overall['error_count']}")

    error_rate = overall["error_rate"]

    if error_rate is not None:
        print(f"Error rate: {error_rate:.2%}")

    average_latency = latency["average_latency_ms"]

    if average_latency is not None:
        print(
            f"Average latency: "
            f"{average_latency / 1000:.3f}s"
        )

    p95_latency = latency["p95_latency_ms"]

    if p95_latency is not None:
        print(
            f"P95 latency: "
            f"{p95_latency / 1000:.3f}s"
        )

    average_length = answer_length["average_answer_length"]

    if average_length is not None:
        print(
            f"Average answer length: "
            f"{average_length:.1f} characters"
        )

    print(
        "Pending evaluation: "
        f"{overall['evaluation_status']['pending']}"
    )

    print("-" * 80)


# ============================================================
# Benchmark 실행
# ============================================================


def main() -> None:
    # 데이터셋 로드 및 검증
    dataset_bytes = DATASET_PATH.read_bytes()

    questions = json.loads(
        dataset_bytes.decode("utf-8")
    )

    validate_dataset(questions)

    dataset_sha256 = hashlib.sha256(
        dataset_bytes
    ).hexdigest()

    # 모델 및 프롬프트 검증
    if not MODELS or not PROMPT_VERSIONS:
        raise ValueError(
            "Models and prompt versions must not be empty."
        )

    if len(MODELS) != len(set(MODELS)):
        raise ValueError("Duplicate models.")

    if len(PROMPT_VERSIONS) != len(set(PROMPT_VERSIONS)):
        raise ValueError("Duplicate prompt versions.")

    installed_models = validate_models(MODELS)

    prompt_hashes = {
        version: hashlib.sha256(
            get_answer_prompt(version).encode("utf-8")
        ).hexdigest()
        for version in PROMPT_VERSIONS
    }

    # 실행별 결과 디렉터리 생성
    run_id = datetime.now().strftime(
        "%Y%m%d_%H%M%S_%f"
    )

    output_dir = OUTPUT_ROOT / run_id

    output_dir.mkdir(
        parents=True,
        exist_ok=False,
    )

    configurations = [
        (model, version)
        for model in MODELS
        for version in PROMPT_VERSIONS
    ]

    total_configurations = len(configurations)

    aggregate_summary = {
        "run_id": run_id,
        "dataset": str(
            DATASET_PATH.relative_to(PROJECT_ROOT)
        ),
        "dataset_sha256": dataset_sha256,
        "question_count": len(questions),
        "models": MODELS,
        "prompt_versions": PROMPT_VERSIONS,
        "prompt_sha256": prompt_hashes,
        "configuration_count": total_configurations,
        "planned_generation_count": (
            total_configurations * len(questions)
        ),
        "completed_configurations": 0,
        "started_at": datetime.now().isoformat(),
        "completed_at": None,
        "status": "running",
        "error": None,
        "results": [],
    }

    summary_path = output_dir / "summary.json"

    save_json(summary_path, aggregate_summary)

    print("=" * 80)
    print("Answer Generation Benchmark")
    print(f"Run ID: {run_id}")
    print(f"Dataset: {DATASET_PATH}")
    print(f"Questions: {len(questions)}")
    print(f"Models: {MODELS}")
    print(f"Prompt versions: {PROMPT_VERSIONS}")
    print(
        "Total generations: "
        f"{len(questions) * total_configurations}"
    )
    print(f"Output directory: {output_dir}")
    print("=" * 80)

    client = OpenAI(
        base_url=BASE_URL,
        api_key=API_KEY,
    )

    try:
        for index, (model, prompt_version) in enumerate(
            configurations,
            start=1,
        ):
            running_models = get_ollama_models("ps")

            if running_models:
                raise RuntimeError(
                    "Models are still running before benchmark: "
                    f"{list(running_models)}"
                )

            model_id = installed_models[model]

            safe_model_name = (
                model.replace(":", "_")
                .replace("/", "_")
            )

            result_filename = (
                f"{safe_model_name}_{prompt_version}.json"
            )

            print("\n" + "=" * 80)

            print(
                f"[{index}/{total_configurations}] "
                f"{model} / {prompt_version}"
            )

            print(f"Model ID: {model_id}")
            print("=" * 80, flush=True)

            started_at = datetime.now().isoformat()
            started_time = time.perf_counter()

            try:
                # 답변 생성
                results = run_answer_benchmark(
                    client=client,
                    questions=questions,
                    model=model,
                    prompt_version=prompt_version,
                )

                elapsed_seconds = (
                    time.perf_counter() - started_time
                )

                completed_at = datetime.now().isoformat()

                # 실행 및 평가 지표 집계
                summary = summarize_answer_benchmark(
                    results
                )

                # 첫 문항과 이후 문항의 지연 시간 구분
                first_question_latency_ms = (
                    results[0]["latency_ms"]
                    if results
                    else None
                )

                remaining_latencies = [
                    result["latency_ms"]
                    for result in results[1:]
                ]

                remaining_average_latency_ms = (
                    sum(remaining_latencies)
                    / len(remaining_latencies)
                    if remaining_latencies
                    else None
                )

                # 모델 및 프롬프트 조합별 결과
                benchmark_result = {
                    "run_id": run_id,
                    "model": model,
                    "model_id": model_id,
                    "prompt_version": prompt_version,
                    "prompt_sha256": prompt_hashes[
                        prompt_version
                    ],
                    "dataset": str(
                        DATASET_PATH.relative_to(PROJECT_ROOT)
                    ),
                    "dataset_sha256": dataset_sha256,
                    "question_count": len(questions),
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "elapsed_seconds": elapsed_seconds,
                    "first_question_latency_ms": (
                        first_question_latency_ms
                    ),
                    "remaining_average_latency_ms": (
                        remaining_average_latency_ms
                    ),
                    "summary": summary,
                    "results": results,
                }

                result_path = output_dir / result_filename

                save_json(
                    result_path,
                    benchmark_result,
                )

                # 통합 Summary
                aggregate_summary["results"].append(
                    {
                        "model": model,
                        "model_id": model_id,
                        "prompt_version": prompt_version,
                        "prompt_sha256": prompt_hashes[
                            prompt_version
                        ],
                        "result_file": result_filename,
                        "started_at": started_at,
                        "completed_at": completed_at,
                        "elapsed_seconds": elapsed_seconds,
                        "first_question_latency_ms": (
                            first_question_latency_ms
                        ),
                        "remaining_average_latency_ms": (
                            remaining_average_latency_ms
                        ),
                        "summary": summary,
                    }
                )

                aggregate_summary[
                    "completed_configurations"
                ] = len(aggregate_summary["results"])

                save_json(
                    summary_path,
                    aggregate_summary,
                )

                print_summary(summary)

                print(f"Elapsed: {elapsed_seconds:.3f}s")
                print(f"Saved: {result_path}")

            finally:
                # 다음 조합 실행 전 Ollama 메모리 해제
                stop_model(model)

        aggregate_summary["status"] = "completed"

    except KeyboardInterrupt:
        aggregate_summary["status"] = "interrupted"
        aggregate_summary["error"] = "KeyboardInterrupt"
        raise

    except Exception as exc:
        aggregate_summary["status"] = "failed"
        aggregate_summary["error"] = (
            f"{type(exc).__name__}: {exc}"
        )
        raise

    finally:
        aggregate_summary["completed_at"] = (
            datetime.now().isoformat()
        )

        try:
            save_json(
                summary_path,
                aggregate_summary,
            )
        finally:
            client.close()

    print("\n" + "=" * 80)
    print("Benchmark completed.")
    print(f"Results: {output_dir}")
    print(f"Summary: {summary_path}")
    print("=" * 80)


if __name__ == "__main__":
    main()
