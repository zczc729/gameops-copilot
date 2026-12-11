from datetime import datetime, timezone

import pytest

from src.rag.document import RAGDocument


@pytest.mark.parametrize(
    "source_type, source_id, title, content, source_key, metadata",
    [
        (
            "knowledge_document",
            1,
            "iOS 앱 종료 현상 안내",
            "iOS 1.1.0에서 앱 종료 현상이 확인되었습니다.",
            "incident-ios-001",
            {"platform": "ios", "stage_id": 3},
        ),
        (
            "cs_ticket",
            14,
            "전투 중 게임이 종료됩니다",
            "스테이지 1-3 진행 중 앱이 종료됐습니다.",
            None,
            {"category": "crash", "status": "open"},
        ),
    ],
)
def test_rag_document_creation(
    source_type, source_id, title, content, source_key, metadata
):
    created_at = datetime(2026, 9, 27, 12, 0, 0, tzinfo=timezone.utc)

    test_document = RAGDocument(
        source_type=source_type,
        source_id=source_id,
        title=title,
        content=content,
        created_at=created_at,
        metadata=metadata,
        source_key=source_key,
    )

    assert test_document.source_type == source_type
    assert test_document.source_id == source_id
    assert test_document.title == title
    assert test_document.content == content
    assert test_document.created_at == created_at
    assert test_document.metadata == metadata
    assert test_document.source_key == source_key