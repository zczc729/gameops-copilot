"""현재 전투력과 원본 payer_profile 조회, 누락 오류 및 외부 Connection 계약을 검증한다."""

from sqlalchemy import text

from src.database import engine

from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoResultFound

from src.db_tables import user_profiles
from src.repositories.user_repository import (
    fetch_user_current_power,
    fetch_user_payer_profile_with_connection,
)


def test_fetch_user_current_power_returns_current_power(postgres_sample):
    with engine.connect() as connection:
        user = connection.execute(text("""
                SELECT
                    user_id,
                    current_power
                FROM ops.users
                ORDER BY user_id
                LIMIT 1
                """)).mappings().one()

        result = fetch_user_current_power(
            connection=connection,
            user_id=user["user_id"],
        )

        assert result == user["current_power"]


@pytest.mark.parametrize(
    "payer_profile",
    ["non_payer", "low", "middle", "high"],
)
def test_fetch_user_payer_profile_with_connection(payer_profile):
    connection = Mock(spec=Connection)
    connection.execute.return_value.scalar_one.return_value = payer_profile

    result = fetch_user_payer_profile_with_connection(
        connection=connection,
        user_id=42,
    )

    assert result == payer_profile
    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]

    assert list(query.selected_columns)[0] is user_profiles.c.payer_profile
    assert query.compile().params == {"user_id_1": 42}

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_user_payer_profile_with_connection_raises_when_missing():
    connection = Mock(spec=Connection)
    connection.execute.return_value.scalar_one.side_effect = NoResultFound()

    with pytest.raises(NoResultFound):
        fetch_user_payer_profile_with_connection(
            connection=connection,
            user_id=999,
        )

    connection.execute.assert_called_once()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
