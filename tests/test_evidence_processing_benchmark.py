"""Evaluation A must retain source scope and preserve failed-call telemetry."""

from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

import try_evidence_processing_benchmark as benchmark
from scripts.evidence_processing_sources import legacy_evidence, replay_sql, sql_fingerprint
from src.agent.answer_context import build_sql_result_payload, format_selected_sql_evidence
from src.sql_tool.sql_executor import SQLExecutionResult

QUERY = "SELECT duration_seconds FROM ops.v_session_details ORDER BY session_id"


def test_sql_replay_validates_hidden_rows_and_retains_db_types(monkeypatch):
    rows = [{"duration_seconds": Decimal("95.000000")}, {"duration_seconds": Decimal("102.000000")}]
    original = SQLExecutionResult(["duration_seconds"], rows, False, QUERY)
    archived = build_sql_result_payload(original, 1)
    legacy = format_selected_sql_evidence(QUERY, archived)
    metadata = {
        "validated_query": QUERY, "executor_row_limit": 500, "executor_byte_limit": 1024 * 1024,
        "executor_row_count": 2, "executor_truncated": False, "result_sha256": sql_fingerprint(original),
        "context_status": "success", "context_included_row_count": 1, "context_truncated": True,
    }
    entry = {"context": legacy, "metadata": {"sql": metadata, "rag": {"context_status": None, "documents": []}}}
    _, serialized, _ = legacy_evidence(entry)
    assert type(serialized["rows"][0]["duration_seconds"]) is str

    from scripts import evidence_processing_sources as sources

    monkeypatch.setattr(sources, "execute_read_query", lambda engine, query: original)
    restored, audit = replay_sql(None, metadata, legacy, serialized)
    assert audit["verified"]
    assert type(restored.rows[0]["duration_seconds"]) is Decimal
    assert audit["serialized_string_columns_with_non_string_db_types"] == ["duration_seconds"]

    changed = replace(original, rows=[rows[0], {"duration_seconds": Decimal("103.000000")}])
    monkeypatch.setattr(sources, "execute_read_query", lambda engine, query: changed)
    _, audit = replay_sql(None, metadata, legacy, serialized)
    assert not audit["verified"]
    assert audit["legacy_prefix_match"]
    assert audit["mismatching_fields"] == ["result_sha256"]


@pytest.fixture
def archived_entry():
    return benchmark.read_json(benchmark.DATASET)[0]


@pytest.mark.parametrize("finish_reason,success", [("stop", True), ("length", False)])
def test_captured_answer_keeps_raw_text_and_token_usage(archived_entry, finish_reason, success):
    def create(**request):
        assert request["messages"][1]["content"].endswith(archived_entry["context"])
        assert request["temperature"] == 0
        assert request["reasoning_effort"] == "none"
        assert request["max_tokens"] == 2048
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=2136, completion_tokens=42),
            choices=[SimpleNamespace(message=SimpleNamespace(content="  답변\n"), finish_reason=finish_reason)],
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    before = deepcopy(archived_entry)
    result, called, telemetry = benchmark.capture_generation(client, archived_entry, archived_entry["context"])
    assert called and (result["error"] is None) == success
    assert result["generated_answer"] == ("답변" if success else None)
    assert telemetry == {"server_input_tokens": 2136, "output_tokens": 42,
                         "finish_reason": finish_reason, "raw_answer": "  답변\n"}
    assert archived_entry == before


def test_invalid_evidence_is_counted_and_never_sent(archived_entry):
    validation = {"valid": False, "errors": ["Test rejection"]}
    candidate = {"eligible": False, "reason": "evidence_validation_failed", "context": "invalid",
                 "validation": validation, "local_input_tokens": 2000}
    audit = {"original_counts": {"sql_rows": 1, "rag_documents": None}}
    row = benchmark.request_result(
        None, archived_entry, audit, "same_evidence", candidate, SimpleNamespace(model_digest="demo"), 1,
    )
    assert row["evidence_validation"] == validation
    assert row["context"] is None
    assert not row["llm_called"] and not row["generation_success"]
    stats = benchmark.group_stats([row], 1)
    assert stats["generation_success_rate"] == stats["validation_pass_rate"] == 0


def test_plan_reuses_identical_full_context_and_runs_scope_changes_separately():
    baseline = {"eligible": True, "context": "old"}
    paired = {"eligible": True, "context": "new"}
    unavailable = {"eligible": False, "reason": "original_evidence_unverified"}
    items = [
        {"question_id": "A", "candidates": {"legacy_baseline": baseline, "same_evidence": paired,
                                            "full_production": {**paired, "same_legacy_scope": True}}},
        {"question_id": "B", "candidates": {"legacy_baseline": baseline, "same_evidence": paired,
                                            "full_production": {**paired, "same_legacy_scope": False}}},
        {"question_id": "C", "candidates": {"legacy_baseline": baseline, "same_evidence": unavailable,
                                            "full_production": unavailable}},
    ]
    assert [(ident, group) for ident, group, _ in benchmark.plan_jobs(items)] == [
        ("A", "legacy_baseline"), ("A", "same_evidence"),
        ("B", "same_evidence"), ("B", "legacy_baseline"), ("B", "production_changed_scope"),
        ("C", "legacy_baseline"),
    ]
