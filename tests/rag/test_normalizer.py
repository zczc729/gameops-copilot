from datetime import datetime, timezone

from src.rag.document import RAGDocument
from src.rag.normalizer import normalize_knowledge_document

import pytest


def test_normalize_knowledge_document():
    row = {
        "document_id": 1,
        "source_key": "incident-ios-001",
        "document_type": "incident_notice",
        "title": "iOS 앱 종료 현상 안내",
        "content": "iOS 1.1.0에서 스테이지 1-3 진행 중 앱 종료 현상이 확인되었습니다.",
        "created_at": datetime(2026, 9, 26, 10, 0, tzinfo=timezone.utc),
        "effective_at": None,
        "game_version_id": 2,
        "platform": "ios",
        "stage_id": 3,
    }

    expected_metadata = {
        "document_type": "incident_notice",
        "effective_at": None,
        "game_version_id": 2,
        "platform": "ios",
        "stage_id": 3,
    }

    result = normalize_knowledge_document(row)

    assert isinstance(result, RAGDocument)
    assert result.source_type == "knowledge_document"
    assert result.source_id == row["document_id"]
    assert result.source_key == row["source_key"]
    assert result.title == row["title"]
    assert result.content == row["content"]
    assert result.created_at == row["created_at"]
    assert result.metadata == expected_metadata


@pytest.mark.parametrize(
    "content",
    ["", "   ", "\n\t"],
)
def test_normalize_knowledge_document_rejects_empty_content(content):
    row = {
            "document_id": 1,
            "source_key": "incident-ios-001",
            "document_type": "incident_notice",
            "title": "iOS 앱 종료 현상 안내",
            "content": content,
            "created_at": datetime(2026, 9, 26, 10, 0, tzinfo=timezone.utc),
            "effective_at": None,
            "game_version_id": 2,
            "platform": "ios",
            "stage_id": 3,
        }


    with pytest.raises(ValueError):
        normalize_knowledge_document(row)


@pytest.mark.parametrize(
    "missing_field",
    [
        "document_id",
        "source_key",
        "title",
        "content",
        "created_at",
        "document_type",
        "effective_at",
        "game_version_id",
        "platform",
        "stage_id",
    ],
)
def test_normalize_knowledge_document_rejects_missing_field(missing_field):
    row = {
        "document_id": 1,
        "source_key": "incident-ios-001",
        "document_type": "incident_notice",
        "title": "iOS 앱 종료 현상 안내",
        "content": "iOS 1.1.0에서 스테이지 1-3 진행 중 앱 종료 현상이 확인되었습니다.",
        "created_at": datetime(2026, 9, 26, 10, 0, tzinfo=timezone.utc),
        "effective_at": None,
        "game_version_id": 2,
        "platform": "ios",
        "stage_id": 3,
    }

    row.pop(missing_field)

    with pytest.raises(KeyError):
        normalize_knowledge_document(row)