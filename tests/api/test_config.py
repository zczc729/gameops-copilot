import math

import pytest

from src.api import config


API_VARIABLES = (
    "GAMEOPS_OLLAMA_SERVER_URL",
    "GAMEOPS_LLM_TIMEOUT",
    "GAMEOPS_LLM_MAX_RETRIES",
    "GAMEOPS_MAX_CONCURRENT_REQUESTS",
)


@pytest.fixture
def isolated_settings_environment(monkeypatch):
    # Keep the real project .env out of all settings tests.
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    for key in API_VARIABLES:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_settings_defaults(isolated_settings_environment):
    settings = config.load_api_settings()
    assert settings.ollama_base_url == "http://127.0.0.1:11435"
    assert settings.openai_base_url == "http://127.0.0.1:11435/v1"
    assert settings.llm_timeout == 120.0
    assert settings.llm_max_retries == 0
    assert settings.max_concurrent_requests == 1


def test_api_environment_overrides_defaults(isolated_settings_environment):
    values = ("https://ollama.example:65535/", "1.25", "0", "1")
    for key, value in zip(API_VARIABLES, values, strict=True):
        isolated_settings_environment.setenv(key, value)
    assert config.load_api_settings() == config.APISettings(values[0], 1.25, 0, 1)


def test_evaluation_environment_is_independent(isolated_settings_environment):
    isolated_settings_environment.setenv("GAMEOPS_OLLAMA_BASE_URL", "https://eval.example:11434/v1")
    isolated_settings_environment.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    assert config.load_api_settings().openai_base_url == "http://127.0.0.1:11435/v1"


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ("http://localhost", "http://localhost/v1"),
        ("https://ollama.example/", "https://ollama.example/v1"),
        ("http://[::1]:1", "http://[::1]:1/v1"),
        ("https://OLLAMA_DEV.example./", "https://OLLAMA_DEV.example./v1"),
        ("https://올라마.example", "https://올라마.example/v1"),
        ("http://[fe80::1%25en0]:11435/", "http://[fe80::1%25en0]:11435/v1"),
    ],
)
def test_openai_url_is_built_from_server_origin(server, expected):
    assert config.APISettings(ollama_base_url=server).openai_base_url == expected


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("ftp://localhost", id="unsupported-scheme"),
        pytest.param("//localhost", id="missing-scheme"),
        pytest.param("http://", id="missing-host"),
        pytest.param("http://:11435", id="port-without-host"),
        pytest.param("http://[invalid]", id="malformed-ipv6"),
        pytest.param("http://bad host", id="host-with-space"),
        pytest.param(" http://localhost", id="leading-space"),
        pytest.param("http://local\thost", id="embedded-tab"),
        pytest.param("http://localhost\n", id="trailing-newline"),
        pytest.param("http://local\x7fhost", id="host-control-character"),
        pytest.param("http://bad%20host", id="escaped-invalid-host"),
        pytest.param("http://localhost\\internal", id="backslash-in-authority"),
        pytest.param("http://[::1]suffix:11435", id="text-after-ipv6-bracket"),
        pytest.param("http://[::1]:", id="empty-ipv6-port"),
        pytest.param("http://localhost:", id="empty-port"),
        pytest.param("http://localhost:abc", id="nonnumeric-port"),
        pytest.param("http://localhost:0", id="zero-port"),
        pytest.param("http://localhost:-1", id="negative-port"),
        pytest.param("https://localhost:65536", id="out-of-range-port"),
        pytest.param("http://localhost/v1", id="api-path"),
        pytest.param("http://localhost/api/chat", id="native-path"),
        pytest.param("http://localhost/?mode=test", id="query"),
        pytest.param("http://localhost/?", id="empty-query"),
        pytest.param("http://localhost/#api", id="fragment"),
        pytest.param("http://localhost/#", id="empty-fragment"),
        pytest.param("http://user:fixture@localhost", id="user-and-password"),
        pytest.param("http://user@localhost", id="username-only"),
        pytest.param("http://@localhost", id="empty-userinfo"),
    ],
)
def test_invalid_ollama_origin_is_rejected(url):
    with pytest.raises(ValueError):
        config.APISettings(ollama_base_url=url)


@pytest.mark.parametrize("value", [0.0, -0.5, math.inf, -math.inf, math.nan])
def test_timeout_must_be_positive_and_finite(value):
    with pytest.raises(ValueError, match="finite and positive"):
        config.APISettings(llm_timeout=value)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("llm_max_retries", 1, "LLM max retries must be 0"),
        ("llm_max_retries", -1, "LLM max retries must be 0"),
        ("max_concurrent_requests", 0, "Max concurrent requests must be 1"),
        ("max_concurrent_requests", 2, "Max concurrent requests must be 1"),
    ],
)
def test_single_execution_and_zero_sdk_retries_are_enforced(field, value, message):
    with pytest.raises(ValueError, match=message):
        config.APISettings(**{field: value})


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("GAMEOPS_LLM_TIMEOUT", "NaN"),
        ("GAMEOPS_LLM_TIMEOUT", "not-a-number"),
        ("GAMEOPS_LLM_MAX_RETRIES", "1"),
        ("GAMEOPS_MAX_CONCURRENT_REQUESTS", "2"),
    ],
)
def test_invalid_environment_values_fail_during_load(isolated_settings_environment, key, value):
    isolated_settings_environment.setenv(key, value)
    with pytest.raises(ValueError):
        config.load_api_settings()
