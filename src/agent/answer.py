"""원본 질문과 정리된 근거를 모델에 전달해 최종 답변을 생성한다."""

from openai import OpenAI
from openai.types.chat import ChatCompletion
from typing import List, Dict

from src.agent.prompts.answer import ANSWER_SYSTEM_PROMPT as ANSWER_SYSTEM_PROMPT
from src.agent.prompts.answer import DEFAULT_PROMPT_VERSION, get_answer_prompt

class AnswerResponseError(ValueError):
    """답변 생성 모델의 응답이 유효하지 않은 경우 발생한다."""

DEFAULT_ANSWER_MODEL = "gemma4:e4b"
MAX_ANSWER_OUTPUT_TOKENS = 2048


def generate_answer(
    client: OpenAI,
    question: str,
    context: str,
    model: str = DEFAULT_ANSWER_MODEL,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> str:
    """질문과 근거를 모델에 전달하고 검증된 답변 문자열을 반환한다.

    question과 context는 공백을 제외하고 내용이 있는 문자열이어야 한다.
    잘못된 입력과 등록되지 않은 프롬프트 버전은 ValueError로 처리한다.
    비정상 모델 응답은 AnswerResponseError로 처리한다.
    LLM 호출 중 발생한 예외는 호출자에게 전파한다.
    """

    messages = build_answer_messages(question, context, prompt_version)

    response = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=0,
        max_tokens=MAX_ANSWER_OUTPUT_TOKENS,
        reasoning_effort="none",
    )

    return extract_answer_response_content(response)


def build_answer_messages(
    question: str,
    context: str,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> List[Dict[str, str]]:
    """질문과 근거를 Answer Generation 메시지로 구성한다."""

    if not isinstance(question, str):
        raise ValueError("Question must be a string.")

    if not question.strip():
        raise ValueError("Question must not be empty.")

    if not isinstance(context, str):
        raise ValueError("Answer context must be a string.")

    if not context.strip():
        raise ValueError("Answer context must not be empty.")

    system_prompt = get_answer_prompt(prompt_version)

    user_prompt = (
        f"[User Question]\n" f"{question}\n\n" f"[Evidence Context]\n" f"{context}"
    )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def extract_answer_response_content(
    response: ChatCompletion,
) -> str:
    """정상 종료된 모델 응답에서 유효한 답변 문자열을 추출한다."""

    if not response.choices:
        raise AnswerResponseError("LLM returned no choices.")

    choice = response.choices[0]

    if choice.finish_reason == "length":
        raise AnswerResponseError("LLM answer exceeded the output token limit.")

    if choice.finish_reason != "stop":
        raise AnswerResponseError(f"Unexpected finish reason: {choice.finish_reason!r}.")

    content = choice.message.content

    if content is None:
        raise AnswerResponseError("LLM returned no content.")
    
    if not content.strip():
        raise AnswerResponseError("LLM returned an empty answer.")

    return content.strip()