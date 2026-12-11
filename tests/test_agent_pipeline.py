"""실제 LangGraph 분기와 상태 갱신을 외부 서비스 Mock으로 검증한다."""

import json
import os
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from unittest.mock import Mock, call

import httpx
import pytest
from markdown_it import MarkdownIt
from openai import OpenAIError
from tokenizers import Tokenizer, models, pre_tokenizers

from src.agent import answer_node as answer_node_module
from src.agent import context_budget
from src.agent.answer import (
    AnswerResponseError,
    MAX_ANSWER_OUTPUT_TOKENS,
    build_answer_messages,
)
from src.agent.answer_context import prepare_answer_context
from src.agent.context_budget import AnswerTokenizer, count_answer_input_tokens
from src.agent.evidence_processor import (
    format_processed_answer_evidence,
    process_answer_evidence,
)
from src.agent.graph import (
    create_agent_graph,
    create_rag_graph,
    create_router_graph,
    create_router_rag_graph,
    create_sql_graph,
    select_after_sql,
    select_after_sql_generation,
    select_next_node,
)
from src.agent.prompts.answer import ANSWER_PROMPT_V2
from src.agent.prompts.router import ROUTER_PROMPTS, get_router_prompt
from src.agent.prompts.text_to_sql import get_text_to_sql_prompt
from src.agent.rag_node import rag_node
from src.agent.router import classify_route
from src.agent.router_benchmark import run_router_benchmark, summarize_router_benchmark
from src.agent.schema_context import get_schema_context
from src.agent.sql_generation_node import sql_generation_node
from src.agent.sql_node import sql_node
from src.rag.document import RAGDocument
from src.sql_tool.evaluation_dataset import TextToSQLEvaluationQuestion
from src.sql_tool.evaluation_runner import evaluate_dataset
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import SQLExecutionError, SQLExecutionResult
from src.sql_tool.sql_validator import SQLValidationError, validate_sql

import try_router_benchmark

QUESTION = "  운영 질문  "
SQL_QUESTION = "결제 금액 합계를 알려줘."
RAG_QUESTION = "환불 정책을 알려줘."
SQL = "SELECT SUM(total_payment_krw) AS total FROM ops.v_user_payment_summary;"
EXECUTED_SQL = validate_sql(SQL)
FINAL_ANSWER = "운영 질문에 대한 최종 답변입니다."
SYSTEM_HEADING = "## 시스템 확인 정보"


def sql_system_section(view):
    return f"{SYSTEM_HEADING}\n\n**SQL 조회 출처**\n\n- `{view}`"


def completion(payload):
    return Mock(
        choices=[Mock(finish_reason="stop", message=Mock(content=json.dumps(payload)))]
    )


def route_payload(route):
    return {
        "route": route,
        "sql_question": f" {SQL_QUESTION} ",
        "rag_question": f" {RAG_QUESTION} ",
    }


@pytest.fixture
def rag_service():
    document = RAGDocument(
        source_type="operation_policy",
        source_id=1,
        source_key="refund-policy",
        title="유료 상품 환불 정책",
        content="환불 안내 본문",
        created_at=datetime(2026, 11, 26),
        metadata={},
    )
    service = Mock()
    service.search.return_value = [document]
    return service


@pytest.fixture
def sql_executor(monkeypatch):
    executor = Mock(
        return_value=SQLExecutionResult(
            ["total"],
            [{"total": 100}],
            False,
            executed_sql=EXECUTED_SQL,
        )
    )
    monkeypatch.setattr("src.agent.sql_node.execute_read_query", executor)
    return executor


@pytest.fixture
def provenance(monkeypatch):
    render = Mock(wraps=answer_node_module.render_answer_with_provenance)
    monkeypatch.setattr(answer_node_module, "render_answer_with_provenance", render)
    return render


@pytest.fixture
def answer_tokenizer():
    tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    return AnswerTokenizer(
        tokenizer=tokenizer,
        model_digest="a" * 64,
        manifest_sha256="b" * 64,
        tokenizer_digest="sha256:" + "c" * 64,
        vocab_size=1,
        renderer="gemma4",
        runner="mlx",
    )


@pytest.fixture
def runtime_responses(answer_tokenizer):
    return {
        "/api/chat": {"done": True, "done_reason": "load"},
        "/api/version": {"version": "0.40.19"},
        "/api/ps": {
            "models": [
                {
                    "name": "gemma4:e4b",
                    "digest": answer_tokenizer.model_digest,
                    "runner": "mlx",
                    "context_length": 8192,
                }
            ]
        },
    }


@pytest.fixture
def runtime_client(runtime_responses):
    def respond(request):
        path = request.url.path
        if path == "/api/chat":
            assert request.method == "POST"
            assert json.loads(request.content)["messages"] == []
        else:
            assert request.method == "GET"
        response = runtime_responses[path]
        if isinstance(response, httpx.RequestError):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    with httpx.Client(
        base_url="http://ollama.test",
        transport=httpx.MockTransport(respond),
    ) as client:
        yield client


@pytest.mark.parametrize(
    ("model_args", "expected_model"),
    [((), "gemma4:e4b"), (("custom-model",), "custom-model")],
)
def test_router_default_and_explicit_models_send_unchanged_v1(
    model_args, expected_model
):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion(route_payload("sql"))

    result = classify_route(client, QUESTION, *model_args)

    assert result == {"route": "sql", "sql_question": QUESTION, "rag_question": None}
    prompt = get_router_prompt("v1")
    assert get_router_prompt() == prompt
    # SHA-256 of the original hard-coded system message, including whitespace.
    assert sha256(prompt.encode("utf-8")).hexdigest() == (
        "f92af48a592c58851a72fdbc16a68dc022f7483b40f879a7cbe558a8de061a21"
    )
    create.assert_called_once_with(
        model=expected_model,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": QUESTION},
        ],
        temperature=0,
        response_format={"type": "json_object"},
        reasoning_effort="none",
        max_tokens=512,
    )


