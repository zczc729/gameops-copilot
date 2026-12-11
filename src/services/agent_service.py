from dataclasses import dataclass
from typing import Literal
import logging
import time
from threading import Lock

from langgraph.graph.state import CompiledStateGraph

from src.visualization.builder import OmissionReason, build_visualization
from src.visualization.models import Visualization


logger = logging.getLogger("uvicorn.error.gameops")


class AgentBusyError(RuntimeError):
    """다른 요청이 Agent를 실행 중인 경우 발생한다."""


@dataclass(frozen=True)
class AgentResult:
    """Agent 실행 결과를 보관한다."""

    route: Literal["sql", "rag", "both"]
    answer: str
    elapsed_ms: int
    visualization: Visualization | None = None


class AgentService:
    """운영 분석 Agent의 실행을 관리한다."""

    def __init__(self, graph: CompiledStateGraph) -> None:
        self.graph = graph
        self._lock = Lock()

    def run(self, question: str) -> AgentResult:

        if not self._lock.acquire(blocking=False):
            raise AgentBusyError("Agent is already running.")

        try:
            started = time.perf_counter()

            result = self.graph.invoke(
                {"question": question},
            )

            elapsed = time.perf_counter() - started

            elapsed_ms = int(elapsed * 1000)

            route = result["route"]
            answer = result["final_answer"]
            visualization = None
            if route in ("sql", "both"):
                try:
                    outcome = build_visualization(result.get("answer_evidence"))
                    if not isinstance(outcome, OmissionReason):
                        visualization = outcome
                except Exception:
                    logger.warning("visualization_build_failed route=%s", route)

            return AgentResult(
                route=route,
                answer=answer,
                elapsed_ms=elapsed_ms,
                visualization=visualization,
            )
        finally:
            self._lock.release()
