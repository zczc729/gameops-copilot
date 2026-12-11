from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional


@dataclass
class RAGDocument:
    """출처·제목·본문·작성 시각·메타데이터를 보관하는 공통 문서 모델.

    source_id는 원본 행의 ID이며 source_key는 선택적 출처 키다.
    필드 값의 타입이나 내용은 생성 시 검증하지 않는다.
    """

    source_type: str
    source_id: int
    title: str
    content: str
    created_at: datetime
    metadata: Dict[str, Any]
    source_key: Optional[str] = None
