from unittest.mock import MagicMock

from src.rag import reader_engine


def test_create_rag_reader_engine(monkeypatch):
    fake_url = MagicMock()
    fake_engine = MagicMock()

    mock_build_url = MagicMock(return_value=fake_url)

    monkeypatch.setattr(
        reader_engine,
        "build_rag_reader_url",
        mock_build_url,
    )

    mock_create_engine = MagicMock(return_value=fake_engine)
    monkeypatch.setattr(
        reader_engine,
        "create_engine",
        mock_create_engine,
    )

    result = reader_engine.create_rag_reader_engine()

    assert result is fake_engine

    mock_build_url.assert_called_once_with()
    mock_create_engine.assert_called_once_with(
        fake_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=3,
        pool_pre_ping=True,
        echo=False,
        hide_parameters=True,
    )