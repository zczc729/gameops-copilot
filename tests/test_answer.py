"""외부 모델 호출 없이 최종 답변 생성기의 입력과 응답 계약을 검증한다."""

from hashlib import sha256
from unittest.mock import Mock

import pytest
from openai import OpenAIError

from src.agent.answer import ANSWER_SYSTEM_PROMPT as LEGACY_ANSWER_SYSTEM_PROMPT
from src.agent.answer import generate_answer
from src.agent.prompts.answer import (
    ANSWER_PROMPT_V1,
    ANSWER_PROMPT_V2,
    ANSWER_PROMPT_V3,
    ANSWER_PROMPT_V4,
    ANSWER_PROMPT_V5,
    ANSWER_PROMPTS,
    ANSWER_SYSTEM_PROMPT,
    DEFAULT_PROMPT_VERSION,
    get_answer_prompt,
)


QUESTION = "  누적 결제 금액을 알려줘.  "
CONTEXT = "[SQL Evidence]\nStatus: success\n누적 결제 금액 213,400원"
ANSWER = "누적 결제 금액은 213,400원입니다."


@pytest.fixture
def client():
    return Mock()


def test_default_answer_prompt_is_v2():
    assert DEFAULT_PROMPT_VERSION == "v2"
    assert get_answer_prompt() == ANSWER_PROMPT_V2


def test_legacy_answer_system_prompt_preserves_original_v1():
    prompt = get_answer_prompt("v1")
    assert ANSWER_SYSTEM_PROMPT == LEGACY_ANSWER_SYSTEM_PROMPT == prompt
    # SHA-256 of the original system message, including whitespace.
    assert sha256(prompt.encode("utf-8")).hexdigest() == (
        "c8833efe2f91650e0a0ed76955d96b989ac7830ea263e08f1a03707cc04731fa"
    )


@pytest.mark.parametrize(
    ("model_args", "model_kwargs", "expected_model"),
    [
        pytest.param((), {}, "gemma4:e4b", id="default-model"),
        pytest.param(
            (), {"model": "custom-answer-model"}, "custom-answer-model", id="keyword-model"
        ),
        pytest.param(("custom-answer-model",), {}, "custom-answer-model", id="positional-model"),
    ],
)
def test_generate_answer_sends_prompts_and_settings(
    client, model_args, model_kwargs, expected_model
):
    create = client.chat.completions.create
    create.return_value = Mock(
        choices=[Mock(finish_reason="stop", message=Mock(content=f" \n{ANSWER}\t "))]
    )

    assert generate_answer(client, QUESTION, CONTEXT, *model_args, **model_kwargs) == ANSWER
    create.assert_called_once_with(
        model=expected_model,
        messages=[
            {"role": "system", "content": ANSWER_PROMPT_V2},
            {"role": "user", "content": f"[User Question]\n{QUESTION}\n\n[Evidence Context]\n{CONTEXT}"},
        ],
        temperature=0.0,
        max_tokens=2048,
        reasoning_effort="none",
    )


def test_generate_answer_sends_selected_prompt(client, monkeypatch):
    prompt_version = "test-version"
    prompt = "Test Answer system prompt"
    monkeypatch.setitem(ANSWER_PROMPTS, prompt_version, prompt)
    create = client.chat.completions.create
    create.return_value = Mock(
        choices=[Mock(finish_reason="stop", message=Mock(content=ANSWER))]
    )

    assert get_answer_prompt(prompt_version) == prompt
    assert generate_answer(client, QUESTION, CONTEXT, prompt_version=prompt_version) == ANSWER
    create.assert_called_once()
    assert create.call_args.kwargs["messages"][0] == {"role": "system", "content": prompt}


@pytest.mark.parametrize(
    ("prompt_version", "prompt"),
    [
        pytest.param("v1", ANSWER_PROMPT_V1, id="v1"),
        pytest.param("v2", ANSWER_PROMPT_V2, id="v2"),
        pytest.param("v3", ANSWER_PROMPT_V3, id="v3"),
        pytest.param("v4", ANSWER_PROMPT_V4, id="v4"),
        pytest.param("v5", ANSWER_PROMPT_V5, id="v5"),
    ],
)
def test_generate_answer_sends_registered_prompt(client, prompt_version, prompt):
    create = client.chat.completions.create
    create.return_value = Mock(
        choices=[Mock(finish_reason="stop", message=Mock(content=ANSWER))]
    )

    assert generate_answer(client, QUESTION, CONTEXT, prompt_version=prompt_version) == ANSWER
    create.assert_called_once()
    assert create.call_args.kwargs["messages"][0] == {"role": "system", "content": prompt}


def test_generate_answer_rejects_unknown_prompt_version_before_llm_call(client):
    error = "Unknown Answer prompt version 'unregistered'"

    with pytest.raises(ValueError, match=error):
        get_answer_prompt("unregistered")
    with pytest.raises(ValueError, match=error) as raised:
        generate_answer(client, QUESTION, CONTEXT, prompt_version="unregistered")
    assert type(raised.value) is ValueError

    client.chat.completions.create.assert_not_called()


@pytest.mark.parametrize(
    ("field", "label"), [("question", "Question"), ("context", "Answer context")]
)
@pytest.mark.parametrize(
    ("value", "message"),
    [
        pytest.param(None, "must be a string", id="wrong-type"),
        pytest.param("", "must not be empty", id="empty"),
        pytest.param(" \t\n", "must not be empty", id="whitespace"),
    ],
)
def test_generate_answer_rejects_invalid_input(client, field, label, value, message):
    inputs = {"question": QUESTION, "context": CONTEXT}
    inputs[field] = value

    with pytest.raises(ValueError, match=f"{label} {message}") as raised:
        generate_answer(client, **inputs)
    assert type(raised.value) is ValueError

    client.chat.completions.create.assert_not_called()


def test_generate_answer_propagates_llm_error(client):
    error = OpenAIError("answer call failed")
    client.chat.completions.create.side_effect = error

    with pytest.raises(OpenAIError) as raised:
        generate_answer(client, QUESTION, CONTEXT)

    assert raised.value is error
