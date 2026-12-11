from openai import OpenAI

from src.agent.state import AgentState
from src.agent.router import classify_route, RouterResult


def router_node(
    state: AgentState,
    client: OpenAI,
) -> RouterResult:
    """`question`을 읽어 `route`, `sql_question`, `rag_question`을 반환한다."""

    question = state["question"]
    return classify_route(client=client, question=question)
