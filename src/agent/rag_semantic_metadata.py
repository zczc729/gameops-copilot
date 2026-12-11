import json

from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Dict, List, Optional

from src.rag.document import RAGDocument


@dataclass
class RAGDocumentMetadata:
    """RAG 문서의 의미와 해석에 필요한 메타데이터를 보존한다."""

    source_id: int
    source_key: Optional[str]
    document_type: str
    created_at: datetime
    effective_at: Optional[datetime]
    game_version_id: Optional[int]
    platform: Optional[str]
    stage_id: Optional[int]
    interpretation_guidance: str


RAG_DOCUMENT_TYPE_GUIDANCE: Dict[str, str] = {
    "patch_note": (
        "게임 변경 사항과 적용 범위를 설명하는 문서입니다. "
        "패치 내용만으로 실제 변경 효과를 단정하지 마십시오."
    ),
    "incident_notice": (
        "운영팀이 안내한 장애 및 대응 관련 문서입니다. "
        "공지 내용만으로 전체 피해 규모나 장애 발생 건수를 "
        "단정하지 마십시오."
    ),
    "refund_policy": (
        "환불 기준과 처리 절차를 설명하는 문서입니다. "
        "정책상 조건 충족 여부와 실제 환불 승인 여부를 "
        "구분하십시오."
    ),
    "operation_notice": (
        "게임 운영 관련 안내 및 조치 내용을 설명하는 문서입니다. "
        "공지된 조치와 실제 조치 결과를 구분하십시오."
    ),
}

RAG_METADATA_GUIDANCE: Dict[str, str] = {
    "created_at": (
        "문서의 작성 시각입니다. "
        "실제 공지 게시 시각이나 적용 시각으로 해석하지 마십시오."
    ),
    "effective_at": (
        "문서에 기록된 적용 시각입니다. "
        "문서 작성 시각이나 실제 게시 시각과 구분하십시오. "
        "기록된 적용 시각만으로 실제 배포 또는 조치 완료를 "
        "입증할 수 없습니다. "
        "NULL이면 적용 시각을 추정하지 마십시오."
    ),
    "game_version_id": (
        "문서와 관련된 게임 버전의 ID입니다. "
        "버전명과 구분하며 NULL이면 관련 버전을 단정하지 마십시오."
    ),
    "platform": (
        "문서와 관련된 플랫폼입니다. "
        "NULL이라고 해서 모든 플랫폼에 적용된다고 "
        "단정하지 마십시오."
    ),
    "stage_id": (
        "문서와 관련된 스테이지의 ID입니다. "
        "스테이지 코드와 구분하며 NULL이면 모든 스테이지에 "
        "적용된다고 단정하지 마십시오."
    ),
}


def extract_rag_document_metadata(
    document: RAGDocument,
) -> Optional[RAGDocumentMetadata]:
    """운영 문서의 의미 메타데이터를 추출한다."""

    required_keys = (
        "document_type",
        "effective_at",
        "game_version_id",
        "platform",
        "stage_id",
    )

    if document.source_type != "knowledge_document":
        return None

    if not all(key in document.metadata for key in required_keys):
        return None

    document_type = document.metadata["document_type"]
    guidance = RAG_DOCUMENT_TYPE_GUIDANCE.get(document_type)

    if guidance is None:
        return None

    return RAGDocumentMetadata(
        source_id=document.source_id,
        source_key=document.source_key,
        document_type=document_type,
        created_at=document.created_at,
        effective_at=document.metadata["effective_at"],
        game_version_id=document.metadata["game_version_id"],
        platform=document.metadata["platform"],
        stage_id=document.metadata["stage_id"],
        interpretation_guidance=guidance,
    )



def extract_rag_semantic_metadata(
    documents: List[RAGDocument],
) -> List[RAGDocumentMetadata]:
    """문서 목록에서 의미 메타데이터를 추출한다."""

    result = []

    for document in documents:
        metadata = extract_rag_document_metadata(document)

        if metadata is not None:
            result.append(metadata)

    return result


def format_rag_semantic_metadata(
    metadata_list: List[RAGDocumentMetadata],
    compact: bool = False,
) -> str:
    """RAG 의미 메타데이터를 문자열로 변환한다."""

    if not metadata_list:
        return ""

    payload = {
        "metadata_guidance": RAG_METADATA_GUIDANCE,
        "documents": [asdict(metadata) for metadata in metadata_list],
    }

    if compact:
        return "[RAG Semantic Metadata]\n" + json.dumps(
            payload,
            ensure_ascii=False,
            default=str,
            separators=(",", ":"), 
            allow_nan=False,
        )


    return "[RAG Semantic Metadata]\n" + json.dumps(
        payload,
        ensure_ascii=False,
        default=str,
        indent=2,
    )