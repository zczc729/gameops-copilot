"""Verify the knowledge-document metadata contract against the schema and seed."""

from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

import pytest
import sqlglot
from sqlglot import exp

from src.agent.rag_semantic_metadata import (
    RAG_DOCUMENT_TYPE_GUIDANCE,
    RAG_METADATA_GUIDANCE,
    RAGDocumentMetadata,
    extract_rag_document_metadata,
    extract_rag_semantic_metadata,
    format_rag_semantic_metadata,
)
from src.rag.normalizer import normalize_knowledge_document


DB_DIR = Path(__file__).resolve().parents[1] / "db"
KST = timezone(timedelta(hours=9))
PDT = timezone(timedelta(hours=-7))


@pytest.fixture
def knowledge_row():
    return {
        "document_id": 81,
        "source_key": "운영-공지-81",
        "document_type": "operation_notice",
        "title": "운영 공지",
        "content": "문서 본문",
        "created_at": datetime(2026, 9, 26, 17, tzinfo=KST),
        "effective_at": datetime(2026, 9, 27, 1, tzinfo=PDT),
        "game_version_id": 2,
        "platform": "ios",
        "stage_id": 3,
    }


def test_supported_document_types_and_normalizer_match_the_actual_ddl(knowledge_row):
    schema = (DB_DIR / "schema.sql").read_text(encoding="utf-8")
    table_ddl = re.search(r"CREATE TABLE ops\.knowledge_documents \(.*?\n\);", schema, re.S)
    view_ddl = re.search(r"CREATE VIEW ops\.v_rag_knowledge_documents\b.*?;", schema, re.S)
    assert table_ddl and view_ddl
    table = sqlglot.parse_one(table_ddl[0], read="postgres")
    view = sqlglot.parse_one(view_ddl[0], read="postgres").expression
    columns = {column.name: column for column in table.find_all(exp.ColumnDef)}
    check = next(constraint for constraint in table.find_all(exp.Constraint)
                 if constraint.name == "ck_knowledge_documents_type")
    allowed = check.find(exp.In)
    assert allowed.this.name == "document_type"
    assert {value.to_py() for value in allowed.expressions} == set(RAG_DOCUMENT_TYPE_GUIDANCE) == {
        "patch_note", "incident_notice", "refund_policy", "operation_notice",
    }
    assert view.find(exp.Table).sql() == "ops.knowledge_documents"
    assert all(isinstance(projection, exp.Column) for projection in view.expressions)
    assert [projection.name for projection in view.expressions] == list(knowledge_row)
    assert set(columns) == set(knowledge_row)
    for field in ("created_at", "effective_at"):
        assert columns[field].kind.this == exp.DataType.Type.TIMESTAMPTZ
    primary_key = table.find(exp.PrimaryKey)
    assert [column.name for column in primary_key.expressions] == ["document_id"]
    for field in ("source_key", "document_type", "created_at"):
        assert columns[field].find(exp.NotNullColumnConstraint) is not None
    for field in ("effective_at", "game_version_id", "platform", "stage_id"):
        assert columns[field].find(exp.NotNullColumnConstraint) is None