def test_router_rejects_unknown_prompt_version_before_llm_call():
    client = Mock()
    error = "Unknown Router prompt version 'unknown'"

    with pytest.raises(ValueError, match=error):
        get_router_prompt("unknown")
    with pytest.raises(ValueError, match=error):
        classify_route(client, QUESTION, prompt_version="unknown")
    with pytest.raises(ValueError, match=error):
        run_router_benchmark(client, [], "qwen3.5:4b", prompt_version="unknown")

    client.chat.completions.create.assert_not_called()


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"sql_question": None, "rag_question": "정책"}, "Invalid route"),
        (route_payload("unknown"), "Invalid route"),
        ({"route": "rag", "rag_question": "정책"}, "Required question fields"),
        ({"route": "sql", "sql_question": "결제"}, "Required question fields"),
        ({**route_payload("both"), "sql_question": None}, "must be strings"),
        ({**route_payload("both"), "rag_question": 1}, "must be strings"),
        ({**route_payload("both"), "sql_question": ""}, "must not be empty"),
        ({**route_payload("both"), "rag_question": "\t "}, "must not be empty"),
    ],
)
def test_router_rejects_invalid_output(payload, error):
    client = Mock()
    client.chat.completions.create.return_value = completion(payload)

    with pytest.raises(ValueError, match=error):
        classify_route(client, QUESTION)


def test_router_benchmark_preserves_route_labels_and_errors():
    client = Mock()
    routes = ["rag", "sql", "both", "rag"]
    client.chat.completions.create.side_effect = [
        *(completion(route_payload(route)) for route in routes[:3]),
        completion(route_payload("unknown")),
    ]
    questions = [
        {"question_id": str(i), "question": QUESTION, "expected_route": route}
        for i, route in enumerate(routes)
    ]

    results = run_router_benchmark(client, questions, "qwen3.5:4b")
    summary = summarize_router_benchmark(results)

    assert [row["predicted_route"] for row in results] == ["rag", "sql", "both", None]
    assert [row["correct"] for row in results] == [True, True, True, False]
    assert results[-1]["error"].startswith("RouterResponseError:")
    assert summary["accuracy"] == 0.75
    assert summary["route_accuracy"] == {"rag": 0.5, "sql": 1.0, "both": 1.0}
    assert summary["error_count"] == 1
    for call in client.chat.completions.create.call_args_list:
        assert call.kwargs["model"] == "qwen3.5:4b"
        assert call.kwargs["messages"][0] == {
            "role": "system",
            "content": get_router_prompt("v1"),
        }


def test_router_benchmark_script_records_evaluated_prompt_version(
    monkeypatch, tmp_path
):
    prompt_version = "test-version"
    prompt = "Test Router prompt"
    monkeypatch.setitem(ROUTER_PROMPTS, prompt_version, prompt)
    monkeypatch.setattr(try_router_benchmark, "PROMPT_VERSION", prompt_version)

    dataset = tmp_path / "questions.json"
    dataset.write_text(
        json.dumps(
            [
                {"question_id": "test", "question": QUESTION, "expected_route": "rag"},
            ]
        ),
        encoding="utf-8",
    )
    output_dir = tmp_path / "results"
    monkeypatch.setattr(try_router_benchmark, "DATASET_PATH", dataset)
    monkeypatch.setattr(try_router_benchmark, "OUTPUT_DIR", output_dir)

    model = "test-model:latest"
    monkeypatch.setattr(try_router_benchmark, "MODELS", [model])
    monkeypatch.setattr(
        try_router_benchmark, "validate_models", Mock(return_value={model: "model-id"})
    )
    stop_model = Mock()
    monkeypatch.setattr(try_router_benchmark, "stop_model", stop_model)
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion(route_payload("rag"))
    monkeypatch.setattr(
        try_router_benchmark, "create_llm_client", Mock(return_value=client)
    )

    try_router_benchmark.main()

    create.assert_called_once()
    assert create.call_args.kwargs["messages"][0] == {
        "role": "system",
        "content": prompt,
    }
    (summary_path,) = output_dir.glob("*/summary.json")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    result_path = summary_path.with_name(summary["models"][0]["result_file"])
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert summary["prompt_version"] == result["prompt_version"] == prompt_version
    stop_model.assert_called_once_with(model)
    client.close.assert_called_once_with()


