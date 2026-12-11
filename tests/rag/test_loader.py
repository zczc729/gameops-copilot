from datetime import datetime, timezone
from unittest.mock import MagicMock

from src.rag.document import RAGDocument
from src.rag.loader import load_knowledge_documents


def test_load_knowledge_documents():
    created_at = datetime(2026, 9, 26, 10, 0, tzinfo=timezone.utc)

    rows = [
        {
            "document_id": 1,
            "source_key": "patch-001",
            "document_type": "patch_note",
            "title": "신규 캐릭터 업데이트",
            "content": "신규 캐릭터 아데나가 추가되었습니다.",
            "created_at": created_at,
            "effective_at": created_at,
            "game_version_id": 2,
            "platform": "ios",
            "stage_id": None,
        },
        {
            "document_id": 2,
            "source_key": "incident-001",
            "document_type": "incident_notice",
            "title": "iOS 강제 종료 안내",
            "content": "일부 스테이지에서 강제 종료 현상이 확인되었습니다.",
            "created_at": created_at,
            "effective_at": None,
            "game_version_id": 2,
            "platform": "ios",
            "stage_id": 3,
        },
    ]

    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.all.return_value = rows

    result = load_knowledge_documents(engine)

    assert len(result) == 2
    assert all(isinstance(doc, RAGDocument) for doc in result)
    assert result[0].source_id == 1
    assert result[1].source_id == 2
    assert result[0].title == rows[0]["title"]
    assert result[0].content == rows[0]["content"]
    assert result[0].metadata["document_type"] == "patch_note"
    assert result[1].metadata["effective_at"] is None

    engine.connect.assert_called_once()
    connection.execute.assert_called_once()


def test_load_knowledge_documents_empty():
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.mappings.return_value.all.return_value = []

    result = load_knowledge_documents(engine)

    assert result == []
    
    engine.connect.assert_called_once()
    connection.execute.assert_called_once()
