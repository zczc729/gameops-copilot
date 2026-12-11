"""Response validation against the OpenAI SDK completion type."""

from hashlib import sha256

from openai.types.chat import ChatCompletion
import pytest

from src.agent.answer import AnswerResponseError, extract_answer_response_content
from src.agent.prompts.answer import get_answer_prompt


def completion(*choices):
    return ChatCompletion(
        id="answer-test", object="chat.completion", created=0, model="gemma4:e4b",
        choices=list(choices),
    )


def choice(content, finish_reason="stop"):
    return {
        "index": 0, "finish_reason": finish_reason,
        "message": {"role": "assistant", "content": content},
    }


def test_extracts_trimmed_content_from_sdk_completion():
    assert extract_answer_response_content(completion(choice(" \n답변입니다.\t "))) == "답변입니다."


@pytest.mark.parametrize(
    ("choices", "message"),
    [
        pytest.param([], "LLM returned no choices.", id="no-choices"),
        pytest.param([choice("일부", "length")], "LLM answer exceeded the output token limit.", id="length"),
        pytest.param([choice(None, "tool_calls")], "Unexpected finish reason: 'tool_calls'.", id="tool-calls"),
        pytest.param([choice("내용", "content_filter")], "Unexpected finish reason: 'content_filter'.", id="content-filter"),
        pytest.param([choice(None)], "LLM returned no content.", id="missing-content"),
        pytest.param([choice("")], "LLM returned an empty answer.", id="empty-content"),
        pytest.param([choice(" \t\n")], "LLM returned an empty answer.", id="whitespace-content"),
    ],
)
def test_extract_rejects_invalid_sdk_completion(choices, message):
    with pytest.raises(AnswerResponseError) as raised:
        extract_answer_response_content(completion(*choices))
    assert str(raised.value) == message


@pytest.mark.parametrize(
    ("version", "historical_sha256"),
    [
        ("v2", "149aa0fbdd586e03de7f001882411921d3ab9e2f3c9d1e5f29f512fc57c57563"),
        ("v3", "d2a9a12b8f20edae53be38d8ee78b8df36a2e0c22c91e22fb2b71f7fadfe2154"),
        ("v4", "0da15fe1090259c0f43d807105dd0ee3f79a4ab9e732961b102bd62690123499"),
    ],
)
def test_existing_prompt_matches_historical_run(version, historical_sha256):
    assert sha256(get_answer_prompt(version).encode("utf-8")).hexdigest() == historical_sha256