@pytest.mark.parametrize(
    ("document_type", "interpretation_fragments"),
    [
        ("patch_note", ("변경 사항", "실제 변경 효과를 단정하지")),
        ("incident_notice", ("전체 피해 규모", "장애 발생 건수", "단정하지")),
        ("refund_policy", ("환불 기준", "실제 환불 승인 여부", "구분")),
        ("operation_notice", ("공지된 조치", "실제 조치 결과", "구분")),
    ],
)
def test_extract_rag_document_preserves_fields_and_document_type_limits(
    knowledge_row, document_type, interpretation_fragments,
):
    knowledge_row["document_type"] = document_type
    row_snapshot = deepcopy(knowledge_row)
    document = normalize_knowledge_document(knowledge_row)
    document_snapshot = deepcopy(document)
    metadata = extract_rag_document_metadata(document)

    assert metadata == RAGDocumentMetadata(
        source_id=81, source_key="운영-공지-81", document_type=document_type,
        created_at=knowledge_row["created_at"], effective_at=knowledge_row["effective_at"],
        game_version_id=2, platform="ios", stage_id=3,
        interpretation_guidance=RAG_DOCUMENT_TYPE_GUIDANCE[document_type],
    )
    assert document.source_type == "knowledge_document"
    assert document.title == knowledge_row["title"]
    assert document.content == knowledge_row["content"]
    assert document.created_at is knowledge_row["created_at"]
    assert metadata.created_at.utcoffset() == timedelta(hours=9)
    assert metadata.effective_at.utcoffset() == timedelta(hours=-7)
    for fragment in interpretation_fragments:
        assert fragment in metadata.interpretation_guidance
    assert knowledge_row == row_snapshot
    assert document == document_snapshot


@pytest.mark.parametrize("missing", ["document_type", "effective_at", "game_version_id", "platform", "stage_id"])
def test_extract_skips_documents_with_a_missing_metadata_key(knowledge_row, missing):
    document = normalize_knowledge_document(knowledge_row)
    del document.metadata[missing]
    snapshot = deepcopy(document)
    assert extract_rag_document_metadata(document) is None
    assert document == snapshot


@pytest.mark.parametrize(
    ("source_type", "document_type"), [("cs_ticket", "operation_notice"), ("knowledge_document", "other")],
)
def test_extract_skips_unsupported_source_or_document_type(knowledge_row, source_type, document_type):
    document = replace(normalize_knowledge_document(knowledge_row), source_type=source_type)
    document.metadata["document_type"] = document_type
    snapshot = deepcopy(document)
    assert extract_rag_document_metadata(document) is None
    assert document == snapshot


def test_extract_preserves_null_optional_fields(knowledge_row):
    for field in ("effective_at", "game_version_id", "platform", "stage_id"):
        knowledge_row[field] = None
    # A key is mandatory in the DB view, but RAGDocument itself allows None.
    document = replace(normalize_knowledge_document(knowledge_row), source_key=None)
    metadata = extract_rag_document_metadata(document)

    assert asdict(metadata) == {
        "source_id": 81, "source_key": None, "document_type": "operation_notice",
        "created_at": knowledge_row["created_at"], "effective_at": None,
        "game_version_id": None, "platform": None, "stage_id": None,
        "interpretation_guidance": RAG_DOCUMENT_TYPE_GUIDANCE["operation_notice"],
    }


@pytest.mark.parametrize(
    ("positions", "expected_ids"),
    [([], []), ([0], [81]), ([2, 0], [23, 81]), ([2, 1, 0, 3], [23, 81]), ([1, 3], [])],
    ids=["empty", "single", "multiple", "mixed", "all-skipped"],
)
def test_extract_list_preserves_supported_input_order_and_originals(knowledge_row, positions, expected_ids):
    first = normalize_knowledge_document(knowledge_row)
    other_source = replace(first, source_id=42, source_type="cs_ticket")
    second = replace(first, source_id=23, source_key="두 번째")
    other_type = replace(first, source_id=91, metadata=dict(first.metadata, document_type="unsupported"))
    candidates = [first, other_source, second, other_type]
    documents = [candidates[position] for position in positions]
    snapshot = deepcopy(documents)

    metadata = extract_rag_semantic_metadata(documents)

    assert [item.source_id for item in metadata] == expected_ids
    assert documents == snapshot
    assert all(document is candidates[position] for document, position in zip(documents, positions, strict=True))


def test_formatter_returns_an_empty_string_for_no_metadata():
    result = format_rag_semantic_metadata([])
    assert isinstance(result, str)
    assert result == ""


