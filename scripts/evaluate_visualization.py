"""보관된 Phase 6 구조화 근거를 변경 없이 읽어 시각화를 평가한다.

프로젝트 루트에서 ./gameops/bin/python -m scripts.evaluate_visualization 으로 실행한다.
"""

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
import json
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from pydantic import TypeAdapter

from src.agent.answer_context import PreparedAnswerContext, PreparedRAGEvidence, PreparedSQLEvidence
from src.agent.evidence_processor import ProcessedAnswerEvidence, RAGCompleteness, SQLCompleteness
from src.agent.rag_semantic_metadata import RAGDocumentMetadata
from src.agent.semantic_metadata import SQLProjectionMetadata
from src.rag.document import RAGDocument
from src.visualization.builder import OmissionReason, build_visualization
from src.visualization.models import Visualization


ARCHIVE = (
    Path(__file__).resolve().parents[1] / "data/evaluation/end_to_end_evaluation"
    / "20261207_152412_442b16a3ce9d/results.json"
)
_DECODERS = {"date": date.fromisoformat, "datetime": datetime.fromisoformat, "decimal": Decimal}
_ADAPTER = TypeAdapter(Visualization)


def decode_archived_value(value: dict):
    if value.keys() == {"type", "value"} and value["type"] in _DECODERS:
        return _DECODERS[value["type"]](value["value"])
    return value


def restore_answer_evidence(record: dict) -> ProcessedAnswerEvidence | None:
    actual = record["actual"]
    archive = actual["evidence"]
    saved = archive["processed"]
    if saved is None:
        return None
    if not archive["validation"]["valid"] or not archive["scope"]["answer_request_observed"]:
        raise ValueError("Evidence was not validated and observed in the Answer request.")

    prepared = saved["prepared"]
    sql = PreparedSQLEvidence(**prepared["sql_evidence"])
    if sql.status == "success":
        executor = actual["sql"]["result"]
        payload = sql.payload
        if (
            sql.query != executor["executed_sql"]
            or payload["columns"] != executor["columns"]
            or payload["rows"] != executor["rows"][:payload["included_row_count"]]
            or payload["original_row_count"] != len(executor["rows"])
            or payload["truncated"] != executor["truncated"]
        ):
            raise ValueError("Saved Answer Evidence does not match the recorded execution.")

    rag = prepared["rag_evidence"]
    return ProcessedAnswerEvidence(
        prepared=PreparedAnswerContext(
            sql_evidence=sql,
            rag_evidence=PreparedRAGEvidence(
                **{**rag, "documents": [RAGDocument(**document) for document in rag["documents"]]}
            ),
            context=prepared["context"],
        ),
        sql_completeness=SQLCompleteness(**saved["sql_completeness"]) if saved["sql_completeness"] else None,
        sql_metadata=[SQLProjectionMetadata(**metadata) for metadata in saved["sql_metadata"]],
        grouped_computations=saved["grouped_computations"],
        rag_completeness=RAGCompleteness(**saved["rag_completeness"]) if saved["rag_completeness"] else None,
        rag_metadata=[RAGDocumentMetadata(**metadata) for metadata in saved["rag_metadata"]],
        omitted_computation_count=saved["omitted_computation_count"],
    )


