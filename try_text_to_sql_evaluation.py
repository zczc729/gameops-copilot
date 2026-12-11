"""Text-to-SQL을 5433 평가 DB의 읽기 전용 조회로 채점해 새 JSON에 저장한다."""

import argparse
import json
import re

from pathlib import Path
from dataclasses import asdict
from datetime import datetime

from src.agent.llm_client import create_llm_client
from src.agent.prompts.text_to_sql import (
    DEFAULT_PROMPT_VERSION,
    TEXT_TO_SQL_PROMPTS,
)
from src.agent.schema_context import get_schema_context
from src.agent.text_to_sql import DEFAULT_TEXT_TO_SQL_MODEL
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.evaluation_dataset import (
    load_evaluation_dataset,
    validate_evaluation_dataset,
)
from src.sql_tool.evaluation_runner import evaluate_dataset
from src.sql_tool.evaluation_metrics import calculate_evaluation_metrics

# ============================================================
# 실행 인자
# ============================================================

parser = argparse.ArgumentParser(description="Text-to-SQL evaluation")

parser.add_argument(
    "--prompt-version",
    type=str,
    choices=list(TEXT_TO_SQL_PROMPTS),
    default=DEFAULT_PROMPT_VERSION,
    help="Text-to-SQL prompt version",
)

args = parser.parse_args()


# ============================================================
# 평가 설정
# ============================================================

DATASET_PATH = Path("data/evaluation/text_to_sql_questions_v1.json")

MODEL = DEFAULT_TEXT_TO_SQL_MODEL
PROMPT_VERSION = args.prompt_version

RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

MODEL_NAME = re.sub(r"[^a-zA-Z0-9_-]", "_", MODEL)

REPORT_PATH = (
    Path("data/evaluation/text_to_sql_regression")
    / f"text_to_sql_{MODEL_NAME}_prompt_{PROMPT_VERSION}_{RUN_ID}.json"
)

if REPORT_PATH.exists():
    raise FileExistsError(f"Evaluation report already exists: {REPORT_PATH}")


# ============================================================
# 평가 환경 준비
# ============================================================

questions = load_evaluation_dataset(DATASET_PATH)
validate_evaluation_dataset(questions)

client = create_llm_client(
    base_url="http://127.0.0.1:11435/v1",
).with_options(max_retries=0)
schema_context = get_schema_context()
engine = create_sql_reader_engine()


# ============================================================
# 평가 실행
# ============================================================

try:
    if engine.url.port != 5433:
        raise RuntimeError("Expected evaluation database on port 5433.")

    print("=== Text-to-SQL Evaluation ===")
    print("Run ID:", RUN_ID)
    print("Model:", MODEL)
    print("Prompt version:", PROMPT_VERSION)
    print("Dataset:", DATASET_PATH)
    print("Database port:", engine.url.port)
    print("Total questions:", len(questions))
    print()

    results = evaluate_dataset(
        questions=questions,
        client=client,
        engine=engine,
        schema_context=schema_context,
        model=MODEL,
        prompt_version=PROMPT_VERSION,
    )

    metrics = calculate_evaluation_metrics(results)

    # ========================================================
    # 평가 지표 출력
    # ========================================================

    print()
    print("=== Evaluation Metrics ===")

    for key, value in metrics.items():
        if value is None:
            print(f"{key}: N/A")

        elif key.endswith(("_rate", "_accuracy")):
            print(f"{key}: {value:.2%}")

        elif key.endswith("_seconds"):
            print(f"{key}: {value:.3f}s")

        else:
            print(f"{key}: {value}")

    # ========================================================
    # 실패 문항 출력
    # ========================================================

    print()
    print("=== Failed Questions ===")

    for question, result in zip(questions, results):
        if not result.correct:
            print()
            print("ID:", question.id)
            print("Question:", question.question)
            print("Expected SQL:", question.expected_sql)
            print("Generated SQL:", result.generated_sql)
            print("Error type:", result.error_type)
            print("Error message:", result.error_message)

    # ========================================================
    # 평가 결과 저장
    # ========================================================

    report = {
        "run_id": RUN_ID,
        "model": MODEL,
        "prompt_version": PROMPT_VERSION,
        "dataset": str(DATASET_PATH),
        "database_port": engine.url.port,
        "total_questions": len(questions),
        "metrics": metrics,
        "results": [asdict(result) for result in results],
    }

    REPORT_PATH.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    # 기존 평가 결과를 덮어쓰지 않는다.
    with REPORT_PATH.open("x", encoding="utf-8") as file:
        json.dump(
            report,
            file,
            ensure_ascii=False,
            indent=4,
        )

    print()
    print("Report saved:", REPORT_PATH)

finally:
    engine.dispose()
    client.close()
