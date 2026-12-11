from functools import partial
from typing import Literal, Any, Optional
from typing_extensions import NotRequired
from openai import OpenAI
from langgraph.graph import StateGraph, START, END
from sqlalchemy.engine import Engine

from src.agent.state import AgentState
from src.agent.router_node import router_node
from src.agent.rag_node import rag_node
from src.agent.sql_node import sql_node
from src.agent.sql_generation_node import sql_generation_node
from src.agent.answer_node import answer_node
import httpx

from src.agent.context_budget import AnswerTokenizer
from src.agent.evidence_processor import ProcessedAnswerEvidence


class AnswerAgentState(AgentState):
    # Only this processed prefix was available to Answer Generation.
    answer_evidence: NotRequired[Optional[ProcessedAnswerEvidence]]


def create_router_graph(client: OpenAI):
    """질문 분류와 분해만 실행하는 독립 Graph를 컴파일한다."""
    graph = StateGraph(AgentState)

    router = partial(router_node, client=client)

    graph.add_node("router", router)

    graph.add_edge(START, "router")
    graph.add_edge("router", END)

    return graph.compile()


def select_next_node(
    state: AgentState,
) -> Literal["rag", "sql", "both"]:
    """`route`를 읽어 `rag`는 검색, `sql`과 `both`는 SQL 생성으로 보낸다.

    경로가 누락됐거나 허용 목록에 없으면 ValueError가 발생한다.
    """
    route = state.get("route")

    if route is None or route not in ["rag", "sql", "both"]:
        raise ValueError(f"Invalid route: {route!r}")

    return route


def create_rag_graph(rag_service: Any):
    """원본 질문 또는 직접 지정한 RAG 질문으로 검색하는 독립 Graph를 컴파일한다."""
    graph = StateGraph(AgentState)

    node = partial(rag_node, rag_service=rag_service)

    graph.add_node("rag", node)

    graph.add_edge(START, "rag")
    graph.add_edge("rag", END)

    return graph.compile()


def create_router_rag_graph(
    client: OpenAI,
    rag_service: Any,
):
    """경로와 관계없이 Router 다음에 RAG를 실행하는 독립 Graph를 컴파일한다."""
    graph = StateGraph(AgentState)

    router = partial(router_node, client=client)

    def rag(state: AgentState):
        # SQL 분류에도 원문을 검색하던 동작을 유지하되 Router 상태는 보존한다.
        if state["route"] == "sql":
            state = {**state, "rag_question": state["question"]}
        return rag_node(state, rag_service)

    graph.add_node("router", router)
    graph.add_node("rag", rag)

    graph.add_edge(START, "router")
    graph.add_edge("router", "rag")
    graph.add_edge("rag", END)

    return graph.compile()


def create_sql_graph(engine: Engine):
    """입력 상태의 `sql_query`를 읽기 전용으로 실행하는 독립 Graph를 컴파일한다."""
    graph = StateGraph(AgentState)

    node = partial(sql_node, engine=engine)

    graph.add_node("sql", node)

    graph.add_edge(START, "sql")
    graph.add_edge("sql", END)

    return graph.compile()


def select_after_sql(
    state: AgentState,
) -> Literal["rag", "end"]:
    """SQL 실행 후 `both`는 `rag`, `sql`은 `end`를 선택한다.

    `end`는 조회 단계의 종료 레이블이며 통합 Graph에서는 `answer`에 연결된다.
    그 외 경로는 ValueError로 처리한다.
    """
    route = state.get("route")

    if route == "both":
        return "rag"
    elif route == "sql":
        return "end"
    else:
        raise ValueError()


def create_agent_graph(
    client: OpenAI,
    rag_service: Any,
    sql_engine: Engine,
    *,
    answer_tokenizer: AnswerTokenizer,
    runtime_client: httpx.Client,
    expected_answer_context_window: int | None = None,
):
    """질문 분류에서 SQL·RAG 근거 수집과 최종 답변 생성까지 연결한다.

    SQL 생성 거부·실패와 SQL 검증·실행 실패도 상태로 전달한다. `both`는
    RAG 검색을 이어가고, `sql`은 조회 단계 종료 레이블 `end`를 통해 `answer`로 간다.
    RAG가 끝난 경로도 `answer`로 모이며, 답변 생성에 성공하면 Graph가 종료된다.
    """
    graph = StateGraph(AnswerAgentState)

    router = partial(router_node, client=client)
    rag = partial(rag_node, rag_service=rag_service)
    sql = partial(sql_node, engine=sql_engine)
    sql_generation = partial(sql_generation_node, client=client)
    answer = partial(
        answer_node,
        client=client,
        answer_tokenizer=answer_tokenizer,
        runtime_client=runtime_client,
        expected_context_window=expected_answer_context_window,
    )

    graph.add_node("router", router)
    graph.add_node("rag", rag)
    graph.add_node("sql", sql)
    graph.add_node("sql_generation", sql_generation)
    graph.add_node("answer", answer)

    graph.add_edge(START, "router")

    graph.add_conditional_edges(
        "router",
        select_next_node,
        {"rag": "rag", "sql": "sql_generation", "both": "sql_generation"},
    )

    graph.add_conditional_edges(
        "sql_generation",
        select_after_sql_generation,
        {
            "sql": "sql",
            "rag": "rag",
            "end": "answer",
        }
    )

    graph.add_conditional_edges(
        "sql",
        select_after_sql,
        {
            "rag": "rag",
            "end": "answer",
        },
    )

    graph.add_edge("rag", "answer")

    graph.add_edge("answer", END)

    return graph.compile()


def select_after_sql_generation(
    state: AgentState,
) -> Literal["sql", "rag", "end"]:
    """`route`와 `sql_generation_status`로 생성 이후 경로를 결정한다.

    생성 성공은 `sql`로 이동한다. 거부·실패 시 `both`는 `rag`로 이동하고
    `sql`은 조회 단계의 종료 레이블 `end`를 반환한다. 통합 Graph에서 `end`는
    `answer`에 연결된다. 잘못된 경로나 상태는 ValueError로 처리한다.
    """
    route = state.get("route")
    sql_generation_status = state.get("sql_generation_status")

    if route not in ["sql", "both"]:
        raise ValueError(f"Invalid route: {route!r}")

    if sql_generation_status not in ["success", "rejected", "failed"]:
        raise ValueError(f"Invalid SQL generation status: {sql_generation_status!r}")

    if sql_generation_status == "success":
        return "sql"

    if route == "both":
        return "rag"

    return "end"