def test_formatter_emits_one_common_guidance_block_and_preserves_data(knowledge_row):
    first = normalize_knowledge_document(knowledge_row)
    second = normalize_knowledge_document(dict(
        knowledge_row, document_id=82, source_key="환불-정책", document_type="refund_policy",
        effective_at=None, game_version_id=None, platform=None, stage_id=None,
    ))
    metadata = extract_rag_semantic_metadata([first, second])
    snapshot = deepcopy(metadata)
    type_guidance = deepcopy(RAG_DOCUMENT_TYPE_GUIDANCE)
    field_guidance = deepcopy(RAG_METADATA_GUIDANCE)

    result = format_rag_semantic_metadata(metadata)

    assert isinstance(result, str)
    header, body = result.split("\n", 1)
    assert header == "[RAG Semantic Metadata]"
    payload = json.loads(body)
    assert set(payload) == {"metadata_guidance", "documents"}
    assert payload["metadata_guidance"] == field_guidance
    assert [item["source_key"] for item in payload["documents"]] == ["운영-공지-81", "환불-정책"]
    assert "운영-공지-81" in body and "환불 기준" in body
    for guidance in field_guidance.values():
        assert body.count(guidance) == 1
    first_json, second_json = payload["documents"]
    assert first_json == dict(
        asdict(metadata[0]), created_at=str(knowledge_row["created_at"]),
        effective_at=str(knowledge_row["effective_at"]),
    )
    assert first_json["created_at"].endswith("+09:00")
    assert first_json["effective_at"].endswith("-07:00")
    for field in ("effective_at", "game_version_id", "platform", "stage_id"):
        assert second_json[field] is None
    assert metadata == snapshot
    assert RAG_DOCUMENT_TYPE_GUIDANCE == type_guidance
    assert RAG_METADATA_GUIDANCE == field_guidance


@pytest.mark.parametrize(
    ("field", "fragments"),
    [
        ("created_at", ("작성 시각", "실제 공지 게시 시각", "해석하지")),
        ("effective_at", ("기록된 적용 시각", "작성 시각", "실제 게시 시각", "추정하지")),
        ("game_version_id", ("ID", "버전명과 구분", "NULL", "단정하지")),
        ("platform", ("NULL", "모든 플랫폼", "단정하지")),
        ("stage_id", ("ID", "스테이지 코드와 구분", "NULL", "모든 스테이지", "단정하지")),
    ],
)
def test_field_guidance_explains_timestamp_identity_and_null_limits(field, fragments):
    for fragment in fragments:
        assert fragment in RAG_METADATA_GUIDANCE[field]


def test_effective_time_guidance_prevents_claiming_deployment_completed():
    guidance = RAG_METADATA_GUIDANCE["effective_at"]
    assert re.search(
        r"기록된\s+적용 시각(?:만으로|만을 근거로)\s+실제\s+배포(?:\s+완료)?"
        r"\s*(?:또는|나|및)\s*조치\s+완료(?:를|는)?\s+"
        r"(?:입증|증명|확인)할\s+수\s+없",
        guidance,
    )


@pytest.fixture(scope="module")
def seed_knowledge_rows():
    seed = (DB_DIR / "seed_scenarios.sql").read_text(encoding="utf-8")
    inserts = re.finditer(
        r"INSERT INTO ops\.knowledge_documents \(.*?(?=\nON CONFLICT \(source_key\))", seed, re.S,
    )
    rows = {}
    for statement in inserts:
        insert = sqlglot.parse_one(statement[0], read="postgres")
        columns = [column.name for column in insert.this.expressions]
        for values in insert.expression.expressions:
            row = dict(zip(columns, (value.to_py() for value in values.expressions), strict=True))
            row["created_at"] = datetime.fromisoformat(row["created_at"])
            if row["effective_at"] is not None:
                row["effective_at"] = datetime.fromisoformat(row["effective_at"])
            rows[row["source_key"]] = row
    assert len(rows) == 6
    return rows


