from unittest.mock import Mock

import httpx
import httpx2
import pytest

from src.agent import llm_client


@pytest.fixture
def proxy_environment(monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    monkeypatch.setenv("NO_PROXY", "bypass.invalid")


@pytest.mark.parametrize("origin", ["http://ollama.invalid", "https://ollama.invalid"])
def test_explicit_api_policy_uses_direct_transports(proxy_environment, origin):
    with (
        llm_client.create_llm_client(base_url=f"{origin}/v1", trust_env=False, max_retries=0) as sdk,
        httpx.Client(base_url=origin, trust_env=False) as native,
    ):
        sdk_http = sdk._client
        assert sdk_http.trust_env is native.trust_env is False
        assert sdk_http._transport_for_url(httpx2.URL(origin)) is sdk_http._transport
        assert native._transport_for_url(httpx.URL(origin)) is native._transport
        assert sdk_http.follow_redirects is True
        assert sdk.max_retries == 0
    assert sdk_http.is_closed and native.is_closed


def test_existing_callers_keep_sdk_default_proxy_and_no_proxy_behavior(proxy_environment):
    with llm_client.create_llm_client() as sdk:
        sdk_http = sdk._client
        assert sdk_http.trust_env is True
        assert sdk.max_retries == 2
        assert sdk_http._transport_for_url(httpx2.URL("http://ollama.invalid")) is not sdk_http._transport
        assert sdk_http._transport_for_url(httpx2.URL("http://bypass.invalid")) is sdk_http._transport


def test_factory_closes_custom_transport_if_sdk_constructor_fails(monkeypatch):
    transport = Mock(spec=["close"])
    failure = RuntimeError("synthetic SDK constructor failure")
    create_transport = Mock(return_value=transport)
    monkeypatch.setattr(llm_client, "DefaultHttpxClient", create_transport)
    monkeypatch.setattr(llm_client, "OpenAI", Mock(side_effect=failure))

    with pytest.raises(RuntimeError) as caught:
        llm_client.create_llm_client(trust_env=False)
    assert caught.value is failure
    create_transport.assert_called_once_with(trust_env=False)
    transport.close.assert_called_once_with()
