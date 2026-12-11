"""Agent Graph에 최종 답변을 추가하는 Node."""

from typing import Dict, Optional, Union

import httpx
from openai import OpenAI

from src.agent.state import AgentState
from src.agent.answer import generate_answer, DEFAULT_ANSWER_MODEL
from src.agent.prompts.answer import DEFAULT_PROMPT_VERSION
from src.agent.context_budget import (
    AnswerTokenizer,
    verify_answer_runtime,
    calculate_input_token_budget,
    fit_answer_evidence_budget,
)
from src.agent.evidence_processor import ProcessedAnswerEvidence
from src.agent.answer_provenance import render_answer_with_provenance
from src.agent.evidence_validator import validate_answer_evidence


def answer_node(
    state: AgentState,
    client: OpenAI,
    model: str = DEFAULT_ANSWER_MODEL,
    *,
    answer_tokenizer: AnswerTokenizer,
    runtime_client: httpx.Client,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    expected_context_window: int | None = None,
) -> Dict[str, Optional[Union[str, ProcessedAnswerEvidence]]]:
    """입력 예산에 맞춰 근거를 구성하고 최종 답변을 생성한다."""

    question = state["question"]

    response = runtime_client.post(
        "/api/chat",
        json={
            "model": model,
            "messages": [],
            "stream": False,
            "keep_alive": "5m",
        },
    )

    response.raise_for_status()

    runtime = verify_answer_runtime(
        runtime_client,
        answer_tokenizer,
    )

    if model != runtime.model:
        raise ValueError("Answer model does not match verified runtime.")

    if expected_context_window is not None and runtime.context_window != expected_context_window:
        raise RuntimeError(
            f"Answer context window mismatch: expected {expected_context_window}, got {runtime.context_window}."
        )

    input_budget = calculate_input_token_budget(
        runtime.context_window,
    )

    evidence = fit_answer_evidence_budget(
        state=state,
        tokenizer=answer_tokenizer.tokenizer,
        input_budget=input_budget,
        prompt_version=prompt_version,
        legacy_context=True,
    )

    if evidence is None:
        return {
            "final_answer": (
                "현재 모델의 입력 크기 제한으로 필요한 근거를 "
                "충분히 전달할 수 없어 답변을 생성할 수 없습니다."
            ),
            "answer_evidence": None,
        }

    context = evidence.prepared.context

    validation = validate_answer_evidence(
        state=state,
        evidence=evidence,
        context=context,
        tokenizer=answer_tokenizer.tokenizer,
        input_budget=input_budget,
        prompt_version=prompt_version,
        legacy_context=True,
    )

    if not validation.valid:
        raise ValueError("Evidence validation failed: " + "; ".join(validation.errors))

    current_runtime = verify_answer_runtime(runtime_client, answer_tokenizer)
    if current_runtime != runtime:
        raise RuntimeError(
            f"Answer runtime changed before generation: {runtime!r} -> {current_runtime!r}."
        )

    answer = generate_answer(
        client=client,
        question=question,
        context=context,
        model=model,
        prompt_version=prompt_version,
    )

    final_answer = render_answer_with_provenance(
        answer=answer,
        evidence=evidence,
    )

    return {"final_answer": final_answer, "answer_evidence": evidence}