@pytest.mark.parametrize(
    ("route", "status", "sql_error", "execution_status"),
    [
        pytest.param("rag", None, None, None, id="rag"),
        pytest.param("sql", "success", None, "success", id="sql-success"),
        pytest.param("both", "success", None, "success", id="both-success"),
        pytest.param(
            "sql",
            "success",
            SQLValidationError,
            "validation_failed",
            id="sql-validation-failed",
        ),
        pytest.param(
            "sql",
            "success",
            SQLExecutionError,
            "execution_failed",
            id="sql-execution-failed",
        ),
        pytest.param(
            "both",
            "success",
            SQLValidationError,
            "validation_failed",
            id="both-validation-failed",
        ),
        pytest.param(
            "both",
            "success",
            SQLExecutionError,
            "execution_failed",
            id="both-execution-failed",
        ),
        pytest.param("sql", "rejected", None, None, id="sql-rejected"),
        pytest.param("both", "rejected", None, None, id="both-rejected"),
        pytest.param("sql", "failed", None, None, id="sql-generation-failed"),
        pytest.param("both", "failed", None, None, id="both-generation-failed"),
    ],
)
def test_agent_graph_routes(
    route,
    status,
    sql_error,
    execution_status,
    rag_service,
    sql_executor,
    monkeypatch,
    answer_tokenizer,
    runtime_client,
    provenance,
):
    client = Mock()
    create = client.chat.completions.create
    responses = [completion(route_payload(route))]
    if status == "success":
        responses.append(completion({"sql": f" {SQL} "}))
    elif status == "rejected":
        responses.append(completion({"sql": None}))
    elif status == "failed":
        responses.append(
            completion({}) if route == "sql" else OpenAIError("test error")
        )
    original = FINAL_ANSWER
    if route in ("rag", "both"):
        original += "\r\n\r\n- 문서 근거: **유료 상품 환불 정책** [1] 🎮 e\u0301"
    responses.append(
        Mock(choices=[Mock(finish_reason="stop", message=Mock(content=original))])
    )
    create.side_effect = responses
    engine = Mock()
    if sql_error is not None:
        sql_executor.side_effect = sql_error("test SQL error")
    operations = Mock()
    operations.attach_mock(create, "complete")
    operations.attach_mock(sql_executor, "execute_sql")
    operations.attach_mock(rag_service.search, "search_rag")
    operations.attach_mock(provenance, "render_provenance")
    prepare = Mock(wraps=context_budget.prepare_answer_context)
    monkeypatch.setattr(context_budget, "prepare_answer_context", prepare)
    operations.attach_mock(prepare, "prepare_answer")

    graph = create_agent_graph(
        client,
        rag_service,
        engine,
        answer_tokenizer=answer_tokenizer,
        runtime_client=runtime_client,
    )
    state = graph.invoke({"question": QUESTION})

    assert state["question"] == QUESTION
    assert state["route"] == route
    assert (
        state["sql_question"]
        == {"rag": None, "sql": QUESTION, "both": SQL_QUESTION}[route]
    )
    assert (
        state["rag_question"]
        == {"rag": QUESTION, "sql": None, "both": RAG_QUESTION}[route]
    )
    expected_answer = original
    if execution_status == "success":
        expected_answer += "\n\n" + sql_system_section("ops.v_user_payment_summary")
    assert state["final_answer"].encode("utf-8") == expected_answer.encode("utf-8")
    provenance.assert_called_once_with(
        answer=original, evidence=state["answer_evidence"]
    )
    assert provenance.call_args.kwargs["evidence"] is state["answer_evidence"]
    assert create.call_count == len(responses)
    router_call = create.call_args_list[0].kwargs
    assert router_call["model"] == "gemma4:e4b"
    assert router_call["messages"] == [
        {"role": "system", "content": get_router_prompt("v1")},
        {"role": "user", "content": QUESTION},
    ]
    answer_calls = [
        request
        for request in create.call_args_list
        if request.kwargs["messages"][0]["content"] == ANSWER_PROMPT_V2
    ]
    assert answer_calls == [create.call_args_list[-1]]
    answer_call = answer_calls[0].kwargs
    assert {key: value for key, value in answer_call.items() if key != "messages"} == {
        "model": "gemma4:e4b",
        "temperature": 0.0,
        "max_tokens": 2048,
        "reasoning_effort": "none",
    }
    prompt = answer_call["messages"][1]["content"]
    prefix = f"[User Question]\n{QUESTION}\n\n[Evidence Context]\n"
    assert prompt.startswith(prefix)
    context = prompt.removeprefix(prefix)
    assert state["answer_evidence"].prepared.context == context
    assert context == prepare_answer_context(state).context
    assert SYSTEM_HEADING not in context
    sql_evidence, rag_header, rag_evidence = context.partition("[RAG Evidence]\n")
    expected_operations = ["complete"]

    if status is None:
        assert "sql_generation_status" not in state
        assert "sql_query" not in state
    else:
        expected_operations.append("complete")
        assert state["sql_generation_status"] == status
        generation_call = create.call_args_list[1].kwargs
        assert generation_call["messages"] == [
            {
                "role": "system",
                "content": get_text_to_sql_prompt(get_schema_context(), "v2"),
            },
            {"role": "user", "content": state["sql_question"]},
        ]
        assert generation_call["model"] == "gemma4:e4b"
        assert state["sql_query"] == (SQL if status == "success" else None)

    if status == "success":
        expected_operations.append("execute_sql")
        sql_executor.assert_called_once_with(engine, SQL)
        assert state["sql_execution_status"] == execution_status
        if sql_error is None:
            assert state["sql_result"] == sql_executor.return_value
        else:
            assert state["sql_result"] is None
    else:
        sql_executor.assert_not_called()
        assert "sql_result" not in state
        assert "sql_execution_status" not in state

    if route == "rag":
        assert not sql_evidence
    else:
        assert sql_evidence.startswith(
            f"[SQL Evidence]\nStatus: {execution_status or status}\n"
        )
        if execution_status == "success":
            assert EXECUTED_SQL != SQL
            assert f"Query:\n{EXECUTED_SQL}\n" in sql_evidence
            assert SQL not in sql_evidence
            raw_result = sql_evidence.split("\nResult:\n", 1)[1]
            result, _ = json.JSONDecoder().raw_decode(raw_result)
            assert result["rows"] == state["sql_result"].rows
        else:
            assert "Query:" not in sql_evidence
            assert "Result:" not in sql_evidence

    if route == "sql":
        rag_service.search.assert_not_called()
        assert "rag_documents" not in state
        assert "rag_evidence" not in state
        assert not rag_header
    else:
        expected_operations.append("search_rag")
        rag_service.search.assert_called_once_with(state["rag_question"], top_k=3)
        assert state["rag_documents"] == rag_service.search.return_value
        assert "유료 상품 환불 정책" in state["rag_evidence"]
        assert rag_evidence.startswith("Status: success\n")
        assert state["rag_evidence"] in rag_evidence

    expected_operations.extend(["prepare_answer", "complete", "render_provenance"])
    assert [operation[0] for operation in operations.mock_calls] == expected_operations
    prepare.assert_called_once()
    engine.connect.assert_not_called()


@pytest.mark.parametrize("failing_step", ["context", "completion", "length", "empty"])
def test_agent_graph_propagates_answer_error(
    rag_service,
    sql_executor,
    monkeypatch,
    failing_step,
    answer_tokenizer,
    runtime_client,
    provenance,
):
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = [completion(route_payload("rag"))]
    if failing_step == "context":
        error = ValueError("answer context failed")
        prepare = Mock(side_effect=error)
        monkeypatch.setattr(context_budget, "prepare_answer_context", prepare)
    elif failing_step == "completion":
        error = OpenAIError("answer call failed")
        create.side_effect = [completion(route_payload("rag")), error]
    else:
        reason, content, message = (
            ("length", FINAL_ANSWER, "LLM answer exceeded the output token limit")
            if failing_step == "length"
            else ("stop", " \n ", "LLM returned an empty answer")
        )
        error = AnswerResponseError(message)
        create.side_effect = [
            completion(route_payload("rag")),
            Mock(choices=[Mock(finish_reason=reason, message=Mock(content=content))]),
        ]
    graph = create_agent_graph(
        client,
        rag_service,
        Mock(),
        answer_tokenizer=answer_tokenizer,
        runtime_client=runtime_client,
    )

    with pytest.raises(type(error)) as raised:
        graph.invoke({"question": QUESTION})

    if failing_step in ("context", "completion"):
        assert raised.value is error
    else:
        assert str(error) in str(raised.value)
    provenance.assert_not_called()
    rag_service.search.assert_called_once_with(QUESTION, top_k=3)
    sql_executor.assert_not_called()
    if failing_step == "context":
        prepare.assert_called_once()
        create.assert_called_once()
    else:
        assert create.call_count == 2
        assert create.call_args.kwargs["messages"][0]["content"] == ANSWER_PROMPT_V2


