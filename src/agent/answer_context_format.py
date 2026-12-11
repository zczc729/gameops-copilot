"""Evaluation-only wire formats for the same prepared Answer evidence."""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from src.agent.answer_context import PreparedAnswerContext
from src.agent.deterministic_compute import ComputationResult
from src.agent.evidence_processor import (
    analyze_rag_completeness,
    analyze_sql_completeness,
    format_rag_completeness_guidance,
    format_sql_completeness_guidance,
)
from src.agent.rag_semantic_metadata import RAG_METADATA_GUIDANCE, extract_rag_semantic_metadata
from src.agent.semantic_metadata import SQLProjectionMetadata

FORMATS = tuple(f"format_{letter}" for letter in "abcde")


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str, allow_nan=False)


def section(title: str, body: str) -> str:
    return f"[{title}]\n{body}"


@dataclass
class FormatEvidence:
    prepared: PreparedAnswerContext
    sql_metadata: list[SQLProjectionMetadata]
    calculations: list[ComputationResult]
    omitted_count: int = 0

    @property
    def sql_payload(self) -> dict:
        payload = self.prepared.sql_evidence.payload
        if payload is None:
            raise ValueError("Context format fixtures require successful SQL evidence.")
        return payload

    @property
    def sql_header(self) -> str:
        return self.prepared.sql_evidence.context.split("\nResult:\n", 1)[0] + "\nResult:\n"

    def fixed_sections(self) -> tuple[list[str], list[str]]:
        sql = [section("SQL Completeness", format_sql_completeness_guidance(
            analyze_sql_completeness(self.sql_payload)
        ))]
        if self.sql_metadata:
            sql.append(section("SQL Semantic Metadata", compact([asdict(m) for m in self.sql_metadata])))

        remaining = []
        if self.omitted_count:
            remaining.append(section("Derived Computation Coverage", compact({
                "included_computation_count": len(self.calculations),
                "omitted_computation_count": self.omitted_count,
                "omission_reason": "derived_context_budget",
            })))
        rag = self.prepared.rag_evidence
        if rag.status != "not_requested":
            remaining.append(rag.context)
        if rag.status == "success":
            remaining.append(section("RAG Completeness", format_rag_completeness_guidance(
                analyze_rag_completeness(rag)
            )))
            metadata = extract_rag_semantic_metadata(rag.documents)
            if metadata:
                remaining.append(section("RAG Semantic Metadata", compact({
                    "metadata_guidance": RAG_METADATA_GUIDANCE,
                    "documents": [asdict(item) for item in metadata],
                })))
        return sql, remaining


def reshape(evidence: FormatEvidence, variant: str) -> tuple[dict, list | dict | None]:
    if variant not in FORMATS:
        raise ValueError(f"Unknown context format: {variant}")

    payload = evidence.sql_payload
    records = evidence.calculations
    if variant == "format_a":
        return payload, [asdict(record) for record in records] or None
    if variant == "format_e":
        payload = dict(payload, rows=[
            [row[name] for name in payload["columns"]] for row in payload["rows"]
        ], row_value_order="columns")
    if not records:
        return payload, None

    definitions = {}
    by_row = defaultdict(dict)
    by_group = defaultdict(list)
    positions = {name: index for index, name in enumerate(payload["columns"])}
    for record in records:
        key = (record.column_name, record.operation)
        if key not in definitions:
            definitions[key] = {
                "id": f"d{len(definitions)}",
                "source_column_index": positions[record.column_name],
                "column_name": record.column_name,
                "operation": record.operation,
                "original_unit": record.original_unit,
                "computed_unit": record.computed_unit,
            }
        reference = definitions[key]["id"]
        value = str(record.computed_value)
        by_row[record.row_index][reference] = value
        by_group[reference].append({"row_index": record.row_index, "computed_value": value})

    if variant == "format_b":
        return payload, {"row_index_base": 0, "groups": [
            dict(definition, values=by_group[definition["id"]]) for definition in definitions.values()
        ]}

    payload = dict(payload, row_index_base=0, derived_columns=list(definitions.values()))
    if variant == "format_c":
        payload["rows"] = [
            {"original": row, **({"derived": by_row[index]} if index in by_row else {})}
            for index, row in enumerate(payload["rows"])
        ]
    elif variant == "format_d":
        payload["derived_values"] = [
            {"row_index": index, "values": values} for index, values in by_row.items()
        ]
    else:
        payload["derived_value_fields"] = ["row_index", "derived_column_id", "value"]
        payload["derived_values"] = [
            [index, reference, value] for index, values in by_row.items() for reference, value in values.items()
        ]
    return payload, None


def render_context(evidence: FormatEvidence, variant: str) -> str:
    payload, calculations = reshape(evidence, variant)
    sql, remaining = evidence.fixed_sections()
    if calculations is not None:
        sql.append(section("Deterministic Computation", compact(calculations)))
    return "\n\n".join([evidence.sql_header + compact(payload), *sql, *remaining])
