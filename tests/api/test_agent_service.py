from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from src.services.agent_service import AgentBusyError, AgentResult, AgentService
from .support import ANSWER, QUESTION, WAIT_SECONDS


@pytest.mark.parametrize("route", ["sql", "rag", "both"])
def test_run_dispatches_exact_question_and_returns_timed_result(graph, route):
    graph.invoke.return_value["route"] = route
    with patch("src.services.agent_service.time.perf_counter", side_effect=[10.0, 10.125]) as clock:
        result = AgentService(graph).run(QUESTION)

    graph.invoke.assert_called_once_with({"question": QUESTION})
    assert clock.call_count == 2
    assert result == AgentResult(route=route, answer=ANSWER, elapsed_ms=125)


def test_sequential_requests_each_get_a_new_state_and_can_complete(graph):
    service = AgentService(graph)

    def invoke(state):
        assert set(state) == {"question"}
        state["graph_private"] = True
        return graph.invoke.return_value

    graph.invoke.side_effect = invoke
    assert service.run("첫 질문").answer == ANSWER
    assert service.run("두 번째 질문").answer == ANSWER

    first, second = [call.args[0] for call in graph.invoke.call_args_list]
    assert first is not second
    assert [first["question"], second["question"]] == ["첫 질문", "두 번째 질문"]


def test_graph_exception_is_propagated_and_lock_is_released(graph):
    service = AgentService(graph)
    failure = RuntimeError("synthetic Graph error")
    graph.invoke.side_effect = [failure, graph.invoke.return_value]
    with pytest.raises(RuntimeError) as caught:
        service.run(QUESTION)
    assert caught.value is failure
    assert service.run(QUESTION).route == "sql"
    assert graph.invoke.call_count == 2


@pytest.mark.parametrize("required_key", ["route", "final_answer"])
def test_incomplete_graph_result_propagates_error_and_releases_lock(graph, required_key):
    service = AgentService(graph)
    incomplete = graph.invoke.return_value.copy()
    del incomplete[required_key]
    graph.invoke.side_effect = [incomplete, graph.invoke.return_value]
    with pytest.raises(KeyError) as caught:
        service.run(QUESTION)
    assert caught.value.args == (required_key,)
    assert service.run(QUESTION).answer == ANSWER


@pytest.mark.parametrize("graph_fails", [False, True], ids=["first-completes", "first-raises"])
def test_parallel_requests_cannot_release_another_threads_lock(blocking_graph, graph_fails):
    service = AgentService(blocking_graph)
    if graph_fails:
        blocking_graph.failure = RuntimeError("first execution failed")

    with ThreadPoolExecutor(max_workers=6) as pool:
        first = pool.submit(service.run, "first")
        try:
            assert blocking_graph.entered.wait(WAIT_SECONDS)
            contenders = [pool.submit(service.run, f"contender {index}") for index in range(5)]
            for contender in contenders:
                with pytest.raises(AgentBusyError):
                    contender.result(timeout=WAIT_SECONDS)
            with pytest.raises(AgentBusyError):
                service.run("lock probe after rejected contenders")
            assert blocking_graph.calls == [{"question": "first"}]
            assert blocking_graph.active == 1
        finally:
            blocking_graph.release.set()

        if graph_fails:
            with pytest.raises(RuntimeError) as caught:
                first.result(timeout=WAIT_SECONDS)
            assert caught.value is blocking_graph.failure
        else:
            assert first.result(timeout=WAIT_SECONDS).route == "both"

    assert service.run("after release").answer == ANSWER
    assert blocking_graph.calls == [{"question": "first"}, {"question": "after release"}]
    assert blocking_graph.max_active == 1
    assert blocking_graph.active == 0