@pytest.mark.parametrize(
    ("model_args", "expected_model", "version_kwargs", "expected_version"),
    [
        pytest.param((), "gemma4:e4b", {}, "v2", id="default-v2"),
        pytest.param((), "gemma4:e4b", {"prompt_version": "v5"}, "v5", id="explicit-v5"),
        pytest.param(("custom-model",), "custom-model", {}, "v2", id="runtime-mismatch"),
    ],
)
def test_answer_node_passes_legacy_context_and_returns_processed_evidence(
    monkeypatch,
    model_args,
    expected_model,
    version_kwargs,
    expected_version,
    answer_tokenizer,
    runtime_client,
):
    state = {"question": QUESTION, "route": "rag", "rag_documents": []}
    client = Mock()
    fitted = context_budget.fit_answer_evidence_budget(
        state,
        answer_tokenizer.tokenizer,
        input_budget=6080,
        prompt_version=expected_version,
        legacy_context=True,
    )
    operations = Mock()
    for owner, name in [
        (runtime_client, "post"),
        (answer_node_module, "verify_answer_runtime"),
        (answer_node_module, "calculate_input_token_budget"),
        (answer_node_module, "fit_answer_evidence_budget"),
        (answer_node_module, "validate_answer_evidence"),
        (answer_node_module, "render_answer_with_provenance"),
    ]:
        spy = Mock(wraps=getattr(owner, name))
        operations.attach_mock(spy, name)
        monkeypatch.setattr(owner, name, spy)
    operations.generate_answer.return_value = FINAL_ANSWER
    monkeypatch.setattr(
        answer_node_module, "generate_answer", operations.generate_answer
    )

    def invoke():
        return answer_node_module.answer_node(
            state,
            client,
            *model_args,
            answer_tokenizer=answer_tokenizer,
            runtime_client=runtime_client,
            **version_kwargs,
        )

    expected_calls = [
        call.post(
            "/api/chat",
            json={
                "model": expected_model,
                "messages": [],
                "stream": False,
                "keep_alive": "5m",
            },
        ),
        call.verify_answer_runtime(runtime_client, answer_tokenizer),
    ]
    if model_args:
        with pytest.raises(
            ValueError, match="Answer model does not match verified runtime"
        ):
            invoke()
        assert operations.mock_calls == expected_calls
        return

    update = invoke()

    assert operations.mock_calls == expected_calls + [
        call.calculate_input_token_budget(8192),
        call.fit_answer_evidence_budget(
            state=state,
            tokenizer=answer_tokenizer.tokenizer,
            input_budget=6080,
            prompt_version=expected_version,
            legacy_context=True,
        ),
        call.validate_answer_evidence(
            state=state,
            evidence=fitted,
            context=fitted.prepared.context,
            tokenizer=answer_tokenizer.tokenizer,
            input_budget=6080,
            prompt_version=expected_version,
            legacy_context=True,
        ),
        call.verify_answer_runtime(runtime_client, answer_tokenizer),
        call.generate_answer(
            client=client,
            question=QUESTION,
            prompt_version=expected_version,
            context=fitted.prepared.context,
            model=expected_model,
        ),
        call.render_answer_with_provenance(answer=FINAL_ANSWER, evidence=fitted),
    ]
    assert update == {"final_answer": FINAL_ANSWER, "answer_evidence": fitted}
    assert (
        operations.render_answer_with_provenance.call_args.kwargs["evidence"]
        is update["answer_evidence"]
    )


@pytest.mark.parametrize(
    ("endpoint", "key", "value", "message"),
    [
        ("/api/ps", "digest", "f" * 64, "digest mismatch"),
        ("/api/ps", "runner", "llama", "runner mismatch"),
        ("/api/version", "version", "0.40.20", "version mismatch"),
        (
            "/api/version",
            "version",
            "0.40.21",
            "Answer runtime changed before generation",
        ),
        ("/api/ps", "context_length", 4096, "Answer runtime changed before generation"),
        (
            "/api/ps",
            "context_length",
            16384,
            "Answer runtime changed before generation",
        ),
    ],
)
def test_answer_node_rechecks_runtime_after_evidence_validation(
    monkeypatch,
    answer_tokenizer,
    runtime_client,
    runtime_responses,
    endpoint,
    key,
    value,
    message,
    provenance,
):
    client = Mock()
    state = {"question": QUESTION, "route": "rag", "rag_documents": []}
    validate = answer_node_module.validate_answer_evidence

    def validate_then_change_runtime(**kwargs):
        result = validate(**kwargs)
        assert result.valid
        response = runtime_responses[endpoint]
        target = response["models"][0] if endpoint == "/api/ps" else response
        target[key] = value
        return result

    monkeypatch.setattr(
        answer_node_module, "validate_answer_evidence", validate_then_change_runtime
    )
    with pytest.raises(RuntimeError, match=message):
        answer_node_module.answer_node(
            state,
            client,
            answer_tokenizer=answer_tokenizer,
            runtime_client=runtime_client,
        )
    client.chat.completions.create.assert_not_called()
    provenance.assert_not_called()


