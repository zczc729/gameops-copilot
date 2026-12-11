from datetime import datetime, timezone

from src.rag.document import RAGDocument
from src.rag.evidence_formatter import format_rag_evidence

documents = [
    RAGDocument(
        source_type="knowledge_document",
        source_id=1,
        source_key="A",
        title="문서 A",
        content="문서 A의 내용입니다.",
        created_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=2,
        source_key="B",
        title="문서 B",
        content="문서 B의 내용입니다.",
        created_at=datetime(2026, 9, 27, tzinfo=timezone.utc),
        metadata={},
    ),
]


def test_format_rag_evidence():
    expected = (
        "[근거 1]\n"
        "제목 : 문서 A\n"
        "출처 : A\n"
        "내용 : 문서 A의 내용입니다.\n\n"
        "[근거 2]\n"
        "제목 : 문서 B\n"
        "출처 : B\n"
        "내용 : 문서 B의 내용입니다."
    )

    result = format_rag_evidence(documents)

    assert result == expected


def test_format_rag_evidence_empty_documents():
    test_documents = []

    result = format_rag_evidence(test_documents)

    assert result == ""
