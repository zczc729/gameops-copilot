import json
import csv
from pathlib import Path
from typing import Any, Dict


def save_benchmark_json(
    results: Dict[str, Any],
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as file:
        json.dump(
            results,
            file,
            ensure_ascii=False,
            indent=2,
        )


def save_benchmark_csv(
    results: Dict[str, Any],
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "retriever",
        "hit_at_1",
        "hit_at_3",
        "mrr",
        "avg_latency_ms",
    ]

    with output_path.open(
        "w",
        encoding="utf-8-sig",
        newline="",
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()

        for retriever_name, metrics in results.items():
            writer.writerow(
                {
                    "retriever": retriever_name,
                    "hit_at_1": metrics["hit_at_1"],
                    "hit_at_3": metrics["hit_at_3"],
                    "mrr": metrics["mrr"],
                    "avg_latency_ms": metrics["avg_latency_ms"],
                }
            )