def test_agent_graph_does_not_generate_answer_when_evidence_validation_fails(
    monkeypatch,
    answer_tokenizer,
    runtime_client,
    rag_service,
    provenance,
):
    client = Mock()
    client.chat.completions.create.return_value = completion(route_payload("rag"))
    fit_evidence = answer_node_module.fit_answer_evidence_budget

    def fit_and_tamper_with_context(**kwargs):
        evidence = fit_evidence(**kwargs)
        evidence.prepared.context += "\n근거 없는 결론"
        return evidence

    verify = Mock(wraps=answer_node_module.verify_answer_runtime)
    monkeypatch.setattr(answer_node_module, "verify_answer_runtime", verify)
    monkeypatch.setattr(
        answer_node_module, "fit_answer_evidence_budget", fit_and_tamper_with_context
    )
    graph = create_agent_graph(
        client,
        rag_service,
        Mock(),
        answer_tokenizer=answer_tokenizer,
        runtime_client=runtime_client,
    )

    with pytest.raises(
        ValueError, match="Evidence validation failed: Prepared evidence"
    ):
        graph.invoke({"question": QUESTION})
    verify.assert_called_once_with(runtime_client, answer_tokenizer)
    client.chat.completions.create.assert_called_once()  # Router only.
    provenance.assert_not_called()


def test_agent_graph_blocks_answer_when_fitted_evidence_has_a_type_change(
    monkeypatch,
    answer_tokenizer,
    runtime_client,
    rag_service,
    sql_executor,
    provenance,
):
    client = Mock()
    client.chat.completions.create.side_effect = [
        completion(route_payload("sql")),
        completion({"sql": SQL}),
    ]
    fit_evidence = answer_node_module.fit_answer_evidence_budget

    def fit_and_replace_count(**kwargs):
        evidence = fit_evidence(**kwargs)
        payload = evidence.prepared.sql_evidence.payload
        payload["included_row_count"] = float(payload["included_row_count"])
        return evidence

    monkeypatch.setattr(
        answer_node_module, "fit_answer_evidence_budget", fit_and_replace_count
    )
    graph = create_agent_graph(
        client,
        rag_service,
        Mock(),
        answer_tokenizer=answer_tokenizer,
        runtime_client=runtime_client,
    )

    with pytest.raises(ValueError, match="Evidence validation failed: SQL payload"):
        graph.invoke({"question": QUESTION})
    assert (
        client.chat.completions.create.call_count == 2
    )  # Router and SQL generation only.
    provenance.assert_not_called()


def test_answer_node_rejects_omitted_sql_evidence_when_legacy_requires_a_row(
    monkeypatch,
    answer_tokenizer,
    runtime_client,
    provenance,
):
    query = "SELECT end_reason FROM ops.v_session_details"
    state = {
        "question": QUESTION,
        "route": "sql",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": SQLExecutionResult(
            ["end_reason"],
            [{"end_reason": "가" * 7000}],
            False,
            executed_sql=query,
        ),
    }
    omitted = process_answer_evidence(prepare_answer_context(state))
    assert omitted.prepared.sql_evidence.status == "context_limit_exceeded"
    assert omitted.prepared.sql_evidence.query is None
    monkeypatch.setattr(
        answer_node_module, "fit_answer_evidence_budget", Mock(return_value=omitted)
    )
    client = Mock()

    with pytest.raises(
        ValueError, match="Evidence validation failed: Prepared evidence"
    ):
        answer_node_module.answer_node(
            state,
            client,
            answer_tokenizer=answer_tokenizer,
            runtime_client=runtime_client,
        )

    client.chat.completions.create.assert_not_called()
    provenance.assert_not_called()


@pytest.mark.parametrize(
    ("endpoint", "payload", "error", "message"),
    [
        pytest.param(
            "/api/chat",
            httpx.Response(503),
            httpx.HTTPStatusError,
            "503",
            id="load-failed",
        ),
        pytest.param(
            "/api/chat",
            httpx.ConnectError("Ollama unavailable"),
            httpx.ConnectError,
            "unavailable",
            id="load-connection-failed",
        ),
        pytest.param(
            "/api/version",
            {"version": "0.40.18"},
            RuntimeError,
            "version mismatch",
            id="version-mismatch",
        ),
        pytest.param(
            "/api/ps",
            {"models": []},
            RuntimeError,
            "loaded model",
            id="unloaded-after-load",
        ),
        *[
            pytest.param(
                "/api/ps",
                {
                    "models": [
                        {
                            "name": "gemma4:e4b",
                            "digest": "a" * 64,
                            "runner": "mlx",
                            "context_length": 8192,
                            **override,
                        }
                    ]
                },
                error,
                message,
                id=case,
            )
            for case, override, error, message in [
                (
                    "digest-mismatch",
                    {"digest": "f" * 64},
                    RuntimeError,
                    "digest mismatch",
                ),
                (
                    "runner-mismatch",
                    {"runner": "llama.cpp"},
                    RuntimeError,
                    "runner mismatch",
                ),
                (
                    "invalid-window",
                    {"context_length": 0},
                    RuntimeError,
                    "context_length",
                ),
                (
                    "no-positive-budget",
                    {"context_length": 2112},
                    ValueError,
                    "budget must be positive",
                ),
            ]
        ],
    ],
)
def test_answer_node_stops_on_runtime_failure(
    answer_tokenizer,
    runtime_client,
    runtime_responses,
    monkeypatch,
    endpoint,
    payload,
    error,
    message,
    provenance,
):
    runtime_responses[endpoint] = payload
    fit = Mock()
    monkeypatch.setattr(answer_node_module, "fit_answer_evidence_budget", fit)
    client = Mock()

    with pytest.raises(error, match=message):
        answer_node_module.answer_node(
            {"question": QUESTION, "route": "rag", "rag_documents": []},
            client,
            answer_tokenizer=answer_tokenizer,
            runtime_client=runtime_client,
        )

    fit.assert_not_called()
    client.chat.completions.create.assert_not_called()
    provenance.assert_not_called()


@pytest.fixture(scope="module")
def gemma_answer_tokenizer():
    try:
        return context_budget.load_answer_tokenizer()
    except FileNotFoundError as exc:
        pytest.skip(f"locally installed Gemma 4 E4B files required: {exc.filename}")


