from kiwipiepy import Kiwi
from src.rag.bm25_retriever import tokenize_korean
from datetime import datetime, timezone

from src.rag.document import RAGDocument
from src.rag.bm25_retriever import BM25SearchService

def test_tokenize_korean():
    kiwi = Kiwi()

    text = "IOS 앱이 종료됐어"

    results = tokenize_korean(text, kiwi)

    assert isinstance(results, list)
    assert all(isinstance(result, str) for result in results)
    assert all(result == result.lower() for result in results)


documents = [
    RAGDocument(
        source_type="knowledge_document",
        source_id=1,
        source_key="A",
        title="iOS 앱 강제 종료",
        content="iOS 앱에서 강제 종료 현상이 발생했습니다.",
        created_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=2,
        source_key="B",
        title="게임 캐릭터 밸런스 조정",
        content="신규 캐릭터의 공격력과 방어력을 조정했습니다.",
        created_at=datetime(2026, 9, 27, tzinfo=timezone.utc),
        metadata={},
    ),
    RAGDocument(
        source_type="knowledge_document",
        source_id=3,
        source_key="C",
        title="결제 및 환불 운영 정책",
        content="유료 상품의 결제 및 환불 기준을 안내합니다.",
        created_at=datetime(2026, 9, 28, tzinfo=timezone.utc),
        metadata={},
    ),
]



def test_bm25_search_returns_ranked_documents():
    query = "iOS 앱 강제 종료"
    top_k = 2

    expected_top_source_key = "A"
    expected_result_count = 2

    service = BM25SearchService(documents)

    result = service.search(query, top_k)

    assert len(result) == expected_result_count
    assert result[0].source_key == expected_top_source_key
    assert all(isinstance(document, RAGDocument) for document in result)
