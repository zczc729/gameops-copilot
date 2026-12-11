from threading import Event, Lock

from src.api.schemas import ErrorResponse


WAIT_SECONDS = 5
QUESTION = "합성 운영 질문"
ANSWER = "  ## 합성 답변\n\n  - 세부 내용\n"
PRIVATE_SQL = "SELECT synthetic_value"
PRIVATE_ROW = "synthetic-private-row"


class BlockingGraph:
    """Hold the first Graph invocation until the test explicitly releases it."""

    def __init__(self):
        self.entered = Event()
        self.release = Event()
        self.finished = Event()
        self.calls = []
        self.active = 0
        self.max_active = 0
        self.failure = None
        self._lock = Lock()

    def invoke(self, state):
        with self._lock:
            self.calls.append(state)
            first_call = len(self.calls) == 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if first_call:
                self.entered.set()
                if not self.release.wait(WAIT_SECONDS):
                    raise AssertionError("test did not release its first Graph invocation")
                if self.failure is not None:
                    raise self.failure
            return {"route": "both", "final_answer": ANSWER}
        finally:
            with self._lock:
                self.active -= 1
            if first_call:
                self.finished.set()




def assert_error(response, status, code, message):
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/json"
    error = ErrorResponse.model_validate_json(response.content)
    assert response.json() == {
        "request_id": response.headers["x-request-id"],
        "status": "failed",
        "error_code": code,
        "message": message,
    }
    assert error.request_id.version == 4
    return error.request_id
