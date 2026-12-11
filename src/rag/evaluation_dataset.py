from pathlib import Path
from typing import Any, Dict, List
import json


def load_retrieval_questions(path: Path) -> List[Dict[str, Any]]:
    """UTF-8 JSON 파일을 읽고 최상위 값이 리스트인지 검사한다.

    Args:
        path: 평가 질문 JSON 파일 경로.

    Returns:
        읽은 리스트를 그대로 반환한다. 빈 리스트도 허용하며 항목은 검사하지 않는다.
        항목 검증은 validate_retrieval_questions를 별도로 호출해야 한다.

    Raises:
        OSError: 파일을 읽을 수 없는 경우.
        UnicodeDecodeError: UTF-8로 해석할 수 없는 경우.
        json.JSONDecodeError: 유효한 JSON이 아닌 경우.
        ValueError: 최상위 JSON 값이 리스트가 아닌 경우.
    """
    data = path.read_text(encoding="utf-8")

    data = json.loads(data)

    if not isinstance(data, list):
        raise ValueError("평가 질문 데이터는 JSON 배열(list)이어야 합니다.")

    return data


def validate_retrieval_questions(
    questions: List[Dict[str, Any]]
) -> None:
    """평가 질문의 필수 필드·타입·허용 값과 query_id 중복을 검사한다.

    Args:
        questions: 비어 있지 않은 dict 리스트. 각 항목에 query_id, query,
            relevant_source_keys, query_type, difficulty가 필요하다.
            ID·질문·출처 키는 공백만으로 구성되지 않은 문자열이어야 한다.
            query_type은 fact_lookup/semantic_search/disambiguation,
            difficulty는 easy/medium/hard 중 하나여야 한다.

    Returns:
        검증을 통과하면 None. 입력을 변경하지 않으며 추가 필드는 허용한다.

    Raises:
        ValueError: 리스트·항목·필드 조건을 어기거나 query_id가 중복된 경우.

    source_key의 실제 DB 존재 여부와 질문·정답의 의미적 정확성은 검사하지 않는다.
    """
    if not isinstance(questions, list) or not questions:
        raise ValueError("평가 질문 데이터는 비어 있지 않은 리스트여야 합니다.")

    if not all(isinstance(question, dict) for question in questions):
        raise ValueError("모든 평가 질문은 JSON 객체(dict)여야 합니다.")

    required_fields = {
        "query_id",
        "query",
        "relevant_source_keys",
        "query_type",
        "difficulty",
    }

    allowed_query_types = {
        "fact_lookup",
        "semantic_search",
        "disambiguation",
    }

    allowed_difficulties = {
        "easy",
        "medium",
        "hard",
    }

    seen_ids = set()

    for question in questions:
        if not required_fields.issubset(question.keys()):
            raise ValueError("평가 질문에 필수 필드가 누락되었습니다.")

        query_id = question["query_id"]
        query = question["query"]
        relevant_source_keys = question["relevant_source_keys"]
        query_type = question["query_type"]
        difficulty = question["difficulty"]

        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError("query_id는 비어 있지 않은 문자열이어야 합니다.")

        if not isinstance(query, str) or not query.strip():
            raise ValueError("query는 비어 있지 않은 문자열이어야 합니다.")

        if (
            not isinstance(relevant_source_keys, list)
            or not relevant_source_keys
            or not all(
                isinstance(key, str) and key.strip()
                for key in relevant_source_keys
            )
        ):
            raise ValueError(
                "relevant_source_keys는 비어 있지 않은 문자열 리스트여야 합니다."
            )

        if (
            not isinstance(query_type, str)
            or query_type not in allowed_query_types
        ):
            raise ValueError(f"허용되지 않은 query_type: {query_type}")

        if (
            not isinstance(difficulty, str)
            or difficulty not in allowed_difficulties
        ):
            raise ValueError(f"허용되지 않은 difficulty: {difficulty}")

        if query_id in seen_ids:
            raise ValueError(f"중복된 query_id: {query_id}")

        seen_ids.add(query_id)