def test_agent_graph_reuses_tokenizer_and_reads_current_window_with_no_rag_documents(
    rag_service,
    runtime_client,
    runtime_responses,
    gemma_answer_tokenizer,
    monkeypatch,
    provenance,
):
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = [
        completion(route_payload("rag")),
        completion(route_payload("rag")),
        Mock(choices=[Mock(finish_reason="stop", message=Mock(content=FINAL_ANSWER))]),
    ]
    rag_service.search.return_value = []
    running = runtime_responses["/api/ps"]["models"][0]
    running.update(digest=gemma_answer_tokenizer.model_digest, context_length=4096)
    fit = Mock(wraps=answer_node_module.fit_answer_evidence_budget)
    monkeypatch.setattr(answer_node_module, "fit_answer_evidence_budget", fit)
    graph = create_agent_graph(
        client,
        rag_service,
        Mock(),
        answer_tokenizer=gemma_answer_tokenizer,
        runtime_client=runtime_client,
    )
    state = {"question": "안녕?"}

    narrow = graph.invoke(state)

    assert narrow["rag_documents"] == []
    assert narrow["final_answer"] == (
        "현재 모델의 입력 크기 제한으로 필요한 근거를 "
        "충분히 전달할 수 없어 답변을 생성할 수 없습니다."
    )
    assert narrow["answer_evidence"] is None
    create.assert_called_once()
    provenance.assert_not_called()
    running["context_length"] = 8192

    wide = graph.invoke(state)

    assert wide["final_answer"] == FINAL_ANSWER
    provenance.assert_called_once_with(
        answer=FINAL_ANSWER, evidence=wide["answer_evidence"]
    )
    assert create.call_count == 3
    messages = create.call_args.kwargs["messages"]
    assert "[RAG Evidence]\nStatus: no_documents\n" in messages[1]["content"]
    assert [entry.kwargs["input_budget"] for entry in fit.call_args_list] == [
        1984,
        6080,
    ]
    assert all(
        entry.kwargs["tokenizer"] is gemma_answer_tokenizer.tokenizer
        for entry in fit.call_args_list
    )
    assert (
        1984
        < count_answer_input_tokens(gemma_answer_tokenizer.tokenizer, messages)
        <= 6080
    )


@pytest.mark.parametrize(
    ("rows", "documents", "executor_truncated", "can_answer"),
    [
        pytest.param(4, 2, True, True, id="all-rows-and-documents-fit"),
        pytest.param(1, 1, False, True, id="context-truncation-only"),
        pytest.param(1, 1, True, True, id="executor-and-context-truncation"),
        pytest.param(1, 1, False, False, id="minimum-does-not-fit"),
    ],
)
@pytest.mark.parametrize("prompt_version", ["v2", "v5"])
def test_answer_node_measures_the_actual_generation_messages(
    rag_service,
    runtime_client,
    runtime_responses,
    gemma_answer_tokenizer,
    rows,
    documents,
    executor_truncated,
    can_answer,
    prompt_version,
    provenance,
):
    (document,) = rag_service.search.return_value
    document = replace(
        document,
        source_type="knowledge_document",
        metadata={
            "document_type": "refund_policy",
            "effective_at": None,
            "game_version_id": None,
            "platform": None,
            "stage_id": None,
        },
    )
    query = "SELECT duration_seconds, end_reason FROM ops.v_session_details"
    state = {
        "question": QUESTION,
        "route": "both",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": SQLExecutionResult(
            ["duration_seconds", "end_reason"],
            [
                {"duration_seconds": 61 + index, "end_reason": "장애 상세 문구 " * 60}
                for index in range(4)
            ],
            executor_truncated,
            executed_sql=query,
        ),
        "rag_documents": [
            document,
            replace(
                document,
                source_id=2,
                source_key="other",
                content="다른 공지 상세 " * 140,
            ),
        ],
    }
    expected = process_answer_evidence(
        context_budget.prepare_answer_context(
            state,
            included_row_count=rows,
            included_document_count=documents,
        )
    )
    messages = build_answer_messages(QUESTION, expected.prepared.context, prompt_version)
    tokenizer = gemma_answer_tokenizer.tokenizer
    boundary = count_answer_input_tokens(tokenizer, messages)
    budget = boundary if can_answer else boundary - 1
    runtime_responses["/api/ps"]["models"][0].update(
        digest=gemma_answer_tokenizer.model_digest,
        context_length=budget
        + MAX_ANSWER_OUTPUT_TOKENS
        + context_budget.INPUT_HEADROOM_TOKENS,
    )
    client = Mock()
    create = client.chat.completions.create
    create.return_value.choices = [
        Mock(finish_reason="stop", message=Mock(content=FINAL_ANSWER))
    ]

    result = answer_node_module.answer_node(
        state,
        client,
        answer_tokenizer=gemma_answer_tokenizer,
        runtime_client=runtime_client,
        prompt_version=prompt_version,
    )

    if can_answer:
        expected_answer = (
            f"{FINAL_ANSWER}\n\n{sql_system_section('ops.v_session_details')}"
        )
        limitations = []
        if executor_truncated:
            limitations.append(
                "SQL Executor의 반환 제한으로 일부 조회 결과가 제외되었습니다."
            )
        if rows < 4:
            limitations.append(
                f"답변 Context의 크기 제한으로 반환된 4개 행 중 {rows}개 행만 제공되었습니다."
            )
        else:
            limitations.append(
                "Executor가 반환한 4개 행이 모두 답변 생성에 제공되었습니다."
            )
        expected_answer += "\n\n**근거 제공 범위**\n\n" + "\n".join(
            f"- {line}" for line in limitations
        )
        assert result == {"final_answer": expected_answer, "answer_evidence": expected}
        evidence = result["answer_evidence"]
        provenance.assert_called_once_with(answer=FINAL_ANSWER, evidence=evidence)
        assert provenance.call_args.kwargs["evidence"] is evidence
        assert (
            evidence.sql_completeness.executor_returned_row_count
            == len(state["sql_result"].rows)
            == 4
        )
        assert evidence.sql_completeness.included_row_count == rows
        assert evidence.sql_completeness.executor_truncated is executor_truncated
        assert evidence.sql_completeness.context_truncated is (rows < 4)
        assert evidence.rag_completeness.context_truncated is (documents < 2)
        assert evidence.sql_metadata and evidence.rag_metadata
        assert evidence.omitted_computation_count == 0
        assert (
            sum(
                len(group["values"])
                for group in evidence.grouped_computations["groups"]
            )
            > 0
        )
        assert (
            evidence.prepared.sql_evidence.payload["rows"][0]
            is not state["sql_result"].rows[0]
        )
        assert evidence.prepared.rag_evidence.documents[0] is not document
        if rows == 4:
            full_messages = build_answer_messages(
                QUESTION, format_processed_answer_evidence(expected), prompt_version
            )
            assert count_answer_input_tokens(tokenizer, full_messages) > budget
        create.assert_called_once()
        actual = create.call_args.kwargs
        assert actual["messages"] == messages
        assert actual["max_tokens"] == MAX_ANSWER_OUTPUT_TOKENS
        assert count_answer_input_tokens(tokenizer, actual["messages"]) == budget
    else:
        assert result == {
            "final_answer": (
                "현재 모델의 입력 크기 제한으로 필요한 근거를 "
                "충분히 전달할 수 없어 답변을 생성할 수 없습니다."
            ),
            "answer_evidence": None,
        }
        create.assert_not_called()
        provenance.assert_not_called()


