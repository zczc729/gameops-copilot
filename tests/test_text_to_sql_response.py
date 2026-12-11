import json
from hashlib import sha256
from unittest.mock import Mock

import httpx
from openai import APIConnectionError
from openai.types.chat import ChatCompletion
import pytest

from src.agent.prompts.text_to_sql import (
    DEFAULT_PROMPT_VERSION,
    TEXT_TO_SQL_PROMPTS,
    get_text_to_sql_prompt,
)
from src.agent.schema_context import get_schema_context
from src.agent.sql_generation_node import sql_generation_node
from src.agent.text_to_sql import (
    SQLGenerationRejectedError,
    SQLGenerationResponseError,
    extract_sql_response_content,
    generate_sql,
    parse_sql_response,
)

SQL = "SELECT COUNT(*) FROM ops.v_session_details"
QUESTION = "세션은 몇 건이야?"


def completion(content, finish_reason="stop"):
    return ChatCompletion.model_validate({
        "id": "test-completion",
        "created": 0,
        "model": "gemma4:e4b",
        "object": "chat.completion",
        "choices": [{"index": 0, "finish_reason": finish_reason,
                     "message": {"role": "assistant", "content": content}}],
    })


def test_extract_preserves_raw_content():
    raw = '   {"sql": null}\n'
    assert extract_sql_response_content(completion(raw)) == raw


def test_extract_rejects_empty_choices():
    response = completion("{}").model_copy(update={"choices": []})
    with pytest.raises(SQLGenerationResponseError, match="no choices"):
        extract_sql_response_content(response)


@pytest.mark.parametrize("reason", ["length", "content_filter", "tool_calls", "function_call"])
def test_extract_requires_normal_finish(reason):
    with pytest.raises(SQLGenerationResponseError, match=reason):
        extract_sql_response_content(completion('{"sql": null}', reason))


@pytest.mark.parametrize("content", [None, "", " \t\r\n"])
def test_extract_rejects_missing_or_blank_content(content):
    with pytest.raises(SQLGenerationResponseError, match="empty content"):
        extract_sql_response_content(completion(content))


def test_parse_preserves_json_decode_error_cause():
    with pytest.raises(SQLGenerationResponseError, match="invalid JSON") as caught:
        parse_sql_response('{"sql":')
    assert isinstance(caught.value.__cause__, json.JSONDecodeError)


@pytest.mark.parametrize("content", ["null", "[]", '"SELECT 1"', "8", "true"])
def test_parse_requires_json_object(content):
    with pytest.raises(SQLGenerationResponseError, match="JSON object"):
        parse_sql_response(content)


def test_parse_requires_sql_key():
    with pytest.raises(SQLGenerationResponseError, match="contain a 'sql' key"):
        parse_sql_response('{"query": null}')


def test_parse_distinguishes_explicit_refusal():
    with pytest.raises(SQLGenerationRejectedError) as caught:
        parse_sql_response('{"sql": null}')
    assert not isinstance(caught.value, SQLGenerationResponseError)


@pytest.mark.parametrize("sql", [7, False, [], {}, "", " \t\n"])
def test_parse_rejects_invalid_sql_values(sql):
    with pytest.raises(SQLGenerationResponseError, match="non-empty SQL string"):
        parse_sql_response(json.dumps({"sql": sql}))


@pytest.mark.parametrize("version", [None, "v3"])
def test_generate_uses_selected_prompt_and_calls_sdk_once(version):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion(json.dumps({"sql": f" \n {SQL} \t"}))
    schema = get_schema_context()
    prompt_kwargs = {} if version is None else {"prompt_version": version}
    assert generate_sql(client, QUESTION, schema, **prompt_kwargs) == SQL
    create.assert_called_once_with(
        model="gemma4:e4b",
        messages=[{"role": "system", "content": get_text_to_sql_prompt(schema, version or "v2")},
                  {"role": "user", "content": QUESTION}],
        temperature=0, response_format={"type": "json_object"}, reasoning_effort="none", max_tokens=1024,
    )


def test_prompt_registry_keeps_v1_and_v2_templates_and_v2_default():
    assert DEFAULT_PROMPT_VERSION == "v2"
    expected = {
        "v1": "29d7719f51a38600d9067fdbc302d841ba1cf6ba73f0e9a42a78874835ce706e",
        "v2": "d0fa13b41a30746d73a4f676bec25de09ab95fd6e0c457b9b58f9a401771ffb0",
    }
    for version, digest in expected.items():
        assert sha256(TEXT_TO_SQL_PROMPTS[version].encode()).hexdigest() == digest
    schema = get_schema_context()
    assert get_text_to_sql_prompt(schema) == get_text_to_sql_prompt(schema, "v2")
    assert schema in get_text_to_sql_prompt(schema, "v3")
    assert get_text_to_sql_prompt(schema, "v3") != get_text_to_sql_prompt(schema)


def test_generate_propagates_sdk_exception_without_retry():
    client = Mock()
    create = client.chat.completions.create
    error = APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:11435/v1/chat/completions"))
    create.side_effect = error
    with pytest.raises(APIConnectionError) as caught:
        generate_sql(client, QUESTION, get_schema_context())
    assert caught.value is error
    create.assert_called_once()


@pytest.mark.parametrize(("content", "reason", "status", "query"), [
    (json.dumps({"sql": SQL}), "stop", "success", SQL),
    ('{"sql": null}', "stop", "rejected", None),
    ('{"sql": null}', "length", "failed", None),
    ('{"sql":', "stop", "failed", None),
    ('{}', "stop", "failed", None),
])
def test_node_keeps_generation_status_contract(content, reason, status, query):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion(content, reason)
    assert sql_generation_node({"question": "전체 질문", "sql_question": QUESTION}, client) == {
        "sql_query": query, "sql_generation_status": status,
    }
    create.assert_called_once()
    assert create.call_args.kwargs["messages"][-1] == {"role": "user", "content": QUESTION}


def test_node_maps_sdk_exception_to_failure():
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:11435/v1/chat/completions"))
    assert sql_generation_node({"question": QUESTION}, client) == {
        "sql_query": None, "sql_generation_status": "failed",
    }
    create.assert_called_once()
