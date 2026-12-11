import json

import pytest

from src.rag.evaluation_dataset import (
    load_retrieval_questions,
    validate_retrieval_questions,
)


def test_load_retrieval_questions_valid_json(tmp_path):
    expected_data = [
        {
            "query_id": "Q01",
            "query": "신규 캐릭터 아데나는 언제 추가됐어?",
            "relevant_source_keys": [
                "patch-note-2026-09-26-adena-release"
            ],
            "query_type": "fact_lookup",
            "difficulty": "easy",
        },
        {
            "query_id": "Q05",
            "query": "iOS 1.1.0에서 앱이 종료되는 구간은 어디야?",
            "relevant_source_keys": [
                "incident-2026-09-26-ios-stage-1-3-crash"
            ],
            "query_type": "fact_lookup",
            "difficulty": "easy",
        },
    ]

    file_path = tmp_path / "test_questions.json"

    json_text = json.dumps(expected_data, ensure_ascii=False)

    file_path.write_text(json_text, encoding="utf-8")

    result = load_retrieval_questions(file_path)

    assert result == expected_data




@pytest.mark.parametrize(
    "value",
    [
        {},
        "hello",
        123,
        None,
    ],
)
def test_load_retrieval_questions_invalid_root(tmp_path, value):
    file_path = tmp_path / "test_questions.json"

    json_text = json.dumps(value, ensure_ascii=False)

    file_path.write_text(json_text, encoding="utf-8")

    with pytest.raises(ValueError):
        load_retrieval_questions(file_path)



def test_validate_retrieval_questions_valid():
    questions = [
        {
            "query_id": "Q01",
            "query": "아데나는 언제 추가됐어?",
            "relevant_source_keys": [
                "patch-note-2026-09-26-adena-release"
            ],
            "query_type": "fact_lookup",
            "difficulty": "easy",
        }
    ]
    
    result = validate_retrieval_questions(questions)

    assert result is None

VALID_QUESTION = {
    "query_id": "Q01",
    "query": "아데나는 언제 추가됐어?",
    "relevant_source_keys": [
        "patch-note-2026-09-26-adena-release"
    ],
    "query_type": "fact_lookup",
    "difficulty": "easy",
}

@pytest.mark.parametrize(
    "questions",
    [
        [],          # 빈 평가셋
        [123],       # dict가 아닌 항목
        [{}],  
                    # 필수 필드 누락
        [{**VALID_QUESTION, "query_id" : ""}],
        [{**VALID_QUESTION, "query" : " "*10}],
        [{**VALID_QUESTION, "relevant_source_keys" : []}],
        [{**VALID_QUESTION, "query_type" : "unknown"}],
        [{**VALID_QUESTION, "difficulty" : "normal"}],
        [VALID_QUESTION, VALID_QUESTION],
    ],
)
def test_validate_retrieval_questions_invalid(questions):
    with pytest.raises(ValueError):
        validate_retrieval_questions(questions)