import json
from typing import Dict, List

from openai import OpenAI

from src.agent.answer import DEFAULT_ANSWER_MODEL, MAX_ANSWER_OUTPUT_TOKENS

from src.agent.structured_answer import StructuredAnswer
from src.agent.prompts.structured_answer import get_structured_answer_prompt


def build_structured_answer_messages(
    question: str, context: str, prompt_version: str = "v1"
) -> List[Dict[str, str]]:

    system_prompt = get_structured_answer_prompt(prompt_version)

    schema = StructuredAnswer.model_json_schema()

    schema_json = json.dumps(
        schema,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    system_content = f"{system_prompt}\n\n[JSON Schema]\n{schema_json}"

    user_content = f"[User Question]\n{question}\n\n[Evidence Context]\n{context}"

    return [
        {"role": "system", "content": system_content},
        {"role": "user", "content": user_content},
    ]


def generate_structured_answer(
    client: OpenAI,
    question: str,
    context: str,
    model: str = DEFAULT_ANSWER_MODEL,
    prompt_version: str = "v1",
) -> StructuredAnswer:

    messages = build_structured_answer_messages(
        question=question, 
        context=context, 
        prompt_version=prompt_version,
    )

    schema = StructuredAnswer.model_json_schema()

    response = client.chat.completions.create(
        model=model,
        messages=messages,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "structured_answer",
                "strict": True,
                "schema": schema
            }
        },
        temperature=0,
        max_tokens=MAX_ANSWER_OUTPUT_TOKENS,
        reasoning_effort="none",
    )

    choice = response.choices[0]

    if choice.finish_reason != "stop":
        raise ValueError(
            f"Unexpected finish reason: {choice.finish_reason}"
        )

    content = choice.message.content

    if content is None or not content.strip():
        raise ValueError("Structured answer content is empty.")

    return StructuredAnswer.model_validate_json(content)


