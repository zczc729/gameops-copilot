from datetime import datetime
from unittest.mock import MagicMock

import pytest

from src.repositories import master_data_repository
from src.models.character_models import CharacterConfig
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id,
    fetch_required_exp_by_level,
)


def test_fetch_required_exp_by_level_returns_level_exp_mapping(
    monkeypatch,
):

    rows = [
        {"account_level": 1, "required_total_exp": 0},
        {"account_level": 2, "required_total_exp": 100},
        {"account_level": 3, "required_total_exp": 400},
    ]

    mock_result = MagicMock()
    mock_result.mappings.return_value.all.return_value = rows

    mock_connection = MagicMock()
    mock_connection.execute.return_value = mock_result

    mock_engine = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_connection

    monkeypatch.setattr(
        master_data_repository,
        "engine",
        mock_engine,
    )

    result = fetch_required_exp_by_level()

    assert result == {
        1: 0,
        2: 100,
        3: 400,
    }


def test_fetch_required_exp_by_level_raises_when_master_data_is_empty(
    monkeypatch
):
    mock_result = MagicMock()
    mock_result.mappings.return_value.all.return_value = []

    mock_connection = MagicMock()
    mock_connection.execute.return_value = mock_result

    mock_engine = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_connection

    monkeypatch.setattr(
        master_data_repository,
        "engine",
        mock_engine,
    )

    with pytest.raises(
        ValueError,
        match="account_levels master data is empty",
    ):
        fetch_required_exp_by_level()





def test_fetch_character_configs_by_id_returns_character_configs(
    monkeypatch,
):
    rows = [
        {
            "character_id": 1,
            "character_code": "ARON",
            "name": "아론",
            "rarity": 3,
            "role": "attack",
            "released_at": datetime(2026, 1, 10),
            "is_pickup": False,
            "is_active": True,
        },
        {
            "character_id": 2,
            "character_code": "BRAM",
            "name": "브람",
            "rarity": 4,
            "role": "defense",
            "released_at": datetime(2026, 1, 10),
            "is_pickup": False,
            "is_active": True,
        },
    ]

    result = MagicMock()
    result.mappings.return_value.all.return_value = rows

    connection = MagicMock()
    connection.execute.return_value = result

    mock_engine = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = connection

    monkeypatch.setattr(
        master_data_repository,
        "engine",
        mock_engine,
    )

    characters = fetch_character_configs_by_id()

    assert characters == {
        1: CharacterConfig(
            character_id=1,
            character_code="ARON",
            name="아론",
            rarity=3,
            role="attack",
            released_at=datetime(2026, 1, 10),
            is_pickup=False,
            is_active=True,
        ),
        2: CharacterConfig(
            character_id=2,
            character_code="BRAM",
            name="브람",
            rarity=4,
            role="defense",
            released_at=datetime(2026, 1, 10),
            is_pickup=False,
            is_active=True,
        ),
    }

    connection.execute.assert_called_once()


def test_fetch_character_configs_by_id_raises_when_master_data_is_empty(
    monkeypatch,
):
    result = MagicMock()
    result.mappings.return_value.all.return_value = []

    connection = MagicMock()
    connection.execute.return_value = result

    mock_engine = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = connection

    monkeypatch.setattr(
        master_data_repository,
        "engine",
        mock_engine,
    )

    with pytest.raises(
        ValueError,
        match="characters master data is empty",
    ):
        fetch_character_configs_by_id()

    connection.execute.assert_called_once()
