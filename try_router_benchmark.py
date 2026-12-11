
"""여러 Router 모델을 순차적으로 평가하고 결과를 저장한다."""

import json
import subprocess
import time

from pathlib import Path
from datetime import datetime
from typing import Dict, Any

from src.agent.llm_client import create_llm_client
from src.agent.prompts.router import DEFAULT_PROMPT_VERSION, get_router_prompt
from src.agent.router_benchmark import (
    run_router_benchmark,
    summarize_router_benchmark,
)


DATASET_PATH = Path(
    "data/evaluation/router_questions_v2.json"
)

OUTPUT_DIR = Path(
    "data/evaluation/router_evaluation"
)

PROMPT_VERSION = "v3"

MODELS = [
    "gemma4:e4b",
]


def get_ollama_models(command: str) -> Dict[str, str]:
    """설치 또는 실행 중인 Ollama 모델명과 모델 ID를 반환한다."""

    result = subprocess.run(
        ["ollama", command],
        capture_output=True,
        text=True,
        check=True,
    )

    models = {}

    for line in result.stdout.splitlines()[1:]:
        columns = line.split()

        if len(columns) >= 2:
            models[columns[0]] = columns[1]

    return models


def validate_models() -> Dict[str, str]:
    """평가 대상 모델의 설치 여부와 초기 메모리 상태를 확인한다."""

    installed_models = get_ollama_models("list")

    missing_models = [
        model for model in MODELS
        if model not in installed_models
    ]

    if missing_models:
        raise RuntimeError(
            f"Models not installed: {missing_models}"
        )

    running_models = get_ollama_models("ps")

    if running_models:
        raise RuntimeError(
            "Stop loaded models before benchmarking: "
            f"{list(running_models)}"
        )

    return installed_models


def stop_model(model: str) -> None:
    """모델을 종료하고 메모리 해제 여부를 확인한다."""

    subprocess.run(
        ["ollama", "stop", model],
        check=True,
    )

    deadline = time.monotonic() + 15

    while time.monotonic() < deadline:
        running_models = get_ollama_models("ps")

        if not running_models:
            print(
                f"Model unloaded: {model}",
                flush=True,
            )
            return

        time.sleep(0.5)

    raise RuntimeError(
        f"Ollama models remain loaded after stopping {model}: "
        f"{list(get_ollama_models('ps'))}"
    )


def save_json(
    path: Path,
    data: Dict[str, Any],
) -> None:
    """JSON 데이터를 임시 파일에 저장한 후 교체한다."""

    temp_path = path.with_suffix(".json.tmp")

    with temp_path.open("w", encoding="utf-8") as f:
        json.dump(
            data,
            f,
            ensure_ascii=False,
            indent=2,
        )

    temp_path.replace(path)


def main() -> None:
    prompt_version = PROMPT_VERSION
    get_router_prompt(prompt_version)

    # 평가 데이터셋 로드
    with DATASET_PATH.open("r", encoding="utf-8") as f:
        router_questions = json.load(f)

    if not router_questions:
        raise ValueError("Router evaluation dataset is empty.")

    # 모델 설치 여부 및 메모리 상태 확인
    installed_models = validate_models()

    # 실행별 결과 디렉터리 생성
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    output_dir = OUTPUT_DIR / run_id
    output_dir.mkdir(parents=True, exist_ok=False)

    # 전체 모델 평가 요약
    overall_summary = {
        "run_id": run_id,
        "dataset": str(DATASET_PATH),
        "prompt_version": prompt_version,
        "started_at": datetime.now().isoformat(),
        "completed_at": None,
        "total_questions": len(router_questions),
        "total_models": len(MODELS),
        "completed_models": 0,
        "models": [],
    }

    summary_path = output_dir / "summary.json"

    save_json(summary_path, overall_summary)

    # LLM Client 생성
    client = create_llm_client()

    print(f"Total models: {len(MODELS)}")
    print(f"Total questions: {len(router_questions)}")
    print(f"Output directory: {output_dir}")

    try:
        for index, model in enumerate(MODELS, start=1):

            print(f"\n{'=' * 60}")
            print(f"[{index}/{len(MODELS)}] Evaluating: {model}")
            print(f"{'=' * 60}", flush=True)

            started_at = datetime.now().isoformat()
            start_time = time.perf_counter()

            try:
                # Router 평가 실행
                results = run_router_benchmark(
                    client=client,
                    questions=router_questions,
                    model=model,
                    prompt_version=prompt_version,
                )

                summary = summarize_router_benchmark(results)

                elapsed_seconds = (
                    time.perf_counter() - start_time
                )

                # 경계 문항 정확도
                boundary_results = [
                    row for row in results
                    if row.get("support_type")
                    in ("unsupported", "partial")
                ]

                boundary_correct_count = sum(
                    row["correct"]
                    for row in boundary_results
                )

                summary["boundary_questions"] = len(
                    boundary_results
                )

                summary["boundary_correct_count"] = (
                    boundary_correct_count
                )

                summary["boundary_accuracy"] = (
                    boundary_correct_count / len(boundary_results)
                    if boundary_results else None
                )

                # 최초 문항과 이후 문항의 응답 시간 구분
                summary["first_question_latency_ms"] = (
                    results[0]["latency_ms"]
                )

                remaining_results = results[1:]

                summary["remaining_average_latency_ms"] = (
                    sum(
                        row["latency_ms"]
                        for row in remaining_results
                    ) / len(remaining_results)
                    if remaining_results else None
                )

                # 모델별 전체 평가 결과
                evaluation_result = {
                    "model": model,
                    "model_id": installed_models[model],
                    "dataset": str(DATASET_PATH),
                    "prompt_version": prompt_version,
                    "started_at": started_at,
                    "completed_at": datetime.now().isoformat(),
                    "elapsed_seconds": elapsed_seconds,
                    "summary": summary,
                    "results": results,
                }

                model_name = (
                    model.replace(":", "_")
                    .replace("/", "_")
                )

                output_path = output_dir / f"{model_name}.json"

                # 모델별 전체 결과 저장
                save_json(output_path, evaluation_result)

                # 전체 모델 요약에 현재 결과 추가
                overall_summary["models"].append({
                    "model": model,
                    "model_id": installed_models[model],
                    "elapsed_seconds": elapsed_seconds,
                    "result_file": output_path.name,
                    "summary": summary,
                })

                overall_summary["completed_models"] = len(
                    overall_summary["models"]
                )

                # 모델 평가가 끝날 때마다 전체 요약 저장
                save_json(summary_path, overall_summary)

                # 평가 결과 출력
                print(json.dumps(
                    summary,
                    ensure_ascii=False,
                    indent=2,
                ))

                print(f"Saved: {output_path}", flush=True)

            finally:
                # 정상 종료 및 예외 발생 시에도 모델 해제
                print(f"Stopping model: {model}", flush=True)

                stop_model(model)

        overall_summary["completed_at"] = (
            datetime.now().isoformat()
        )

        save_json(summary_path, overall_summary)

    finally:
        client.close()

    print("\nAll router benchmarks completed.")
    print(f"Summary saved: {summary_path}")


if __name__ == "__main__":
    main()
