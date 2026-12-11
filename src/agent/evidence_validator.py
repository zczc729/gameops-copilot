from dataclasses import dataclass, fields, is_dataclass, replace
from typing import Any, List

from tokenizers import Tokenizer

from src.agent.answer import build_answer_messages
from src.agent.context_budget import count_answer_input_tokens
from src.agent.prompts.answer import DEFAULT_PROMPT_VERSION

from src.agent.deterministic_compute import (
    extract_computation_results,
    group_computation_results,
)

from src.agent.state import AgentState
from src.agent.evidence_processor import (
    ProcessedAnswerEvidence,
    analyze_sql_completeness,
    analyze_rag_completeness,
    limit_computation_results,
    format_processed_answer_evidence,
    process_answer_evidence,
)
from src.agent.answer_context import build_sql_result_payload, prepare_answer_context
from src.agent.semantic_metadata import extract_sql_projection_metadata
from src.agent.rag_semantic_metadata import extract_rag_semantic_metadata


@dataclass
class EvidenceValidationResult:
    """답변 근거의 검증 결과를 보존한다."""

    valid: bool
    errors: List[str]


def _same_value(actual: Any, expected: Any) -> bool:
    """Compare evidence without Python's cross-type numeric equality."""
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, dict):
        expected_keys = {(type(key), key) for key in expected}
        return (
            {(type(key), key) for key in actual} == expected_keys
            and all(_same_value(actual[key], value) for key, value in expected.items())
        )
    if isinstance(actual, (list, tuple)):
        return len(actual) == len(expected) and all(
            _same_value(item, reference) for item, reference in zip(actual, expected)
        )
    if is_dataclass(actual):
        return all(
            _same_value(getattr(actual, field.name), getattr(expected, field.name))
            for field in fields(actual)
        )
    return actual == expected


def validate_sql_evidence(
    state: AgentState,
    evidence: ProcessedAnswerEvidence,
) -> List[str]:
    """SQL 근거와 원본 조회 결과의 정합성을 검증한다."""

    errors: List[str] = []

    sql_evidence = evidence.prepared.sql_evidence

    if sql_evidence.status != "success":
        return errors

    sql_result = state.get("sql_result")
    payload = sql_evidence.payload

    if not _same_value(sql_evidence.query, sql_result.executed_sql):
        errors.append("SQL query does not match the executed SQL.")

    if len(payload["rows"]) > len(sql_result.rows):
        errors.append("Included SQL row count exceeds the original row count.")
        return errors

    if sql_result.rows and not payload["rows"]:
        errors.append("All returned SQL rows have been excluded.")
        return errors

    expected_payload = build_sql_result_payload(
        result=sql_result,
        included_row_count=len(payload["rows"]),
    )

    if not _same_value(payload, expected_payload):
        errors.append("SQL payload does not match the original result.")

    expected_completeness = analyze_sql_completeness(expected_payload)

    if not _same_value(evidence.sql_completeness, expected_completeness):
        errors.append("SQL completeness does not match the payload.")

    return errors


def validate_rag_evidence(
    state: AgentState,
    evidence: ProcessedAnswerEvidence,
) -> List[str]:
    """RAG 근거와 원본 검색 결과의 정합성을 검증한다."""

    errors: List[str] = []

    rag_evidence = evidence.prepared.rag_evidence

    if rag_evidence.status != "success":
        return errors

    original_documents = state["rag_documents"]
    included_documents = rag_evidence.documents

    if not _same_value(rag_evidence.retrieved_document_count, len(original_documents)):
        errors.append("Retrieved RAG document count does not match the original result.")
        return errors

    if not included_documents or len(original_documents) < len(included_documents):
        errors.append("Included RAG document count is invalid.")
        return errors

    if not _same_value(included_documents, original_documents[:len(included_documents)]):
        errors.append("RAG documents do not match the original retrieval result.")

    expected_completeness = analyze_rag_completeness(rag_evidence)

    if not _same_value(evidence.rag_completeness, expected_completeness):
        errors.append("RAG completeness does not match the evidence.")

    return errors


def validate_semantic_metadata(
    evidence: ProcessedAnswerEvidence,
) -> List[str]:
    """SQL과 RAG의 의미 메타데이터를 검증한다."""

    sql_evidence = evidence.prepared.sql_evidence
    rag_evidence = evidence.prepared.rag_evidence

    expected_sql_metadata = []
    expected_rag_metadata = []

    if sql_evidence.status == "success":
        expected_sql_metadata = extract_sql_projection_metadata(
            query=sql_evidence.query,
            output_columns=sql_evidence.payload["columns"],
        )

    if rag_evidence.status == "success":
        expected_rag_metadata = extract_rag_semantic_metadata(
            documents=rag_evidence.documents,
        )

    expected = replace(evidence, sql_metadata=expected_sql_metadata, rag_metadata=expected_rag_metadata)
    return _semantic_metadata_errors(evidence, expected)


