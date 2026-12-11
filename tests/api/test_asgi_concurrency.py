import asyncio

import anyio
import httpx
import pytest

from src.services.agent_service import AgentService

from .support import WAIT_SECONDS, assert_error


ASK = "/api/v1/ask"


async def disconnecting_request(app, disconnected, body_read, outgoing):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.5"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": ASK,
        "raw_path": ASK.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    async def receive():
        if not body_read.is_set():
            body_read.set()
            return {"type": "http.request", "body": b'{"question":"first"}', "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if disconnected.is_set():
            raise BrokenPipeError("synthetic client connection closed")
        outgoing.append(message)

    await app(scope, receive, send)


@pytest.mark.anyio
@pytest.mark.parametrize("interruption", ["disconnect", "task-cancellation"])
async def test_http_interruption_does_not_unlock_running_graph(api_app, blocking_graph, interruption):
    api_app.state.agent_service = AgentService(blocking_graph)
    disconnected = asyncio.Event()
    body_read = asyncio.Event()
    outgoing = []
    first = asyncio.create_task(disconnecting_request(api_app, disconnected, body_read, outgoing))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_app), base_url="http://testserver") as client:
        try:
            with anyio.fail_after(WAIT_SECONDS):
                await body_read.wait()
                assert await anyio.to_thread.run_sync(blocking_graph.entered.wait, WAIT_SECONDS)
                if interruption == "disconnect":
                    disconnected.set()
                else:
                    assert first.cancel()
                # Give the interrupted task a checkpoint before probing the same ASGI event loop.
                await anyio.lowlevel.checkpoint()
                for endpoint in ("/health", "/ready"):
                    assert (await client.get(endpoint)).status_code == 200
                response = await client.post(ASK, json={"question": "must be rejected"})
                assert_error(response, 503, "AGENT_BUSY", "Agent is already running.")
                assert blocking_graph.calls == [{"question": "first"}]
                assert not blocking_graph.finished.is_set()
        finally:
            blocking_graph.release.set()
            expected_exception = BrokenPipeError if interruption == "disconnect" else asyncio.CancelledError
            with anyio.fail_after(WAIT_SECONDS), pytest.raises(expected_exception):
                await first
        assert outgoing == []
        assert blocking_graph.finished.is_set()
        assert (await client.post(ASK, json={"question": "after release"})).status_code == 200
        assert blocking_graph.calls == [{"question": "first"}, {"question": "after release"}]
        assert blocking_graph.max_active == 1
