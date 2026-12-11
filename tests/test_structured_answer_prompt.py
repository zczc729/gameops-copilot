"""Structured Answer 시스템 프롬프트의 버전 조회 계약을 검증한다."""

from hashlib import sha256

import pytest

from src.agent.prompts.structured_answer import (
    DEFAULT_PROMPT_VERSION,
    STRUCTURED_ANSWER_PROMPT_V1,
    STRUCTURED_ANSWER_PROMPTS,
    STRUCTURED_ANSWER_SYSTEM_PROMPT,
    get_structured_answer_prompt,
)


def test_default_structured_answer_prompt_is_v1():
    assert DEFAULT_PROMPT_VERSION == "v1"
    assert get_structured_answer_prompt() == STRUCTURED_ANSWER_PROMPT_V1


def test_explicit_structured_answer_v1_preserves_original_prompt():
    prompt = get_structured_answer_prompt(prompt_version="v1")
    assert prompt == STRUCTURED_ANSWER_PROMPT_V1 == STRUCTURED_ANSWER_SYSTEM_PROMPT
    assert sha256(prompt.encode("utf-8")).hexdigest() == (
        "e505d6eadd9ce51441f869d69c99fcaa3f4df2e8dfcc0f82e192b9146ba1939c"
    )


def test_get_structured_answer_prompt_returns_registered_version(monkeypatch):
    prompt = "Test Structured Answer system prompt"
    monkeypatch.setitem(STRUCTURED_ANSWER_PROMPTS, "test-version", prompt)

    assert get_structured_answer_prompt("test-version") == prompt


def test_get_structured_answer_prompt_rejects_unknown_version():
    with pytest.raises(ValueError) as error:
        get_structured_answer_prompt("unregistered")

    assert str(error.value) == (
        "Unknown Structured Answer prompt version 'unregistered'. Available versions: v1."
    )