@pytest.mark.parametrize(
    ("fence_end", "separator"),
    [("\r\n```", "\n\n"), ("", "\n```\n\n")],
    ids=["closed-fence", "unclosed-fence"],
)
def test_agent_graph_keeps_model_markdown_bytes_and_uses_the_executed_view(
    fence_end,
    separator,
    rag_service,
    sql_executor,
    answer_tokenizer,
    runtime_client,
    provenance,
):
    original = f"요약 🎮 e\u0301\r\n\r\n```text\r\n조회 결과: 1{fence_end}"
    sql_executor.return_value = SQLExecutionResult(
        ["total"],
        [{"total": 1}],
        False,
        executed_sql="SELECT COUNT(*) AS total FROM ops.v_session_details",
    )
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = [
        completion(route_payload("sql")),
        completion({"sql": SQL}),
        Mock(choices=[Mock(finish_reason="stop", message=Mock(content=original))]),
    ]
    graph = create_agent_graph(
        client,
        rag_service,
        Mock(),
        answer_tokenizer=answer_tokenizer,
        runtime_client=runtime_client,
    )

    result = graph.invoke({"question": QUESTION})

    final = result["final_answer"]
    assert final.encode("utf-8") == (
        original + separator + sql_system_section("ops.v_session_details")
    ).encode("utf-8")
    tokens = MarkdownIt("commonmark").parse(final)
    headings = [
        (token.level, token.tag, tokens[index + 1].content)
        for index, token in enumerate(tokens)
        if token.type == "heading_open"
    ]
    assert headings == [(0, "h2", "시스템 확인 정보")]
    assert result["sql_query"] == SQL
    assert (
        result["answer_evidence"].prepared.sql_evidence.query
        == sql_executor.return_value.executed_sql
    )
    provenance.assert_called_once_with(
        answer=original, evidence=result["answer_evidence"]
    )
    assert create.call_count == 3


def test_agent_graph_preserves_zero_rows_from_postgres(
    rag_service,
    runtime_client,
    answer_tokenizer,
):
    port = os.environ.get("GAMEOPS_EXECUTED_SQL_ISOLATED_PORT")
    if port is None:
        pytest.skip("requires disposable PostgreSQL")
    assert port.isdecimal() and int(port) not in (5432, 5433)
    assert os.environ["SQL_READER_HOST"] == "127.0.0.1"
    assert os.environ["SQL_READER_PORT"] == port
    assert os.environ["SQL_READER_DB"] == "gameops"
    assert os.environ["SQL_READER_USER"] == "gameops_sql_reader"
    assert not any(
        name in os.environ
        for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")
    )
    client = Mock()
    query = "SELECT session_id FROM ops.v_session_details WHERE session_id = 0"
    create = client.chat.completions.create
    create.side_effect = [
        completion(route_payload("sql")),
        completion({"sql": query}),
        Mock(choices=[Mock(finish_reason="stop", message=Mock(content=FINAL_ANSWER))]),
    ]
    engine = create_sql_reader_engine()
    try:
        graph = create_agent_graph(
            client,
            rag_service,
            engine,
            answer_tokenizer=answer_tokenizer,
            runtime_client=runtime_client,
        )
        result = graph.invoke({"question": QUESTION})
    finally:
        engine.dispose()

    assert result["sql_execution_status"] == "success"
    assert result["sql_result"].rows == []
    assert (
        result["final_answer"]
        == f"{FINAL_ANSWER}\n\n{sql_system_section('ops.v_session_details')}"
    )
    assert create.call_count == 3
    messages = create.call_args.kwargs["messages"]
    assert "[SQL Evidence]\nStatus: success\n" in messages[1]["content"]
    raw_result = messages[1]["content"].split("\nResult:\n", 1)[1]
    payload, _ = json.JSONDecoder().raw_decode(raw_result)
    assert payload["rows"] == []
    assert payload["original_row_count"] == payload["included_row_count"] == 0
    evidence = result["answer_evidence"]
    assert evidence.sql_completeness.executor_returned_row_count == 0
    assert evidence.sql_completeness.included_row_count == 0
    assert payload["truncated"] is payload["context_truncated"] is False
    assert messages == build_answer_messages(
        QUESTION, result["answer_evidence"].prepared.context
    )
    assert "[SQL Completeness]" not in messages[1]["content"]
    assert count_answer_input_tokens(answer_tokenizer.tokenizer, messages) <= 6080


@pytest.mark.parametrize(
    ("selector", "state"),
    [
        (select_next_node, {}),
        (select_next_node, {"route": "unknown"}),
        (select_after_sql, {"route": "rag"}),
        (
            select_after_sql_generation,
            {"route": "rag", "sql_generation_status": "success"},
        ),
        (select_after_sql_generation, {"route": "sql"}),
        (
            select_after_sql_generation,
            {"route": "both", "sql_generation_status": "unknown"},
        ),
    ],
)
def test_graph_rejects_invalid_branch_state(selector, state):
    with pytest.raises(ValueError):
        selector(state)


@pytest.mark.parametrize("invalid_question", [None, "", " \t"])
def test_nodes_reject_explicit_invalid_questions(invalid_question):
    client = Mock()
    rag_service = Mock()

    with pytest.raises(ValueError, match="SQL question must"):
        sql_generation_node(
            {"question": QUESTION, "sql_question": invalid_question}, client
        )
    with pytest.raises(ValueError, match="RAG question must"):
        rag_node({"question": QUESTION, "rag_question": invalid_question}, rag_service)

    client.chat.completions.create.assert_not_called()
    rag_service.search.assert_not_called()


