from contextlib import ExitStack

from openai import DefaultHttpxClient, OpenAI


def create_llm_client(
    base_url: str = "http://localhost:11434/v1",
    api_key: str = "ollama",
    *,
    timeout: float = 600.0,
    max_retries: int = 2,
    trust_env: bool = True,
) -> OpenAI:
    """기본적으로 로컬 Ollama의 OpenAI 호환 엔드포인트를 사용하는 Client를 만든다."""
    with ExitStack() as stack:
        http_client = None
        if not trust_env:
            http_client = DefaultHttpxClient(trust_env=False)
            stack.callback(http_client.close)

        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
        )
        # The SDK owns the transport after successful construction.
        stack.pop_all()
        return client
