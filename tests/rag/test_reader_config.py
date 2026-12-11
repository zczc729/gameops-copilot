
"""RAG Reader 연결 설정 단위 테스트."""

import pytest

from sqlalchemy.engine import URL

from src.rag import reader_config


@pytest.fixture
def rag_env(monkeypatch, tmp_path):
    """실제 .env와 분리된 RAG Reader 테스트 환경을 구성한다."""

    monkeypatch.setattr(
        reader_config,
        "ENV_PATH",
        tmp_path / ".env",
    )

    settings = {
        "RAG_READER_HOST": "127.0.0.1",
        "RAG_READER_PORT": "5432",
        "RAG_READER_DB": "gameops",
        "RAG_READER_USER": "gameops_rag_reader",
        "RAG_READER_PASSWORD": "test-password",
    }

    for key, value in settings.items():
        monkeypatch.setenv(key, value)


def test_build_rag_reader_url(rag_env, monkeypatch):
    """URL 필드·특수문자 비밀번호 보존과 문자열 표현의 비밀번호 숨김을 검증한다."""

    # URL 문자열에서 특별한 의미를 갖는 문자를 포함한 비밀번호
    password = "test@password:/#123"
    monkeypatch.setenv("RAG_READER_PASSWORD", password)

    result = reader_config.build_rag_reader_url()

    assert isinstance(result, URL)
    assert result.drivername == "postgresql+psycopg"
    assert result.username == "gameops_rag_reader"
    assert result.password == password
    assert result.host == "127.0.0.1"
    assert result.port == 5432
    assert result.database == "gameops"

    assert password not in str(result)


@pytest.mark.parametrize(
    "key",
    [
        "RAG_READER_HOST",
        "RAG_READER_PORT",
        "RAG_READER_DB",
        "RAG_READER_USER",
        "RAG_READER_PASSWORD",
    ],
)
def test_build_rag_reader_url_missing_required(
    rag_env, monkeypatch, key
):
    """필수 환경변수가 누락되면 ValueError가 발생하는지 검증한다."""

    monkeypatch.delenv(key)

    with pytest.raises(ValueError, match=key):
        reader_config.build_rag_reader_url()


@pytest.mark.parametrize(
    "key,invalid_value",
    [
        ("RAG_READER_HOST", "0.0.0.0"),
        ("RAG_READER_HOST", "example.com"),
        ("RAG_READER_DB", "postgres"),
        ("RAG_READER_USER", "gameops_admin"),
        ("RAG_READER_USER", "gameops_sql_reader"),
        ("RAG_READER_PORT", "abc"),
        ("RAG_READER_PORT", "0"),
        ("RAG_READER_PORT", "65536"),
    ],
)
def test_build_rag_reader_url_invalid_settings(
    rag_env, monkeypatch, key, invalid_value
):
    """허용되지 않은 연결 설정을 거부하는지 검증한다."""

    monkeypatch.setenv(key, invalid_value)

    with pytest.raises(ValueError):
        reader_config.build_rag_reader_url()


@pytest.mark.parametrize(
    "key",
    [
        "RAG_READER_HOST",
        "RAG_READER_PORT",
        "RAG_READER_DB",
        "RAG_READER_USER",
        "RAG_READER_PASSWORD",
    ],
)
def test_build_rag_reader_url_blank_settings(
    rag_env, monkeypatch, key
):
    """공백만 포함한 필수 환경변수를 거부하는지 검증한다."""

    monkeypatch.setenv(key, "   ")

    with pytest.raises(ValueError, match=key):
        reader_config.build_rag_reader_url()


def test_build_rag_reader_url_os_env_precedence(
    rag_env, monkeypatch, tmp_path
):
    """OS 환경변수가 .env 파일보다 우선하는지 검증한다."""

    env_path = tmp_path / ".env"

    env_path.write_text(
        "RAG_READER_HOST=example.com\n"
        "RAG_READER_USER=gameops_admin\n",
        encoding="utf-8",
    )

    result = reader_config.build_rag_reader_url()

    assert result.host == "127.0.0.1"
    assert result.username == "gameops_rag_reader"