def test_router_and_rag_standalone_graphs(rag_service):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion(route_payload("both"))
    router_graph = create_router_graph(client)
    rag_graph = create_rag_graph(rag_service)

    assert router_graph.invoke({"question": QUESTION}) == {
        "question": QUESTION,
        "route": "both",
        "sql_question": SQL_QUESTION,
        "rag_question": RAG_QUESTION,
    }

    state = rag_graph.invoke({"question": QUESTION})

    assert "answer" not in router_graph.get_graph().nodes
    assert "answer" not in rag_graph.get_graph().nodes
    create.assert_called_once()
    rag_service.search.assert_called_once_with(QUESTION, top_k=3)
    assert state["rag_documents"] == rag_service.search.return_value
    assert "final_answer" not in state


@pytest.mark.parametrize(
    ("route", "search_question"),
    [("rag", QUESTION), ("sql", QUESTION), ("both", RAG_QUESTION)],
)
def test_router_rag_graph_always_searches(route, search_question, rag_service):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion(route_payload(route))
    graph = create_router_rag_graph(client, rag_service)

    state = graph.invoke({"question": QUESTION})

    assert "answer" not in graph.get_graph().nodes
    create.assert_called_once()
    rag_service.search.assert_called_once_with(search_question, top_k=3)
    assert state["route"] == route
    assert state["rag_question"] == (None if route == "sql" else search_question)
    assert state["rag_documents"] == rag_service.search.return_value
    assert "final_answer" not in state


@pytest.mark.parametrize(
    ("rows", "sql_error", "execution_status"),
    [
        pytest.param([{"total": 100}], None, "success", id="one-row"),
        pytest.param([], None, "success", id="zero-rows"),
        pytest.param(
            [], SQLValidationError, "validation_failed", id="validation-error"
        ),
        pytest.param([], SQLExecutionError, "execution_failed", id="execution-error"),
    ],
)
def test_sql_node_returns_execution_outcome(
    rows, sql_error, execution_status, sql_executor
):
    engine = Mock()
    if sql_error is not None:
        sql_executor.side_effect = sql_error("test SQL error")
    expected_result = None
    if sql_error is None:
        expected_result = SQLExecutionResult(
            ["total"], rows, False, executed_sql=EXECUTED_SQL
        )
        sql_executor.return_value = expected_result
    initial_state = {
        "question": QUESTION,
        "sql_query": SQL,
        "sql_generation_status": "success",
    }

    update = sql_node(initial_state, engine)

    sql_executor.assert_called_once_with(engine, SQL)
    assert update == {
        "sql_result": expected_result,
        "sql_execution_status": execution_status,
    }
    assert initial_state["sql_generation_status"] == "success"


@pytest.mark.parametrize(
    "query_fields",
    [
        {},
        {"sql_query": None},
        {"sql_query": 1},
        {"sql_query": ""},
        {"sql_query": " \t\n"},
    ],
    ids=["missing", "none", "wrong-type", "empty", "whitespace"],
)
def test_sql_node_rejects_invalid_query(query_fields, sql_executor):
    with pytest.raises(ValueError, match="SQL query is missing or empty"):
        sql_node({"question": QUESTION, **query_fields}, Mock())

    sql_executor.assert_not_called()


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError])
def test_sql_node_propagates_unexpected_error(error_type, sql_executor):
    error = error_type("unexpected executor error")
    sql_executor.side_effect = error

    with pytest.raises(error_type) as raised:
        sql_node({"question": QUESTION, "sql_query": SQL}, Mock())

    assert raised.value is error


@pytest.mark.parametrize(
    ("sql_error", "execution_status"),
    [
        (None, "success"),
        (SQLValidationError, "validation_failed"),
        (SQLExecutionError, "execution_failed"),
    ],
)
def test_sql_standalone_graph_uses_supplied_query(
    sql_error, execution_status, sql_executor
):
    engine = Mock()
    if sql_error is not None:
        sql_executor.side_effect = sql_error("test SQL error")

    graph = create_sql_graph(engine)
    state = graph.invoke({"question": QUESTION, "sql_query": SQL})

    assert "answer" not in graph.get_graph().nodes
    sql_executor.assert_called_once_with(engine, SQL)
    assert state["sql_query"] == SQL
    assert state["sql_execution_status"] == execution_status
    if sql_error is None:
        assert state["sql_result"] == sql_executor.return_value
    else:
        assert state["sql_result"] is None
    assert "sql_generation_status" not in state
    assert "final_answer" not in state


def test_sql_generation_and_evaluation_forward_model_and_prompt(monkeypatch):
    client = Mock()
    create = client.chat.completions.create
    create.return_value = completion({"sql": SQL})
    engine = Mock()
    executor = Mock(
        return_value=SQLExecutionResult(
            ["total"],
            [{"total": 100}],
            False,
            executed_sql=EXECUTED_SQL,
        )
    )
    monkeypatch.setattr("src.sql_tool.evaluation_runner.execute_read_query", executor)
    question = TextToSQLEvaluationQuestion(
        id="sql_test",
        category="basic",
        question=QUESTION,
        expected_sql=SQL.rstrip(";"),
        expected_view="ops.v_user_payment_summary",
        answerable=True,
        order_sensitive=False,
    )
    schema_context = get_schema_context()
    model = "qwen3.5:4b"

    generation_state = sql_generation_node({"question": QUESTION}, client, model, "v1")
    results = evaluate_dataset([question], client, engine, schema_context, model, "v1")

    assert generation_state == {"sql_query": SQL, "sql_generation_status": "success"}
    assert create.call_count == 2
    assert create.call_args_list[0] == create.call_args_list[1]
    assert create.call_args.kwargs["model"] == model
    assert create.call_args.kwargs["messages"] == [
        {"role": "system", "content": get_text_to_sql_prompt(schema_context, "v1")},
        {"role": "user", "content": QUESTION},
    ]
    assert results[0].correct is True
    assert [call.args for call in executor.call_args_list] == [
        (engine, SQL),
        (engine, question.expected_sql),
    ]