def _semantic_metadata_errors(
    evidence: ProcessedAnswerEvidence, expected: ProcessedAnswerEvidence,
) -> List[str]:
    errors = []
    if not _same_value(evidence.sql_metadata, expected.sql_metadata):
        errors.append("SQL semantic metadata does not match the evidence.")
    if not _same_value(evidence.rag_metadata, expected.rag_metadata):
        errors.append("RAG semantic metadata does not match the evidence.")
    return errors


def validate_computation_results(
    evidence: ProcessedAnswerEvidence,
) -> List[str]:
    """파생 계산값과 생략 개수의 정합성을 검증한다."""

    sql_evidence = evidence.prepared.sql_evidence
    expected_groups = {"row_index_base": 0, "groups": []}

    if sql_evidence.status == "success":
        computation_results = extract_computation_results(
            payload=sql_evidence.payload,
            metadata_list=evidence.sql_metadata,
        )

        expected_groups = group_computation_results(
            results=computation_results,
            columns=sql_evidence.payload["columns"],
        )

    expected_evidence = replace(
        evidence,
        grouped_computations=expected_groups,
        omitted_computation_count=0,
    )

    expected_evidence = limit_computation_results(
        expected_evidence, _included_computation_count(evidence),
    )
    return _computation_results_errors(evidence, expected_evidence)


def _included_computation_count(evidence: ProcessedAnswerEvidence) -> int:
    return sum(len(group["values"]) for group in evidence.grouped_computations["groups"])


def _computation_results_errors(
    evidence: ProcessedAnswerEvidence, expected: ProcessedAnswerEvidence,
) -> List[str]:
    errors = []
    if not _same_value(evidence.grouped_computations, expected.grouped_computations):
        errors.append("Computation results do not match the expected results.")
    if not _same_value(evidence.omitted_computation_count, expected.omitted_computation_count):
        errors.append("Omitted computation count is incorrect.")
    return errors


def validate_answer_evidence(
    state: AgentState,
    evidence: ProcessedAnswerEvidence,
    context: str,
    tokenizer: Tokenizer,
    input_budget: int,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    *,
    legacy_context: bool = False,
) -> EvidenceValidationResult:
    """원본에 대한 내부 근거 정합성과 실제 전달 Context를 검증한다."""

    errors: List[str] = []

    try:
        errors.extend(validate_sql_evidence(state, evidence))
        errors.extend(validate_rag_evidence(state, evidence))

        if errors:
            return EvidenceValidationResult(valid=False, errors=errors)

        sql_evidence = evidence.prepared.sql_evidence
        rag_evidence = evidence.prepared.rag_evidence
        sql_result = state.get("sql_result")

        row_count = (
            len(sql_evidence.payload["rows"])
            if sql_evidence.status == "success"
            else int(bool(sql_result and sql_result.rows))
        )

        document_count = (
            len(rag_evidence.documents)
            if rag_evidence.status == "success"
            else 1
        )

        expected_prepared = prepare_answer_context(
            state,
            included_row_count=row_count,
            included_document_count=document_count,
        )

        if not _same_value(evidence.prepared, expected_prepared):
            errors.append("Prepared evidence does not match the original state.")

        if sql_evidence.status != "success" and evidence.sql_completeness is not None:
            errors.append("Unexpected SQL completeness.")

        if rag_evidence.status != "success" and evidence.rag_completeness is not None:
            errors.append("Unexpected RAG completeness.")

        if errors:
            return EvidenceValidationResult(valid=False, errors=errors)

        expected_evidence = process_answer_evidence(expected_prepared)
        if not legacy_context:
            expected_evidence = limit_computation_results(
                expected_evidence, _included_computation_count(evidence),
            )
        errors.extend(_semantic_metadata_errors(evidence, expected_evidence))

        if errors:
            return EvidenceValidationResult(valid=False, errors=errors)

        errors.extend(_computation_results_errors(evidence, expected_evidence))

        if errors:
            return EvidenceValidationResult(valid=False, errors=errors)

        # Keep the Full serialization check for internal values whose
        # representations can differ even when Python considers them equal.
        expected_full = format_processed_answer_evidence(expected_evidence)
        actual_full = format_processed_answer_evidence(evidence)
        if legacy_context:
            if actual_full != expected_full:
                errors.append("Internal evidence serialization does not match the original state.")
            if context != expected_prepared.context or context != evidence.prepared.context:
                errors.append("Final context does not match the processed evidence.")
        elif context != expected_full or context != actual_full:
            errors.append("Final context does not match the processed evidence.")

        messages = build_answer_messages(
            question=state["question"],
            context=context,
            prompt_version=prompt_version,
        )

        input_tokens = count_answer_input_tokens(tokenizer, messages)

        if input_tokens > input_budget:
            errors.append("Final context exceeds the input token budget.")

    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as exc:
        errors.append(f"Invalid evidence structure: {exc}")

    return EvidenceValidationResult(
        valid=not errors,
        errors=errors,
    )