@pytest.mark.parametrize(
    ("source_key", "doc_type", "created", "effective", "version", "platform", "stage"),
    [
        ("patch-note-2026-09-26-adena-release", "patch_note", "09-26 09:00", "09-26 10:00", None, None, None),
        ("patch-note-2026-09-27-early-stage-tuning", "patch_note", "09-26 23:00", "09-27 00:00", None, None, 4),
        ("incident-2026-09-26-ios-stage-1-3-crash", "incident_notice", "09-26 12:30", "09-26 10:00", 2, "ios", 3),
        ("incident-2026-09-28-ios-crash-fixed", "incident_notice", "09-28 18:10", "09-28 18:00", 3, "ios", 3),
        ("operation-2026-09-30-balance-monitoring", "operation_notice", "09-30 17:00", "09-30 17:00", None, None, 4),
        ("policy-payment-refund-v1", "refund_policy", "09-01 10:00", "09-01 10:00", None, None, None),
    ],
)
def test_seed_documents_preserve_timestamps_and_targets(
    seed_knowledge_rows, source_key, doc_type, created, effective, version, platform, stage,
):
    # The database supplies the identity. Keep a distinct sentinel in this SQL-source test.
    row = dict(seed_knowledge_rows[source_key], document_id=901)
    document = normalize_knowledge_document(row)
    metadata = extract_rag_document_metadata(document)
    assert metadata == RAGDocumentMetadata(
        source_id=901, source_key=source_key, document_type=doc_type,
        created_at=datetime.fromisoformat(f"2026-{created}+09:00"),
        effective_at=datetime.fromisoformat(f"2026-{effective}+09:00"),
        game_version_id=version, platform=platform, stage_id=stage,
        interpretation_guidance=RAG_DOCUMENT_TYPE_GUIDANCE[doc_type],
    )
    assert metadata.created_at.utcoffset() == timedelta(hours=9)
    assert metadata.effective_at.utcoffset() == timedelta(hours=9)


@pytest.mark.parametrize("bad_metadata", [None, [], "document_type"], ids=["none", "list", "string"])
def test_out_of_contract_non_mapping_metadata_raises_or_is_skipped(knowledge_row, bad_metadata):
    document = replace(normalize_knowledge_document(knowledge_row), metadata=bad_metadata)
    if bad_metadata is None:
        with pytest.raises(TypeError):
            extract_rag_document_metadata(document)
    else:
        assert extract_rag_document_metadata(document) is None


@pytest.mark.parametrize("document_type", [None, 3, []], ids=["none", "integer", "unhashable"])
def test_out_of_contract_document_type_is_skipped_or_raises(knowledge_row, document_type):
    document = normalize_knowledge_document(dict(knowledge_row, document_type=document_type))
    if isinstance(document_type, list):
        with pytest.raises(TypeError):
            extract_rag_document_metadata(document)
    else:
        assert extract_rag_document_metadata(document) is None


@pytest.mark.parametrize(
    ("field", "value", "serialized"),
    [
        ("created_at", datetime(2026, 9, 26), "2026-09-26 00:00:00"),
        ("effective_at", datetime(2026, 9, 27), "2026-09-27 00:00:00"),
        ("effective_at", "다음 주", "다음 주"),
        ("game_version_id", "1.1.0", "1.1.0"),
        ("platform", 7, 7),
        ("stage_id", ["1-3"], ["1-3"]),
    ],
    ids=["naive-created", "naive-effective", "effective-string", "version-name", "platform-int", "stage-list"],
)
def test_out_of_contract_field_values_can_reach_serialized_metadata(knowledge_row, field, value, serialized):
    document = normalize_knowledge_document(dict(knowledge_row, **{field: value}))
    metadata = extract_rag_document_metadata(document)
    assert getattr(metadata, field) == value
    payload = json.loads(format_rag_semantic_metadata([metadata]).split("\n", 1)[1])
    assert payload["documents"][0][field] == serialized