def check_chart(chart: Visualization, evidence: ProcessedAnswerEvidence, provenance: dict) -> dict:
    payload = evidence.prepared.sql_evidence.payload
    rows = payload["rows"]
    metrics = [metadata for metadata in evidence.sql_metadata if metadata.aggregation is not None]
    dimensions = [metadata for metadata in evidence.sql_metadata if metadata.aggregation is None]

    def matches(values, row) -> bool:
        expected = [row[metadata.output_name] for metadata in metrics]
        if len(values) != len(expected):
            return False
        for value, original in zip(values, expected):
            if isinstance(original, Decimal):
                if isinstance(value, str):
                    if value != str(original):
                        return False
                elif Decimal(value) != original:
                    return False
            elif type(value) is not type(original) or value != original:
                return False
        return True

    if chart.type == "kpi":
        matched = len(rows) == 1 and matches([item.value for item in chart.data], rows[0])
        output_metrics = [item.metric for item in chart.data]
        mapping = not dimensions
    else:
        dimension = dimensions[0]
        expected_keys = [row[dimension.output_name] for row in rows]
        if chart.dimension.type == "day":
            expected_keys = [value.isoformat() for value in expected_keys]
        if chart.type == "bar":
            pairs = [(point.category, (point.value,)) for point in chart.data]
        elif chart.type == "line":
            pairs = [(point.day, (point.value,)) for point in chart.data]
        else:
            pairs = [(row.key, row.values) for row in chart.data]
        rows_by_key = dict(zip(expected_keys, rows))
        ordered_keys = sorted(expected_keys) if chart.dimension.type == "day" else expected_keys
        matched = [key for key, _ in pairs] == ordered_keys and all(
            matches(values, rows_by_key[key]) for key, values in pairs
        )
        output_metrics = chart.metrics if chart.type == "table" else [chart.metric]
        mapping = len(dimensions) == 1 and chart.dimension.source_column == dimension.source_column
    semantic_mapping = mapping and len(output_metrics) == len(metrics) and all(
        (output.source_column, output.aggregation, output.distinct, output.unit)
        == (metadata.source_column, metadata.aggregation, metadata.distinct, metadata.unit)
        for output, metadata in zip(output_metrics, metrics)
    )
    sources = list(chart.source_views)
    return {
        "values_and_row_mapping_match": matched and chart.scope.row_count == len(rows),
        "metric_metadata_matches": semantic_mapping,
        "sources_match": all(sources == provenance[field] for field in (
            "actual_executed_views", "actually_provided_views", "reported_views",
        )),
        "json_round_trip": _ADAPTER.validate_json(chart.model_dump_json()) == chart,
    }


def evaluate(records: list[dict], include_visualizations: bool) -> dict:
    cases, measured = [], []
    for record in records:
        case = {"id": record["question_id"]}
        try:
            evidence = restore_answer_evidence(record)
            before = deepcopy(evidence)
            started = perf_counter_ns()
            result = build_visualization(evidence)
            measured.append((perf_counter_ns() - started) / 1_000_000)
            repeated = build_visualization(evidence)
            case.update(
                input="archived_answer_evidence" if evidence else "missing_answer_evidence",
                evidence_unchanged=evidence == before,
                deterministic=result == repeated,
            )
            if isinstance(result, OmissionReason):
                case.update(result="omitted", reason=result.value)
            else:
                case.update(result=result.type, **check_chart(result, evidence, record["automatic"]["provenance"]))
                if include_visualizations:
                    case["visualization"] = result.model_dump(mode="json")
        except Exception as error:
            case.update(result="internal_error", error_type=type(error).__name__)
        cases.append(case)

    generated = [case for case in cases if case["result"] not in ("omitted", "internal_error")]
    checks = ("values_and_row_mapping_match", "metric_metadata_matches", "sources_match", "json_round_trip")
    return {
        "inputs": len(cases),
        "archived_evidence": sum(case.get("input") == "archived_answer_evidence" for case in cases),
        "generated": len(generated),
        "by_type": dict(Counter(case["result"] for case in generated)),
        "omitted": dict(Counter(case["reason"] for case in cases if case["result"] == "omitted")),
        "unexpected_errors": sum(case["result"] == "internal_error" for case in cases),
        "deterministic": sum(case.get("deterministic", False) for case in cases),
        "unchanged_inputs": sum(case.get("evidence_unchanged", False) for case in cases),
        "generated_checks_passed": {check: sum(case[check] for case in generated) for check in checks},
        "builder_ms": {
            "samples": len(measured),
            "total": sum(measured),
            "median": median(measured) if measured else None,
            "p95": sorted(measured)[ceil(len(measured) * 0.95) - 1] if measured else None,
            "max": max(measured, default=None),
        },
        "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--include-visualizations", action="store_true")
    args = parser.parse_args()
    with args.archive.open(encoding="utf-8") as archive:
        records = json.load(archive, object_hook=decode_archived_value)
    summary = evaluate(records, args.include_visualizations)
    print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
    valid = (
        summary["inputs"] > 0
        and summary["unexpected_errors"] == 0
        and summary["deterministic"] == summary["unchanged_inputs"] == summary["inputs"]
        and all(count == summary["generated"] for count in summary["generated_checks_passed"].values())
    )
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
