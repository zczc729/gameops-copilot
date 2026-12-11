import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, call, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GROWTH_RESOURCE_COSTS
from src.generators import stage_attempt_generator
from src.models.character_models import CharacterConfig
from src.models.payment_models import PreparedPaymentRecord
from src.models.stage_attempt_models import (
    SavedStageSessionRecords,
    StagePaymentGrant,
    StageSessionGenerationResult,
)
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id,
    fetch_required_exp_by_level,
    fetch_stage_configs_by_id,
)
from src.repositories.resource_repository import insert_initial_resource_transactions
from src.repositories.user_character_repository import (
    insert_initial_user_character_records,
)
from src.services import stage_attempt_service
from src.services.stage_attempt_service import (
    generate_and_save_stage_session,
    generate_and_save_stage_session_with_connection,
    save_stage_attempts_with_party,
    save_stage_growth_retry_records,
    save_stage_reward_transactions,
    save_stage_stamina_cost_transactions,
)


def test_save_stage_attempts_with_party_rejects_mismatched_attempt_and_snapshot_counts():
    connection = Mock(spec=Connection)

    stage_attempt_records = [
        {"session_id": 10},
        {"session_id": 10},
    ]
    party_power_snapshots = [
        {1: 100, 2: 200, 3: 300},
    ]

    with patch(
        "src.services.stage_attempt_service.insert_stage_attempt_records"
    ) as mock_insert_stage_attempt_records:
        with pytest.raises(
            ValueError,
            match="stage attempt records and party power snapshots must have the same length",
        ):
            save_stage_attempts_with_party(
                connection=connection,
                stage_attempt_records=stage_attempt_records,
                party_character_ids=[1, 2, 3],
                party_power_snapshots=party_power_snapshots,
                user_character_id_by_character_id={
                    1: 101,
                    2: 102,
                    3: 103,
                },
            )

    mock_insert_stage_attempt_records.assert_not_called()


def test_save_stage_attempts_with_party_rejects_mismatched_inserted_attempt_count():
    connection = Mock(spec=Connection)

    stage_attempt_records = [
        {"session_id": 10},
        {"session_id": 10},
    ]
    party_power_snapshots = [
        {1: 100, 2: 200, 3: 300},
        {1: 110, 2: 210, 3: 310},
    ]

    with patch(
        "src.services.stage_attempt_service.insert_stage_attempt_records",
        return_value=[1001],
    ), patch(
        "src.services.stage_attempt_service.build_stage_party_member_records"
    ) as mock_build_stage_party_member_records, patch(
        "src.services.stage_attempt_service.insert_stage_party_member_records"
    ) as mock_insert_stage_party_member_records:
        with pytest.raises(
            ValueError,
            match="inserted stage attempt count does not match stage attempt record count",
        ):
            save_stage_attempts_with_party(
                connection=connection,
                stage_attempt_records=stage_attempt_records,
                party_character_ids=[1, 2, 3],
                party_power_snapshots=party_power_snapshots,
                user_character_id_by_character_id={
                    1: 101,
                    2: 102,
                    3: 103,
                },
            )

    mock_build_stage_party_member_records.assert_not_called()
    mock_insert_stage_party_member_records.assert_not_called()


def test_save_stage_attempts_with_party_saves_attempts_and_party_members():
    connection = Mock(spec=Connection)

    stage_attempt_records = [
        {
            "session_id": 10,
            "stage_id": 1,
        },
        {
            "session_id": 10,
            "stage_id": 2,
        },
    ]

    party_character_ids = [1, 2, 3]

    party_power_snapshots = [
        {
            1: 100,
            2: 200,
            3: 300,
        },
        {
            1: 110,
            2: 210,
            3: 310,
        },
    ]

    user_character_id_by_character_id = {
        1: 101,
        2: 102,
        3: 103,
    }

    stage_attempt_ids = [1001, 1002]

    first_party_records = [
        {"stage_attempt_id": 1001, "slot_number": 1},
        {"stage_attempt_id": 1001, "slot_number": 2},
        {"stage_attempt_id": 1001, "slot_number": 3},
    ]

    second_party_records = [
        {"stage_attempt_id": 1002, "slot_number": 1},
        {"stage_attempt_id": 1002, "slot_number": 2},
        {"stage_attempt_id": 1002, "slot_number": 3},
    ]

    with patch(
        "src.services.stage_attempt_service.insert_stage_attempt_records",
        return_value=stage_attempt_ids,
    ) as mock_insert_stage_attempt_records, patch(
        "src.services.stage_attempt_service.build_stage_party_member_records",
        side_effect=[
            first_party_records,
            second_party_records,
        ],
    ) as mock_build_stage_party_member_records, patch(
        "src.services.stage_attempt_service.insert_stage_party_member_records"
    ) as mock_insert_stage_party_member_records:
        result = save_stage_attempts_with_party(
            connection=connection,
            stage_attempt_records=stage_attempt_records,
            party_character_ids=party_character_ids,
            party_power_snapshots=party_power_snapshots,
            user_character_id_by_character_id=user_character_id_by_character_id,
        )

    mock_insert_stage_attempt_records.assert_called_once_with(
        connection=connection,
        stage_attempt_records=stage_attempt_records,
        session_ids=[10, 10],
    )

    mock_build_stage_party_member_records.assert_has_calls(
        [
            call(
                stage_attempt_id=1001,
                party_character_ids=party_character_ids,
                user_character_id_by_character_id=user_character_id_by_character_id,
                power_snapshot_by_character_id=party_power_snapshots[0],
            ),
            call(
                stage_attempt_id=1002,
                party_character_ids=party_character_ids,
                user_character_id_by_character_id=user_character_id_by_character_id,
                power_snapshot_by_character_id=party_power_snapshots[1],
            ),
        ]
    )

    mock_insert_stage_party_member_records.assert_called_once_with(
        connection=connection,
        party_member_records=[
            *first_party_records,
            *second_party_records,
        ],
    )

    assert result == stage_attempt_ids


def test_save_stage_reward_transactions_maps_attempt_indexes_and_returns_transaction_ids():
    connection = Mock(spec=Connection)

    occurred_at_1 = datetime(
        2026,
        9,
        30,
        14,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )
    occurred_at_2 = datetime(
        2026,
        9,
        30,
        14,
        5,
        tzinfo=timezone(timedelta(hours=9)),
    )

    stage_attempt_ids = [100, 101, 102]

    stage_reward_records = [
        {
            "attempt_index": 0,
            "reward_gold": 100,
            "reward_growth_material": 5,
            "occurred_at": occurred_at_1,
        },
        {
            "attempt_index": 2,
            "reward_gold": 120,
            "reward_growth_material": 7,
            "occurred_at": occurred_at_2,
        },
    ]

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_reward_resource_transactions"
    ) as insert_reward:
        insert_reward.side_effect = [
            [1000, 1001],
            [1002, 1003],
        ]

        result = save_stage_reward_transactions(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_ids=stage_attempt_ids,
            stage_reward_records=stage_reward_records,
        )

    assert result == [1000, 1001, 1002, 1003]

    assert insert_reward.call_args_list == [
        call(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_id=100,
            reward_gold=100,
            reward_growth_material=5,
            occurred_at=occurred_at_1,
        ),
        call(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_id=102,
            reward_gold=120,
            reward_growth_material=7,
            occurred_at=occurred_at_2,
        ),
    ]


@pytest.mark.parametrize(
    "attempt_index",
    [
        -1,
        2,
    ],
)
def test_save_stage_reward_transactions_rejects_out_of_range_attempt_index(
    attempt_index,
):
    connection = Mock(spec=Connection)

    stage_reward_records = [
        {
            "attempt_index": attempt_index,
            "reward_gold": 100,
            "reward_growth_material": 5,
            "occurred_at": datetime(
                2026,
                9,
                30,
                14,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            ),
        }
    ]

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_reward_resource_transactions"
    ) as insert_reward:
        with pytest.raises(
            ValueError,
            match="attempt_index out of range",
        ):
            save_stage_reward_transactions(
                connection=connection,
                user_id=10,
                session_id=20,
                stage_attempt_ids=[100, 101],
                stage_reward_records=stage_reward_records,
            )

        insert_reward.assert_not_called()


def test_save_stage_reward_transactions_rejects_duplicate_attempt_index_before_insert():
    connection = Mock(spec=Connection)

    occurred_at = datetime(
        2026,
        9,
        30,
        14,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    stage_reward_records = [
        {
            "attempt_index": 1,
            "reward_gold": 100,
            "reward_growth_material": 5,
            "occurred_at": occurred_at,
        },
        {
            "attempt_index": 1,
            "reward_gold": 120,
            "reward_growth_material": 7,
            "occurred_at": occurred_at,
        },
    ]

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_reward_resource_transactions"
    ) as insert_reward:
        with pytest.raises(
            ValueError,
            match="duplicate stage reward attempt_index",
        ):
            save_stage_reward_transactions(
                connection=connection,
                user_id=10,
                session_id=20,
                stage_attempt_ids=[100, 101, 102],
                stage_reward_records=stage_reward_records,
            )

        insert_reward.assert_not_called()


def test_save_stage_reward_transactions_returns_empty_when_no_reward_records():
    connection = Mock(spec=Connection)

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_reward_resource_transactions"
    ) as insert_reward:
        result = save_stage_reward_transactions(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_ids=[100, 101, 102],
            stage_reward_records=[],
        )

        assert result == []
        insert_reward.assert_not_called()


def test_save_stage_stamina_cost_transactions_saves_only_positive_stamina_costs():
    connection = Mock(spec=Connection)

    attempted_at_1 = datetime(
        2026,
        9,
        30,
        14,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )
    attempted_at_2 = datetime(
        2026,
        9,
        30,
        14,
        5,
        tzinfo=timezone(timedelta(hours=9)),
    )
    attempted_at_3 = datetime(
        2026,
        9,
        30,
        14,
        10,
        tzinfo=timezone(timedelta(hours=9)),
    )

    stage_attempt_ids = [100, 101, 102]

    stage_attempt_records = [
        {
            "session_id": 20,
            "stamina_spent": 0,
            "attempted_at": attempted_at_1,
        },
        {
            "session_id": 20,
            "stamina_spent": 20,
            "attempted_at": attempted_at_2,
        },
        {
            "session_id": 20,
            "stamina_spent": 20,
            "attempted_at": attempted_at_3,
        },
    ]

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_stamina_cost_resource_transaction"
    ) as insert_stamina_cost:
        insert_stamina_cost.side_effect = [1000, 1001]

        result = save_stage_stamina_cost_transactions(
            connection=connection,
            user_id=10,
            stage_attempt_ids=stage_attempt_ids,
            stage_attempt_records=stage_attempt_records,
        )

    assert result == [1000, 1001]

    assert insert_stamina_cost.call_args_list == [
        call(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_id=101,
            stamina_spent=20,
            occurred_at=attempted_at_2,
        ),
        call(
            connection=connection,
            user_id=10,
            session_id=20,
            stage_attempt_id=102,
            stamina_spent=20,
            occurred_at=attempted_at_3,
        ),
    ]


def test_save_stage_stamina_cost_transactions_returns_empty_when_all_costs_are_zero():
    connection = Mock(spec=Connection)

    attempted_at = datetime(
        2026,
        9,
        30,
        14,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )

    stage_attempt_records = [
        {
            "session_id": 20,
            "stamina_spent": 0,
            "attempted_at": attempted_at,
        },
        {
            "session_id": 20,
            "stamina_spent": 0,
            "attempted_at": attempted_at,
        },
    ]

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_stamina_cost_resource_transaction"
    ) as insert_stamina_cost:
        result = save_stage_stamina_cost_transactions(
            connection=connection,
            user_id=10,
            stage_attempt_ids=[100, 101],
            stage_attempt_records=stage_attempt_records,
        )

        assert result == []
        insert_stamina_cost.assert_not_called()


def test_save_stage_stamina_cost_transactions_rejects_length_mismatch():
    connection = Mock(spec=Connection)

    stage_attempt_records = [
        {
            "session_id": 20,
            "stamina_spent": 20,
            "attempted_at": datetime(
                2026,
                9,
                30,
                14,
                0,
                tzinfo=timezone(timedelta(hours=9)),
            ),
        }
    ]

    with patch(
        "src.services.stage_attempt_service."
        "insert_stage_stamina_cost_resource_transaction"
    ) as insert_stamina_cost:
        with pytest.raises(
            ValueError,
            match="stage_attempt_ids and stage_attempt_records must have the same length",
        ):
            save_stage_stamina_cost_transactions(
                connection=connection,
                user_id=10,
                stage_attempt_ids=[100, 101],
                stage_attempt_records=stage_attempt_records,
            )

        insert_stamina_cost.assert_not_called()


@pytest.mark.parametrize("growth_type", ["character_level", "equipment_upgrade", "skill_upgrade", "rarity_upgrade"])
def test_save_stage_growth_retry_records_saves_general_growth_record(growth_type):
    connection = Mock(spec=Connection)
    occurred_at = datetime(
        2026,
        9,
        30,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )
    growth_retry_records = [
        {
            "character_id": 1,
            "growth_type": growth_type,
            "gold_cost": 1000,
            "growth_material_cost": 30,
            "power_delta": 50,
            "occurred_at": occurred_at,
        }
    ]

    with patch(
        "src.services.stage_attempt_service.insert_growth_event",
        return_value=1001,
    ) as insert_growth_event, patch(
        "src.services.stage_attempt_service."
        "insert_growth_cost_resource_transactions"
    ) as insert_growth_cost:
        result = save_stage_growth_retry_records(
            connection=connection,
            user_id=10,
            session_id=20,
            growth_retry_records=growth_retry_records,
            user_character_id_by_character_id={1: 101},
        )

    assert result == [1001]
    connection.execute.assert_not_called()
    insert_growth_event.assert_called_once_with(
        connection=connection,
        user_id=10,
        user_character_id=101,
        session_id=20,
        growth_type=growth_type,
        power_delta=50,
        occurred_at=occurred_at,
    )

    insert_growth_cost.assert_called_once_with(
        connection=connection,
        user_id=10,
        session_id=20,
        growth_event_id=1001,
        gold_cost=1000,
        growth_material_cost=30,
        occurred_at=occurred_at,
    )

    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_save_stage_growth_retry_records_saves_general_records_in_input_order():
    connection = Mock(spec=Connection)
    occurred_at_1 = datetime(
        2026,
        9,
        30,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )
    occurred_at_2 = datetime(
        2026,
        9,
        30,
        19,
        5,
        tzinfo=timezone(timedelta(hours=9)),
    )
    growth_retry_records = [
        {
            "character_id": 1,
            "growth_type": "character_level",
            "gold_cost": 1000,
            "growth_material_cost": 30,
            "power_delta": 50,
            "occurred_at": occurred_at_1,
        },
        {
            "character_id": 2,
            "growth_type": "skill_upgrade",
            "gold_cost": 1200,
            "growth_material_cost": 50,
            "power_delta": 70,
            "occurred_at": occurred_at_2,
        },
    ]

    with patch(
        "src.services.stage_attempt_service.insert_growth_event",
        side_effect=[1001, 1002],
    ) as insert_growth_event, patch(
        "src.services.stage_attempt_service."
        "insert_growth_cost_resource_transactions"
    ) as insert_growth_cost:
        result = save_stage_growth_retry_records(
            connection=connection,
            user_id=10,
            session_id=20,
            growth_retry_records=growth_retry_records,
            user_character_id_by_character_id={1: 101, 2: 102},
        )

    assert result == [1001, 1002]
    connection.execute.assert_not_called()
    assert insert_growth_event.call_args_list == [
        call(
            connection=connection,
            user_id=10,
            user_character_id=101,
            session_id=20,
            growth_type="character_level",
            power_delta=50,
            occurred_at=occurred_at_1,
        ),
        call(
            connection=connection,
            user_id=10,
            user_character_id=102,
            session_id=20,
            growth_type="skill_upgrade",
            power_delta=70,
            occurred_at=occurred_at_2,
        ),
    ]

    assert insert_growth_cost.call_args_list == [
        call(connection=connection, user_id=10, session_id=20,
             growth_event_id=1001, gold_cost=1000, growth_material_cost=30,
             occurred_at=occurred_at_1),
        call(connection=connection, user_id=10, session_id=20,
             growth_event_id=1002, gold_cost=1200, growth_material_cost=50,
             occurred_at=occurred_at_2),
    ]

    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("gold, material", [(0, 0), (1, 0), (0, 1)])
def test_save_stage_growth_retry_records_rejects_breakthrough_before_writes(gold, material):
    connection = Mock(spec=Connection)
    record = {
        "character_id": 1, "growth_type": "breakthrough", "power_delta": 250,
        "gold_cost": gold, "growth_material_cost": material,
        "breakthrough_level_before": 2, "breakthrough_level_after": 3,
        "occurred_at": datetime(2026, 9, 30, 19, tzinfo=timezone.utc),
    }
    with patch("src.services.stage_attempt_service.insert_growth_event") as insert_event, patch(
        "src.services.stage_attempt_service.insert_growth_cost_resource_transactions"
    ) as insert_cost:
        with pytest.raises(ValueError, match="unsupported stage growth_type: breakthrough"):
            save_stage_growth_retry_records(
                connection=connection, user_id=10, session_id=20,
                growth_retry_records=[record], user_character_id_by_character_id={1: 101},
            )
    insert_event.assert_not_called()
    insert_cost.assert_not_called()
    connection.execute.assert_not_called()


def test_save_stage_growth_retry_records_saves_mixed_records_in_input_order():
    connection = Mock(spec=Connection)
    occurred_at_1 = datetime(
        2026,
        9,
        30,
        19,
        0,
        tzinfo=timezone(timedelta(hours=9)),
    )
    occurred_at_2 = datetime(
        2026,
        9,
        30,
        19,
        5,
        tzinfo=timezone(timedelta(hours=9)),
    )
    growth_retry_records = [
        {
            "character_id": 1,
            "growth_type": "equipment_upgrade",
            "gold_cost": 1500,
            "growth_material_cost": 40,
            "power_delta": 50,
            "occurred_at": occurred_at_1,
        },
        {
            "character_id": 2,
            "growth_type": "rarity_upgrade",
            "gold_cost": 5000,
            "growth_material_cost": 180,
            "power_delta": 200,
            "occurred_at": occurred_at_2,
        },
    ]
    writes = Mock()

    with patch(
        "src.services.stage_attempt_service.insert_growth_event",
        side_effect=[1001, 1002],
    ) as insert_growth_event, patch(
        "src.services.stage_attempt_service."
        "insert_growth_cost_resource_transactions"
    ) as insert_growth_cost:
        writes.attach_mock(insert_growth_event, "insert_growth_event")
        writes.attach_mock(insert_growth_cost, "insert_growth_cost")

        result = save_stage_growth_retry_records(
            connection=connection,
            user_id=10,
            session_id=20,
            growth_retry_records=growth_retry_records,
            user_character_id_by_character_id={1: 101, 2: 102},
        )

    assert result == [1001, 1002]
    assert writes.mock_calls == [
        call.insert_growth_event(
            connection=connection,
            user_id=10,
            user_character_id=101,
            session_id=20,
            growth_type="equipment_upgrade",
            power_delta=50,
            occurred_at=occurred_at_1,
        ),
        call.insert_growth_cost(
            connection=connection,
            user_id=10,
            session_id=20,
            growth_event_id=1001,
            gold_cost=1500,
            growth_material_cost=40,
            occurred_at=occurred_at_1,
        ),
        call.insert_growth_event(
            connection=connection,
            user_id=10,
            user_character_id=102,
            session_id=20,
            growth_type="rarity_upgrade",
            power_delta=200,
            occurred_at=occurred_at_2,
        ),
        call.insert_growth_cost(
            connection=connection, user_id=10, session_id=20,
            growth_event_id=1002, gold_cost=5000, growth_material_cost=180,
            occurred_at=occurred_at_2,
        ),
    ]

    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    "growth_retry_records",
    [
        [
            {
                "character_id": 2,
                "growth_type": "character_level",
                "gold_cost": 1000,
                "growth_material_cost": 30,
                "power_delta": 50,
                "occurred_at": datetime(2026, 9, 30, 19, 0),
            }
        ],
        [
            {
                "character_id": 1,
                "growth_type": "character_level",
                "gold_cost": 1000,
                "growth_material_cost": 30,
                "power_delta": 50,
                "occurred_at": datetime(2026, 9, 30, 19, 0),
            },
            {
                "character_id": 2,
                "growth_type": "skill_upgrade",
                "gold_cost": 1200,
                "growth_material_cost": 50,
                "power_delta": 70,
                "occurred_at": datetime(2026, 9, 30, 19, 5),
            },
        ],
    ],
)
def test_save_stage_growth_retry_records_prevalidates_all_character_mappings(
    growth_retry_records,
):
    connection = Mock(spec=Connection)

    with patch(
        "src.services.stage_attempt_service.insert_growth_event"
    ) as insert_growth_event:
        with pytest.raises(
            ValueError,
            match="user_character_id not found for character_id: 2",
        ):
            save_stage_growth_retry_records(
                connection=connection,
                user_id=10,
                session_id=20,
                growth_retry_records=growth_retry_records,
                user_character_id_by_character_id={1: 101},
            )

    connection.execute.assert_not_called()
    insert_growth_event.assert_not_called()


@pytest.mark.parametrize(
    "growth_retry_records",
    [
        [
            {
                "character_id": 1,
                "growth_type": "breakthrough",
                "gold_cost": 0,
                "growth_material_cost": 0,
                "power_delta": 100,
                "breakthrough_level_before": 2,
                "breakthrough_level_after": 3,
                "occurred_at": datetime(2026, 9, 30, 19, 0),
            }
        ],
        [
            {
                "character_id": 1,
                "growth_type": "character_level",
                "gold_cost": 1000,
                "growth_material_cost": 30,
                "power_delta": 50,
                "occurred_at": datetime(2026, 9, 30, 19, 0),
            },
            {
                "character_id": 2,
                "growth_type": "breakthrough",
                "gold_cost": 0,
                "growth_material_cost": 0,
                "power_delta": 100,
                "breakthrough_level_before": 2,
                "breakthrough_level_after": 3,
                "occurred_at": datetime(2026, 9, 30, 19, 5),
            },
        ],
    ],
)
def test_save_stage_growth_retry_records_prevalidates_all_growth_types(
    growth_retry_records,
):
    connection = Mock(spec=Connection)

    with patch(
        "src.services.stage_attempt_service.insert_growth_event"
    ) as insert_growth_event:
        with pytest.raises(
            ValueError,
            match="unsupported stage growth_type: breakthrough",
        ):
            save_stage_growth_retry_records(
                connection=connection,
                user_id=10,
                session_id=20,
                growth_retry_records=growth_retry_records,
                user_character_id_by_character_id={1: 101, 2: 102},
            )

    connection.execute.assert_not_called()
    insert_growth_event.assert_not_called()


def test_save_stage_growth_retry_records_returns_empty_when_no_records():
    connection = Mock(spec=Connection)

    with patch(
        "src.services.stage_attempt_service.insert_growth_event"
    ) as insert_growth_event:
        result = save_stage_growth_retry_records(
            connection=connection,
            user_id=10,
            session_id=20,
            growth_retry_records=[],
            user_character_id_by_character_id={1: 101},
        )

    assert result == []
    connection.execute.assert_not_called()
    insert_growth_event.assert_not_called()


@pytest.mark.parametrize("invalid_costs", [(-1, 30), (1000, -1)])
def test_save_stage_growth_retry_records_prevalidates_all_cost_metadata(invalid_costs):
    connection = Mock(spec=Connection)
    records = [
        {"character_id": 1, "growth_type": "character_level", "power_delta": 50,
         "gold_cost": gold, "growth_material_cost": material,
         "occurred_at": datetime(2026, 9, 30, 19, index)}
        for index, (gold, material) in enumerate([(1000, 30), invalid_costs])
    ]
    with patch("src.services.stage_attempt_service.insert_growth_event") as insert_event:
        with pytest.raises(ValueError, match="growth costs must be greater than or equal to 0"):
            save_stage_growth_retry_records(
                connection=connection, user_id=10, session_id=20,
                growth_retry_records=records, user_character_id_by_character_id={1: 101},
            )
    insert_event.assert_not_called()
    connection.execute.assert_not_called()


def test_save_stage_growth_retry_records_persists_metadata_in_order_with_db_triggers(postgres_stage_session):
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            owner = connection.execute(text("""
                SELECT u.user_id, u.current_power, s.session_id,
                       uc.user_character_id, uc.character_id,
                       uc.power_contribution, uc.breakthrough_level
                FROM ops.users u
                JOIN ops.sessions s ON s.user_id = u.user_id
                JOIN ops.user_characters uc ON uc.user_id = u.user_id
                WHERE u.user_id = :user_id
                ORDER BY u.user_id, s.session_id, uc.user_character_id
                LIMIT 1
            """), {"user_id": postgres_stage_session["kwargs"]["user_id"]}).mappings().one()
            occurred_at = datetime(2026, 9, 30, 19, tzinfo=timezone.utc)
            # Give the rollback-only test enough balance without updating state directly.
            insert_initial_resource_transactions(
                connection=connection, user_id=owner["user_id"],
                resource_balances={"gold": 1000, "growth_material": 100},
                occurred_at=occurred_at - timedelta(minutes=1),
            )
            balances_before = dict(connection.execute(text("""
                SELECT resource_type, balance FROM ops.user_resources
                WHERE user_id = :user_id AND resource_type IN ('gold', 'growth_material')
            """), {"user_id": owner["user_id"]}).all())
            records = [
                {"character_id": owner["character_id"], "growth_type": "character_level",
                 "power_delta": 10, "gold_cost": 123, "growth_material_cost": 7,
                 "occurred_at": occurred_at},
                {"character_id": owner["character_id"], "growth_type": "equipment_upgrade",
                 "power_delta": 20, "gold_cost": 234, "growth_material_cost": 8,
                 "occurred_at": occurred_at + timedelta(minutes=1)},
                {"character_id": owner["character_id"], "growth_type": "skill_upgrade",
                 "power_delta": 30, "gold_cost": 456, "growth_material_cost": 9,
                 "occurred_at": occurred_at + timedelta(minutes=2)},
            ]
            # Persistence must use recorded costs even if generation config changes.
            with patch.dict(GROWTH_RESOURCE_COSTS, {}, clear=True):
                event_ids = save_stage_growth_retry_records(
                    connection=connection, user_id=owner["user_id"],
                    session_id=owner["session_id"], growth_retry_records=records,
                    user_character_id_by_character_id={owner["character_id"]: owner["user_character_id"]},
                )
            assert transaction.is_active
            assert len(event_ids) == 3
            events = connection.execute(text("""
                SELECT growth_event_id, growth_type, power_before, power_after,
                       user_id, user_character_id, session_id, occurred_at
                FROM ops.growth_events WHERE growth_event_id = ANY(:ids)
                ORDER BY growth_event_id
            """), {"ids": event_ids}).mappings().all()
            assert [event["growth_event_id"] for event in events] == event_ids
            assert [event["growth_type"] for event in events] == [record["growth_type"] for record in records]
            for event, record, power_gain_before in zip(events, records, [0, 10, 30]):
                assert event["user_id"] == owner["user_id"]
                assert event["user_character_id"] == owner["user_character_id"]
                assert event["session_id"] == owner["session_id"]
                assert event["occurred_at"] == record["occurred_at"]
                assert event["power_before"] == owner["current_power"] + power_gain_before
                assert event["power_after"] == event["power_before"] + record["power_delta"]
            costs = connection.execute(text("""
                SELECT user_id, session_id, resource_type, amount_delta,
                       transaction_type, reference_type, reference_id, occurred_at, balance_after
                FROM ops.resource_transactions
                WHERE reference_type = 'growth_event' AND reference_id = ANY(:ids)
                ORDER BY resource_transaction_id
            """), {"ids": event_ids}).mappings().all()
            running_balances = balances_before.copy()
            expected_costs = []
            for event_id, record in zip(event_ids, records):
                for resource_type, key in [("gold", "gold_cost"), ("growth_material", "growth_material_cost")]:
                    running_balances[resource_type] -= record[key]
                    expected_costs.append({
                        "user_id": owner["user_id"], "session_id": owner["session_id"],
                        "resource_type": resource_type, "amount_delta": -record[key],
                        "transaction_type": "growth_cost", "reference_type": "growth_event",
                        "reference_id": event_id, "occurred_at": record["occurred_at"],
                        "balance_after": running_balances[resource_type],
                    })
            assert [dict(cost) for cost in costs] == expected_costs
            updated = connection.execute(text("""
                SELECT u.current_power, uc.power_contribution, uc.breakthrough_level
                FROM ops.users u JOIN ops.user_characters uc ON uc.user_id = u.user_id
                WHERE uc.user_character_id = :id
            """), {"id": owner["user_character_id"]}).mappings().one()
            assert updated["current_power"] == owner["current_power"] + 60
            assert updated["power_contribution"] == owner["power_contribution"] + 60
            assert updated["breakthrough_level"] == owner["breakthrough_level"]
            balances_after = dict(connection.execute(text("""
                SELECT resource_type, balance FROM ops.user_resources
                WHERE user_id = :user_id AND resource_type IN ('gold', 'growth_material')
            """), {"user_id": owner["user_id"]}).all())
            assert balances_after == running_balances
        finally:
            transaction.rollback()
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.growth_events WHERE growth_event_id = ANY(:ids)
        """), {"ids": event_ids}).scalar_one() == 0


@pytest.fixture
def stage_orchestration_unit(monkeypatch):
    started_at = datetime(2026, 9, 30, 19, tzinfo=timezone.utc)
    player_state = PlayerSimulationState(
        current_stage_id=1, cleared_stage_ids=[1], attempt_counts_by_stage_id={1: 1},
        current_stamina=100, user_power=600, current_gold=2000,
        current_growth_material=100, account_exp_total=0, account_level=1,
    )
    character_state = (
        {11: 0, 22: 1, 33: 2, 44: 0},
        {11: 100, 22: 200, 33: 300, 44: 400},
        {11: 1011, 22: 1022, 33: 1033, 44: 1044},
        {key: started_at - timedelta(days=1) for key in [11, 22, 33, 44]},
    )
    party = [33, 11, 22]
    party_power = {33: 300, 11: 100, 22: 200}
    attempts = [
        {"session_id": 20, "stage_id": 1, "result": result,
         "attempted_at": started_at + timedelta(minutes=index),
         "ended_at": started_at + timedelta(minutes=index + 1),
         "stamina_spent": 20}
        for index, result in enumerate(["win", "loss", "loss", "win"])
    ]
    # Reverse reward/growth metadata to ensure persistence uses event time.
    rewards = [
        {"attempt_index": index, "reward_gold": 100, "reward_growth_material": 5,
         "occurred_at": attempts[index]["ended_at"]}
        for index in [3, 0]
    ]
    growths = [
        {"character_id": 22, "growth_type": "equipment_upgrade", "power_delta": 50,
         "gold_cost": 1500, "growth_material_cost": 40,
         "occurred_at": attempts[2]["ended_at"]},
        {"character_id": 11, "growth_type": "character_level", "power_delta": 50,
         "gold_cost": 1000, "growth_material_cost": 30,
         "occurred_at": attempts[1]["ended_at"]},
    ]
    result = StageSessionGenerationResult(
        stage_attempt_records=attempts,
        updated_player_state=replace(player_state, current_stage_id=2,
                                     account_exp_total=150, account_level=2),
        party_power_snapshots=[party_power.copy() for _ in attempts],
        growth_retry_records=growths,
        updated_power_contribution_by_character_id={11: 150, 22: 250, 33: 300},
        updated_breakthrough_level_by_character_id={11: 0, 22: 1, 33: 2, 44: 0},
        stage_reward_records=rewards,
    )
    connection = Mock(spec=Connection)
    transaction_engine = MagicMock()
    monkeypatch.setattr(stage_attempt_service, "engine", transaction_engine)
    mocks = {}
    writes = Mock()
    returns = {
        "fetch_player_simulation_state": player_state,
        "fetch_user_character_state": character_state,
        "generate_stage_session_party": (party, party_power, True),
        "generate_stage_attempts_for_session": result,
        "save_stage_attempts_with_party": [901, 907, 910, 920],
        "save_stage_stamina_cost_transactions": [],
        "save_stage_reward_transactions": [],
        "save_stage_growth_retry_records": [],
        "update_player_progress_state": None,
    }
    for name, return_value in returns.items():
        mocks[name] = Mock(return_value=return_value)
        writes.attach_mock(mocks[name], name)
        monkeypatch.setattr(stage_attempt_service, name, mocks[name])
    adena = CharacterConfig(
        character_id=9012, character_code="ADENA", name="아데나", rarity=5,
        role="attack", released_at=started_at - timedelta(days=4),
        is_pickup=True, is_active=True,
    )
    kwargs = dict(
        user_id=10, session_id=20, player_type="normal", session_started_at=started_at,
        session_ended_at=started_at + timedelta(hours=1), stage_configs_by_id={},
        required_exp_by_level={1: 0, 2: 100}, characters_by_id={9012: adena},
        interrupted_attempt_number=4, rng=random.Random(42),
    )
    return dict(kwargs=kwargs, result=result, player_state=player_state,
                character_state=character_state, party=party, party_power=party_power,
                connection=connection, engine=transaction_engine, mocks=mocks, writes=writes)


def test_generate_and_save_stage_session_with_connection_connects_state_party_and_chronological_persistence(
    stage_orchestration_unit,
):
    setup = stage_orchestration_unit
    kwargs, connection = setup["kwargs"], setup["connection"]
    mocks, result = setup["mocks"], setup["result"]
    assert generate_and_save_stage_session_with_connection(connection=connection, **kwargs) == (result, None)
    setup["engine"].begin.assert_not_called()
    setup["engine"].connect.assert_not_called()
    mocks["fetch_player_simulation_state"].assert_called_once_with(connection=connection, user_id=10)
    mocks["fetch_user_character_state"].assert_called_once_with(connection=connection, user_id=10)
    levels, power, ids, acquired = setup["character_state"]
    mocks["generate_stage_session_party"].assert_called_once_with(
        player_type="normal", owned_character_ids=list(ids),
        session_started_at=kwargs["session_started_at"],
        acquired_at_by_character_id=acquired, power_contribution_by_character_id=power,
        adena_character_id=9012, rng=kwargs["rng"],
    )
    mocks["generate_stage_attempts_for_session"].assert_called_once_with(
        session_id=20, player_type="normal", session_started_at=kwargs["session_started_at"],
        session_ended_at=kwargs["session_ended_at"], player_state=setup["player_state"],
        stage_configs_by_id=kwargs["stage_configs_by_id"],
        required_exp_by_level=kwargs["required_exp_by_level"],
        party_character_ids=setup["party"], power_contribution_by_character_id=setup["party_power"],
        breakthrough_level_by_character_id=levels, has_adena_bonus=True,
        interrupted_attempt_number=4, rng=kwargs["rng"],
        platform=None, game_version_id=None, incident_rule=None,
    )
    assert mocks["generate_stage_attempts_for_session"].call_args.kwargs["player_state"] is setup["player_state"]
    assert mocks["generate_stage_session_party"].call_args.kwargs["power_contribution_by_character_id"] is power
    generate_kwargs = mocks["generate_stage_attempts_for_session"].call_args.kwargs
    for name in ["stage_configs_by_id", "required_exp_by_level", "rng"]:
        assert generate_kwargs[name] is kwargs[name]
    assert generate_kwargs["party_character_ids"] is setup["party"]
    assert generate_kwargs["power_contribution_by_character_id"] is setup["party_power"]
    assert generate_kwargs["breakthrough_level_by_character_id"] is levels
    mocks["save_stage_attempts_with_party"].assert_called_once_with(
        connection=connection, stage_attempt_records=result.stage_attempt_records,
        party_character_ids=setup["party"], party_power_snapshots=result.party_power_snapshots,
        user_character_id_by_character_id=ids,
    )
    assert [entry[0] for entry in setup["writes"].mock_calls] == [
        "fetch_player_simulation_state", "fetch_user_character_state",
        "generate_stage_session_party", "generate_stage_attempts_for_session",
        "save_stage_attempts_with_party",
        "save_stage_stamina_cost_transactions", "save_stage_reward_transactions",
        "save_stage_stamina_cost_transactions", "save_stage_growth_retry_records",
        "save_stage_stamina_cost_transactions", "save_stage_growth_retry_records",
        "save_stage_stamina_cost_transactions", "save_stage_reward_transactions",
        "update_player_progress_state",
    ]
    actual_ids = mocks["save_stage_attempts_with_party"].return_value
    assert actual_ids == [901, 907, 910, 920]
    assert mocks["save_stage_stamina_cost_transactions"].call_args_list == [
        call(connection=connection, user_id=10, stage_attempt_ids=[attempt_id],
             stage_attempt_records=[record])
        for attempt_id, record in zip(actual_ids, result.stage_attempt_records)
    ]
    assert mocks["save_stage_reward_transactions"].call_args_list == [
        call(connection=connection, user_id=10, session_id=20,
             stage_attempt_ids=actual_ids, stage_reward_records=[record])
        for record in reversed(result.stage_reward_records)
    ]
    for entry, record in zip(
        mocks["save_stage_reward_transactions"].call_args_list,
        reversed(result.stage_reward_records),
    ):
        assert entry.kwargs["stage_attempt_ids"] is actual_ids
        assert entry.kwargs["stage_reward_records"][0] is record
    assert mocks["save_stage_growth_retry_records"].call_args_list == [
        call(connection=connection, user_id=10, session_id=20,
             growth_retry_records=[record], user_character_id_by_character_id=ids)
        for record in reversed(result.growth_retry_records)
    ]
    mocks["update_player_progress_state"].assert_called_once_with(
        connection=connection, user_id=10, current_stage_id=2,
        account_exp_total=150, account_level=2,
    )
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("master_count", [0, 2])
def test_generate_and_save_stage_session_with_connection_rejects_missing_or_ambiguous_adena(
    stage_orchestration_unit, master_count,
):
    setup = stage_orchestration_unit
    adena = setup["kwargs"]["characters_by_id"][9012]
    setup["kwargs"]["characters_by_id"] = {
        character_id: replace(adena, character_id=character_id)
        for character_id in range(master_count)
    }
    with pytest.raises(ValueError, match="exactly one ADENA"):
        generate_and_save_stage_session_with_connection(
            connection=setup["connection"], **setup["kwargs"],
        )
    setup["mocks"]["generate_stage_session_party"].assert_not_called()
    setup["mocks"]["save_stage_attempts_with_party"].assert_not_called()


def test_generate_and_save_stage_session_with_connection_retains_duplicate_reward_prevalidation(stage_orchestration_unit):
    setup = stage_orchestration_unit
    result = setup["result"]
    result.stage_reward_records.append(result.stage_reward_records[0].copy())
    with pytest.raises(ValueError, match="duplicate stage reward attempt_index"):
        generate_and_save_stage_session_with_connection(
            connection=setup["connection"], **setup["kwargs"],
        )
    setup["mocks"]["save_stage_stamina_cost_transactions"].assert_not_called()
    setup["mocks"]["save_stage_reward_transactions"].assert_not_called()
    setup["mocks"]["save_stage_growth_retry_records"].assert_not_called()
    setup["mocks"]["update_player_progress_state"].assert_not_called()


@pytest.mark.parametrize("invalid_field, invalid_value, message", [
    ("character_id", 999, "user_character_id not found"),
    ("growth_type", "breakthrough", "unsupported stage growth_type: breakthrough"),
    ("gold_cost", -1, "growth costs must be greater"),
])
def test_generate_and_save_stage_session_with_connection_prevalidates_every_growth_before_saving(
    stage_orchestration_unit, invalid_field, invalid_value, message,
):
    setup = stage_orchestration_unit
    # An invalid record after a valid record must not allow earlier writes.
    setup["result"].growth_retry_records.reverse()
    setup["result"].growth_retry_records[-1][invalid_field] = invalid_value
    with pytest.raises(ValueError, match=message):
        generate_and_save_stage_session_with_connection(
            connection=setup["connection"], **setup["kwargs"],
        )
    setup["mocks"]["save_stage_attempts_with_party"].assert_not_called()
    setup["mocks"]["save_stage_growth_retry_records"].assert_not_called()


def test_generate_and_save_stage_session_with_connection_handles_no_attempts(stage_orchestration_unit):
    setup = stage_orchestration_unit
    result = setup["result"]
    result.stage_attempt_records.clear()
    result.party_power_snapshots.clear()
    result.stage_reward_records.clear()
    result.growth_retry_records.clear()
    setup["mocks"]["save_stage_attempts_with_party"].return_value = []
    assert generate_and_save_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"],
    ) == (result, None)
    setup["mocks"]["save_stage_attempts_with_party"].assert_called_once_with(
        connection=setup["connection"], stage_attempt_records=[],
        party_character_ids=setup["party"], party_power_snapshots=[],
        user_character_id_by_character_id=setup["character_state"][2],
    )
    setup["mocks"]["save_stage_stamina_cost_transactions"].assert_not_called()
    setup["mocks"]["save_stage_reward_transactions"].assert_not_called()
    setup["mocks"]["save_stage_growth_retry_records"].assert_not_called()
    updated_state = result.updated_player_state
    setup["mocks"]["update_player_progress_state"].assert_called_once_with(
        connection=setup["connection"], user_id=setup["kwargs"]["user_id"],
        current_stage_id=updated_state.current_stage_id,
        account_exp_total=updated_state.account_exp_total,
        account_level=updated_state.account_level,
    )
    setup["engine"].begin.assert_not_called()
    setup["engine"].connect.assert_not_called()
    setup["connection"].begin.assert_not_called()
    setup["connection"].commit.assert_not_called()
    setup["connection"].rollback.assert_not_called()


def test_generate_and_save_stage_session_with_connection_preserves_equal_time_growth_order(stage_orchestration_unit):
    setup = stage_orchestration_unit
    first = setup["result"].growth_retry_records[0]
    second = {**first, "power_delta": first["power_delta"] + 10}
    setup["result"].growth_retry_records = [first, second]
    generate_and_save_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"],
    )
    assert [entry.kwargs["growth_retry_records"][0] for entry in
            setup["mocks"]["save_stage_growth_retry_records"].call_args_list] == [first, second]


def test_generate_and_save_stage_session_with_connection_updates_progress_when_no_events(
    monkeypatch, stage_orchestration_unit,
):
    setup = stage_orchestration_unit
    # A cleared stage requires stamina; the real generator cannot start a retry.
    player_state = replace(setup["player_state"], current_stamina=0)
    setup["mocks"]["fetch_player_simulation_state"].return_value = player_state
    setup["kwargs"]["stage_configs_by_id"] = {
        1: StageConfig(
            stage_id=1, stage_order=1, base_recommended_power=600,
            retry_stamina_cost=20, first_clear_gold=100, repeat_clear_gold=50,
            first_clear_material=5, repeat_clear_material=2, account_exp=100,
        ),
    }
    monkeypatch.setattr(
        stage_attempt_generator, "select_stage_id_for_attempt", Mock(return_value=1),
    )
    generated_results = []

    def generate_empty_session(**kwargs):
        result = stage_attempt_generator.generate_stage_attempts_for_session(**kwargs)
        generated_results.append(result)
        return result

    setup["mocks"]["generate_stage_attempts_for_session"].side_effect = generate_empty_session
    setup["mocks"]["save_stage_attempts_with_party"].return_value = []

    result, crash_event_id = generate_and_save_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"],
    )
    assert crash_event_id is None

    assert len(generated_results) == 1
    assert result is generated_results[0]
    assert result.stage_attempt_records == []
    assert result.party_power_snapshots == []
    assert result.stage_reward_records == []
    assert result.growth_retry_records == []
    assert result.updated_player_state == player_state
    setup["mocks"]["save_stage_attempts_with_party"].assert_called_once_with(
        connection=setup["connection"], stage_attempt_records=[],
        party_character_ids=setup["party"], party_power_snapshots=[],
        user_character_id_by_character_id=setup["character_state"][2],
    )
    setup["mocks"]["save_stage_stamina_cost_transactions"].assert_not_called()
    setup["mocks"]["save_stage_reward_transactions"].assert_not_called()
    setup["mocks"]["save_stage_growth_retry_records"].assert_not_called()
    updated_state = result.updated_player_state
    setup["mocks"]["update_player_progress_state"].assert_called_once_with(
        connection=setup["connection"], user_id=setup["kwargs"]["user_id"],
        current_stage_id=updated_state.current_stage_id,
        account_exp_total=updated_state.account_exp_total,
        account_level=updated_state.account_level,
    )
    assert setup["writes"].mock_calls[-1][0] == "update_player_progress_state"
    setup["engine"].begin.assert_not_called()
    setup["engine"].connect.assert_not_called()
    setup["connection"].begin.assert_not_called()
    setup["connection"].commit.assert_not_called()
    setup["connection"].rollback.assert_not_called()


@pytest.mark.parametrize("interrupted_attempt_number", [None, 4])
def test_generate_and_save_stage_session_opens_transaction_and_delegates(
    monkeypatch, stage_orchestration_unit, interrupted_attempt_number,
):
    setup = stage_orchestration_unit
    kwargs = {**setup["kwargs"], "interrupted_attempt_number": interrupted_attempt_number}
    connection = setup["connection"]
    transaction_context = setup["engine"].begin.return_value
    transaction_context.__enter__.return_value = connection
    mock_participant = Mock(return_value=(setup["result"], None))
    monkeypatch.setattr(
        stage_attempt_service, "generate_and_save_stage_session_with_connection",
        mock_participant,
    )

    result = generate_and_save_stage_session(**kwargs)

    setup["engine"].begin.assert_called_once_with()
    setup["engine"].connect.assert_not_called()
    transaction_context.__enter__.assert_called_once_with()
    transaction_context.__exit__.assert_called_once_with(None, None, None)
    mock_participant.assert_called_once_with(connection=connection, **kwargs)
    for name, value in kwargs.items():
        assert mock_participant.call_args.kwargs[name] is value
    assert result is setup["result"]
    assert setup["writes"].mock_calls == []


@pytest.fixture
def postgres_stage_session():
    characters = fetch_character_configs_by_id()
    stages = fetch_stage_configs_by_id()
    exp = fetch_required_exp_by_level()
    started_at = datetime(2026, 9, 30, 19, tzinfo=timezone.utc)
    ordered_stages = sorted(stages.values(), key=lambda config: config.stage_order)
    first_stage, next_stage = ordered_stages[:2]
    party = [config.character_id for config in characters.values()
             if config.is_active and config.character_code != "ADENA"
             and config.released_at < started_at][:3]
    assert len(party) == 3
    user_id = 8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000_000
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO ops.users (user_id, signup_at, platform, account_level,
                                   account_exp_total, current_power, current_stage_id, created_at)
            VALUES (:user_id, :signup_at, 'android', 1, 0, 600, :stage_id, :started_at)
        """), {"user_id": user_id, "signup_at": started_at - timedelta(days=1),
               "stage_id": first_stage.stage_id, "started_at": started_at})
        session_id = connection.execute(text("""
            INSERT INTO ops.sessions (user_id, game_version_id, platform, started_at, ended_at, end_reason)
            SELECT :user_id, game_version_id, 'android', :started_at, :ended_at, 'completed'
            FROM ops.game_versions WHERE platform = 'android'
            ORDER BY game_version_id LIMIT 1
            RETURNING session_id
        """), {"user_id": user_id, "started_at": started_at,
               "ended_at": started_at + timedelta(hours=1)}).scalar_one()
        insert_initial_user_character_records(
            connection=connection,
            user_character_records=[
                {"user_id": user_id, "character_id": character_id,
                 "acquired_at": started_at - timedelta(days=1), "acquisition_source": "tutorial",
                 "breakthrough_level": 0, "power_contribution": 200}
                for character_id in party
            ],
        )
        insert_initial_resource_transactions(
            connection=connection, user_id=user_id,
            resource_balances={"gold": 1, "growth_material": 1, "stamina": 120},
            occurred_at=started_at - timedelta(days=1),
        )
    try:
        yield dict(
            kwargs=dict(user_id=user_id, session_id=session_id, player_type="normal",
                        session_started_at=started_at, session_ended_at=started_at + timedelta(hours=1),
                        stage_configs_by_id=stages, required_exp_by_level=exp,
                        characters_by_id=characters, interrupted_attempt_number=5,
                        rng=random.Random(42)),
            party=party, first_stage=first_stage, next_stage=next_stage,
        )
    finally:
        # Only the dedicated fixture user's rows are removed.
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM ops.crash_events WHERE user_id=:uid"), {"uid": user_id})
            connection.execute(text("""
                DELETE FROM ops.stage_party_members
                WHERE stage_attempt_id IN (
                    SELECT sa.stage_attempt_id FROM ops.stage_attempts sa
                    JOIN ops.sessions s ON s.session_id = sa.session_id WHERE s.user_id = :user_id
                )
            """), {"user_id": user_id})
            connection.execute(text("""
                DELETE FROM ops.stage_attempts
                WHERE session_id IN (SELECT session_id FROM ops.sessions WHERE user_id = :user_id)
            """), {"user_id": user_id})
            for table in ["resource_transactions", "growth_events", "user_resources",
                          "user_characters", "sessions", "users"]:
                connection.execute(text(f"DELETE FROM ops.{table} WHERE user_id = :user_id"),
                                   {"user_id": user_id})


def _force_stage_session_choices(monkeypatch, setup):
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_count", Mock(return_value=5))
    monkeypatch.setattr(stage_attempt_generator, "should_attempt_new_stage", Mock(return_value=True))
    monkeypatch.setattr(stage_attempt_generator, "select_stage_id_for_attempt", Mock(side_effect=[
        setup["first_stage"].stage_id, setup["first_stage"].stage_id, setup["next_stage"].stage_id,
    ]))
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_battle_result",
                        Mock(side_effect=["win", "loss", "loss", "win", "win"]))
    monkeypatch.setattr(stage_attempt_generator, "determine_post_loss_action",
                        Mock(side_effect=["growth_retry", "growth_retry"]))
    monkeypatch.setattr(stage_attempt_generator, "select_growth_type",
                        Mock(side_effect=["character_level", "character_level"]))
    monkeypatch.setattr(stage_attempt_generator, "select_growth_retry_character_id",
                        Mock(return_value=setup["party"][0]))


def _stage_session_database_snapshot(connection, user_id):
    user = dict(connection.execute(text("""
        SELECT current_stage_id, account_exp_total, account_level, current_power, updated_at
        FROM ops.users WHERE user_id = :user_id
    """), {"user_id": user_id}).mappings().one())
    characters = [dict(row) for row in connection.execute(text("""
        SELECT user_character_id, character_id, breakthrough_level, power_contribution, updated_at
        FROM ops.user_characters WHERE user_id = :user_id ORDER BY character_id
    """), {"user_id": user_id}).mappings().all()]
    resources = [dict(row) for row in connection.execute(text("""
        SELECT resource_type, balance, updated_at
        FROM ops.user_resources WHERE user_id = :user_id ORDER BY resource_type
    """), {"user_id": user_id}).mappings().all()]
    counts = dict(connection.execute(text("""
        SELECT
            (SELECT COUNT(*) FROM ops.stage_attempts sa JOIN ops.sessions s
             ON s.session_id = sa.session_id WHERE s.user_id = :user_id) AS attempts,
            (SELECT COUNT(*) FROM ops.stage_party_members p JOIN ops.stage_attempts sa
             ON sa.stage_attempt_id = p.stage_attempt_id JOIN ops.sessions s
             ON s.session_id = sa.session_id WHERE s.user_id = :user_id) AS party_members,
            (SELECT COUNT(*) FROM ops.resource_transactions WHERE user_id = :user_id) AS transactions,
            (SELECT COUNT(*) FROM ops.growth_events WHERE user_id = :user_id) AS growth_events
    """), {"user_id": user_id}).mappings().one())
    return dict(user=user, characters=characters, resources=resources, counts=counts)


@pytest.mark.parametrize("field", ["user_id", "session_id"])
def test_stage_persistence_rejects_wrong_prepared_context_before_writes(stage_orchestration_unit, field):
    setup = stage_orchestration_unit
    prepared = stage_attempt_service.prepare_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"],
    )
    identifiers = {name: setup["kwargs"][name] for name in ("user_id", "session_id")}
    identifiers[field] += 1
    with pytest.raises(ValueError, match="must match user_id and session_id"):
        stage_attempt_service.save_stage_session_with_connection(
            connection=setup["connection"], prepared=prepared, **identifiers,
        )
    setup["mocks"]["save_stage_attempts_with_party"].assert_not_called()


def _prepared_stage_payment(user_id, session_id, paid_at):
    return PreparedPaymentRecord(
        user_id=user_id, session_id=session_id, paid_at=paid_at, payment_sequence=1,
        product_id=2, amount_krw=4900, provider_reference=f"stage-payment-{user_id}",
        grant_diamonds=100, grant_gold=100000, grant_material=1200, grant_tickets=10,
    )


def test_stage_preparation_converts_fixed_payments_without_extra_queries_or_writes(stage_orchestration_unit):
    setup = stage_orchestration_unit
    kwargs = setup["kwargs"]
    payment = _prepared_stage_payment(10, 20, kwargs["session_started_at"])
    input_payments = (payment,)
    prepared = stage_attempt_service.prepare_stage_session_with_connection(
        connection=setup["connection"], **kwargs, prepared_payments=input_payments,
    )
    assert prepared.result is setup["result"]
    passed = setup["mocks"]["generate_stage_attempts_for_session"].call_args.kwargs
    assert passed["payment_grants"] == [StagePaymentGrant(payment.paid_at, 100000, 1200)]
    assert passed["rng"] is kwargs["rng"]
    assert passed["player_state"] is setup["player_state"]
    setup["mocks"]["fetch_player_simulation_state"].assert_called_once_with(
        connection=setup["connection"], user_id=10,
    )
    setup["mocks"]["fetch_user_character_state"].assert_called_once_with(
        connection=setup["connection"], user_id=10,
    )
    for name in ("save_stage_attempts_with_party", "save_stage_stamina_cost_transactions",
                 "save_stage_reward_transactions", "save_stage_growth_retry_records", "update_player_progress_state"):
        setup["mocks"][name].assert_not_called()
    assert setup["connection"].mock_calls == []
    assert input_payments == (payment,)


@pytest.mark.parametrize("field", ["user_id", "session_id"])
def test_stage_preparation_rejects_payment_context_before_db_or_rng(stage_orchestration_unit, field):
    setup = stage_orchestration_unit
    kwargs = setup["kwargs"]
    payment = _prepared_stage_payment(10, 20, kwargs["session_started_at"])
    payment = replace(payment, **{field: getattr(payment, field) + 1})
    before_rng = kwargs["rng"].getstate()
    with pytest.raises(ValueError, match="prepared payment must match user_id and session_id"):
        stage_attempt_service.prepare_stage_session_with_connection(
            connection=setup["connection"], **kwargs, prepared_payments=[payment],
        )
    assert kwargs["rng"].getstate() == before_rng
    assert setup["writes"].mock_calls == setup["connection"].mock_calls == []


@pytest.mark.parametrize("payments", [None, [], ()])
def test_stage_preparation_keeps_existing_generator_call_for_empty_payments(stage_orchestration_unit, payments):
    setup = stage_orchestration_unit
    stage_attempt_service.prepare_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"], prepared_payments=payments,
    )
    assert "payment_grants" not in setup["mocks"]["generate_stage_attempts_for_session"].call_args.kwargs


def test_stage_preparation_with_real_fixed_payment_in_readonly_postgres(monkeypatch, postgres_stage_session):
    from src.services.payment_service import prepare_payment_records_with_connection

    class StarterRng(random.Random):
        def choices(self, population, weights=None, *, cum_weights=None, k=1):
            if "starter_pack" in population:
                return ["starter_pack"]
            return super().choices(population, weights, cum_weights=cum_weights, k=k)

    setup = postgres_stage_session
    kwargs = {**setup["kwargs"], "rng": StarterRng(42), "interrupted_attempt_number": None}
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_count", Mock(return_value=4))
    monkeypatch.setattr(stage_attempt_generator, "should_attempt_new_stage", Mock(return_value=True))
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_battle_result", Mock(return_value="loss"))
    monkeypatch.setattr(stage_attempt_generator, "determine_post_loss_action", Mock(return_value="growth_retry"))
    with engine.begin() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        before = _stage_session_database_snapshot(connection, kwargs["user_id"])
        payments = prepare_payment_records_with_connection(
            connection, kwargs["user_id"], "middle",
            [(kwargs["session_started_at"], kwargs["session_id"])], 1, kwargs["rng"],
        )
        assert payments[0].product_id == 2
        prepared = stage_attempt_service.prepare_stage_session_with_connection(
            connection=connection, **kwargs, prepared_payments=payments,
        )
        result = prepared.result
        assert len(result.growth_retry_records) == 4
        assert result.updated_player_state.current_gold == 1 + 100000 - sum(
            r["gold_cost"] for r in result.growth_retry_records
        )
        assert result.updated_player_state.current_growth_material == 1 + 1200 - sum(
            r["growth_material_cost"] for r in result.growth_retry_records
        )
        assert _stage_session_database_snapshot(connection, kwargs["user_id"]) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                  {"uid": kwargs["user_id"]}).scalar_one() == 0
        assert connection.in_transaction()


def test_stage_preparation_does_not_write_and_persistence_does_not_consume_rng(
    monkeypatch, postgres_stage_session,
):
    setup = postgres_stage_session
    _force_stage_session_choices(monkeypatch, setup)
    user_id = setup["kwargs"]["user_id"]
    rng = setup["kwargs"]["rng"]
    with engine.begin() as connection:
        before = _stage_session_database_snapshot(connection, user_id)
        prepared = stage_attempt_service.prepare_stage_session_with_connection(
            connection=connection, **setup["kwargs"],
        )
        assert _stage_session_database_snapshot(connection, user_id) == before
        assert len(prepared.result.stage_attempt_records) == 5
        rng_after_preparation = rng.getstate()
        result, crash_id = stage_attempt_service.save_stage_session_with_connection(
            connection, user_id, setup["kwargs"]["session_id"], prepared,
        )
        assert result is prepared.result and crash_id is None
        assert rng.getstate() == rng_after_preparation
        assert _stage_session_database_snapshot(connection, user_id)["counts"]["attempts"] == 5
        assert connection.in_transaction()


def test_stage_split_execution_matches_wrapper_results_sql_and_rng(
    monkeypatch, postgres_stage_session,
):
    setup = postgres_stage_session
    outputs = []
    for split in (False, True):
        _force_stage_session_choices(monkeypatch, setup)
        arguments = {**setup["kwargs"], "rng": random.Random(42)}
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                if split:
                    prepared = stage_attempt_service.prepare_stage_session_with_connection(
                        connection=connection, **arguments,
                    )
                    result = stage_attempt_service.save_stage_session_with_connection(
                        connection, arguments["user_id"], arguments["session_id"], prepared,
                    )
                else:
                    result = generate_and_save_stage_session_with_connection(connection=connection, **arguments)
                stored = _stage_session_database_snapshot(connection, arguments["user_id"])
                # NOW() changes across replay transactions; business state must not change.
                stored["user"].pop("updated_at")
                for character in stored["characters"]:
                    character.pop("updated_at")
                outputs.append((result, stored, arguments["rng"].getstate()))
            finally:
                transaction.rollback()
    assert outputs[0] == outputs[1]


def test_generate_and_save_stage_session_persists_full_flow_with_postgres(
    monkeypatch, postgres_stage_session,
):
    setup = postgres_stage_session
    _force_stage_session_choices(monkeypatch, setup)
    result = generate_and_save_stage_session(**setup["kwargs"])
    user_id, session_id = setup["kwargs"]["user_id"], setup["kwargs"]["session_id"]
    assert [record["result"] for record in result.stage_attempt_records] == [
        "win", "loss", "loss", "win", "interrupted",
    ]
    assert result.growth_retry_records[0]["gold_cost"] > 1
    with engine.connect() as connection:
        actual_state = stage_attempt_service.fetch_player_simulation_state(connection=connection, user_id=user_id)
        assert actual_state == result.updated_player_state
        snapshot = _stage_session_database_snapshot(connection, user_id)
        assert snapshot["counts"] == dict(attempts=5, party_members=15, transactions=14, growth_events=2)
        attempts = connection.execute(text("""
            SELECT stage_attempt_id, attempted_at, ended_at, user_power_snapshot, stamina_spent
            FROM ops.stage_attempts WHERE session_id = :session_id ORDER BY stage_attempt_id
        """), {"session_id": session_id}).mappings().all()
        members = connection.execute(text("""
            SELECT p.stage_attempt_id, p.slot_number, uc.character_id, p.character_power_snapshot
            FROM ops.stage_party_members p JOIN ops.user_characters uc
            ON uc.user_character_id = p.user_character_id JOIN ops.stage_attempts sa
            ON sa.stage_attempt_id = p.stage_attempt_id WHERE sa.session_id = :session_id
            ORDER BY p.stage_attempt_id, p.slot_number
        """), {"session_id": session_id}).mappings().all()
        for index, attempt in enumerate(attempts):
            saved_party = [member for member in members if member["stage_attempt_id"] == attempt["stage_attempt_id"]]
            assert len(saved_party) == 3
            assert {member["character_id"]: member["character_power_snapshot"] for member in saved_party} == result.party_power_snapshots[index]
            assert attempt["user_power_snapshot"] == result.stage_attempt_records[index]["user_power_snapshot"]
        growths = connection.execute(text("""
            SELECT growth_event_id, growth_type, power_delta, occurred_at
            FROM ops.growth_events WHERE session_id = :session_id ORDER BY growth_event_id
        """), {"session_id": session_id}).mappings().all()
        transactions = connection.execute(text("""
            SELECT transaction_type, resource_type, amount_delta, reference_type,
                   reference_id, occurred_at, balance_after
            FROM ops.resource_transactions WHERE session_id = :session_id
            ORDER BY resource_transaction_id
        """), {"session_id": session_id}).mappings().all()
        expected = []
        for index, attempt in enumerate(attempts):
            if attempt["stamina_spent"]:
                expected.append(("stage_cost", "stamina", -attempt["stamina_spent"], "stage_attempt",
                                 attempt["stage_attempt_id"], attempt["attempted_at"]))
            for record in result.stage_reward_records:
                if record["attempt_index"] == index:
                    for resource_type, key in [("gold", "reward_gold"), ("growth_material", "reward_growth_material")]:
                        if record[key]:
                            expected.append(("stage_reward", resource_type, record[key], "stage_attempt",
                                             attempt["stage_attempt_id"], record["occurred_at"]))
            for record, growth in zip(result.growth_retry_records, growths):
                if record["occurred_at"] == attempt["ended_at"]:
                    for resource_type, key in [("gold", "gold_cost"), ("growth_material", "growth_material_cost")]:
                        if record[key]:
                            expected.append(("growth_cost", resource_type, -record[key], "growth_event",
                                             growth["growth_event_id"], record["occurred_at"]))
        assert [tuple(row[key] for key in ["transaction_type", "resource_type", "amount_delta",
                                         "reference_type", "reference_id", "occurred_at"])
                for row in transactions] == expected
        running_balances = dict(gold=1, growth_material=1, stamina=120)
        for row in transactions:
            running_balances[row["resource_type"]] += row["amount_delta"]
            assert row["balance_after"] == running_balances[row["resource_type"]]
        assert {row["resource_type"]: row["balance"] for row in snapshot["resources"]} == running_balances
        assert [row["growth_type"] for row in growths] == ["character_level", "character_level"]
        assert [(record["gold_cost"], record["growth_material_cost"])
                for record in result.growth_retry_records] == [(1000, 30), (1000, 30)]
        assert len([row for row in transactions if row["reference_type"] == "growth_event"]) == 4
        assert all(row["breakthrough_level"] == 0 for row in snapshot["characters"])
        _, powers, _, _ = stage_attempt_service.fetch_user_character_state(connection=connection, user_id=user_id)
        assert powers == result.updated_power_contribution_by_character_id
        assert snapshot["user"]["current_power"] == result.updated_player_state.user_power
        assert snapshot["user"]["current_stage_id"] == setup["next_stage"].stage_id


@pytest.mark.parametrize("failure_point", ["growth_cost", "progress"])
def test_generate_and_save_stage_session_rolls_back_all_postgres_changes(
    monkeypatch, postgres_stage_session, failure_point,
):
    setup = postgres_stage_session
    _force_stage_session_choices(monkeypatch, setup)
    user_id = setup["kwargs"]["user_id"]
    with engine.connect() as connection:
        before = _stage_session_database_snapshot(connection, user_id)
    observed = []
    if failure_point == "growth_cost":
        original = stage_attempt_service.insert_growth_cost_resource_transactions

        def save_cost_then_fail(**kwargs):
            original(**kwargs)
            observed.append(_stage_session_database_snapshot(kwargs["connection"], user_id))
            raise RuntimeError("forced stage persistence failure")

        monkeypatch.setattr(stage_attempt_service, "insert_growth_cost_resource_transactions", save_cost_then_fail)
    elif failure_point == "progress":
        original = stage_attempt_service.update_player_progress_state

        def save_progress_then_fail(**kwargs):
            original(**kwargs)
            observed.append(_stage_session_database_snapshot(kwargs["connection"], user_id))
            raise RuntimeError("forced stage persistence failure")

        monkeypatch.setattr(stage_attempt_service, "update_player_progress_state", save_progress_then_fail)
    with pytest.raises(RuntimeError, match="forced stage persistence failure"):
        generate_and_save_stage_session(**setup["kwargs"])
    with engine.connect() as connection:
        after = _stage_session_database_snapshot(connection, user_id)
    assert after == before
    assert observed[0]["counts"]["attempts"] == 5
    assert observed[0]["counts"]["party_members"] == 15
    assert observed[0]["counts"]["transactions"] > before["counts"]["transactions"]
    assert observed[0]["counts"]["growth_events"] > 0
    assert observed[0]["user"]["current_power"] != before["user"]["current_power"]
    assert observed[0]["characters"] != before["characters"]
    assert observed[0]["resources"] != before["resources"]
    if failure_point == "progress":
        assert observed[0]["counts"]["growth_events"] == 2
        assert observed[0]["user"]["current_stage_id"] != before["user"]["current_stage_id"]
        assert observed[0]["user"]["account_exp_total"] > 0
        assert all(row["breakthrough_level"] == 0 for row in observed[0]["characters"])


@pytest.mark.parametrize("crash_index", [0, 2])
def test_stage_participant_connects_crash_to_exact_attempt_id_and_session_end(
    monkeypatch, stage_orchestration_unit, crash_index,
):
    setup = stage_orchestration_unit
    result = setup["result"]
    result.stage_attempt_records = result.stage_attempt_records[:crash_index + 1]
    result.stage_attempt_records[-1]["result"] = "interrupted"
    result.stage_attempt_records[-1]["stamina_spent"] = 0
    result.party_power_snapshots = result.party_power_snapshots[:crash_index + 1]
    result.stage_reward_records = []
    result.growth_retry_records = []
    result.crash_attempt_index = crash_index
    setup["mocks"]["save_stage_attempts_with_party"].return_value = (
        setup["mocks"]["save_stage_attempts_with_party"].return_value[:crash_index + 1]
    )
    update = Mock()
    insert = Mock(return_value=555)
    monkeypatch.setattr(stage_attempt_service, "update_session_after_crash", update)
    monkeypatch.setattr(stage_attempt_service, "insert_crash_event", insert)
    # Supply the real Session inputs and full probability branch, not a code-only
    # placeholder. The original attempt/ID/order/transaction assertions stay intact.
    crashed_at = result.stage_attempt_records[-1]["ended_at"]
    setup["connection"].execute.return_value.mappings.return_value.one.return_value = {
        "platform": "ios", "game_version_id": 4,
    }
    incident = {
        "starts_at": crashed_at-timedelta(hours=1), "ends_at": crashed_at+timedelta(hours=1),
        "target_platform": "ios", "target_version_id": 4,
        "target_stage_id": result.stage_attempt_records[-1]["stage_id"],
        "parameter_config": {"crash_code": "CONFIGURED_CRASH_CODE"},
    }
    value, crash_event_id = generate_and_save_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"], platform="ios",
        game_version_id=4, incident_rule=incident,
    )
    assert value is result
    assert crash_event_id == 555
    crashed_at = result.stage_attempt_records[-1]["ended_at"]
    update.assert_called_once_with(connection=setup["connection"], session_id=20, crashed_at=crashed_at)
    insert.assert_called_once_with(connection=setup["connection"], user_id=10, session_id=20,
        stage_attempt_id=setup["mocks"]["save_stage_attempts_with_party"].return_value[crash_index],
        game_version_id=4, occurred_at=crashed_at, crash_code="CONFIGURED_CRASH_CODE")
    generate_kwargs = setup["mocks"]["generate_stage_attempts_for_session"].call_args.kwargs
    assert generate_kwargs["platform"] == "ios"
    assert generate_kwargs["game_version_id"] == 4
    assert generate_kwargs["incident_rule"] is incident
    setup["connection"].commit.assert_not_called()
    setup["connection"].rollback.assert_not_called()


def test_normal_stage_participant_does_not_create_crash_event(monkeypatch, stage_orchestration_unit):
    setup = stage_orchestration_unit
    update, insert = Mock(), Mock()
    monkeypatch.setattr(stage_attempt_service, "update_session_after_crash", update)
    monkeypatch.setattr(stage_attempt_service, "insert_crash_event", insert)
    result, crash_id = generate_and_save_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"],
    )
    assert result is setup["result"]
    assert result.crash_attempt_index is None
    assert crash_id is None
    update.assert_not_called()
    insert.assert_not_called()


def test_prepare_forwards_difficulty_separately_from_crash_without_writing(stage_orchestration_unit):
    setup = stage_orchestration_unit
    rule = {"parameter_config": {"recommended_power_multiplier": 1.2}}
    rng = setup["kwargs"]["rng"]
    before = rng.getstate()
    prepared = stage_attempt_service.prepare_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"], difficulty_incident_rule=rule,
    )
    kwargs = setup["mocks"]["generate_stage_attempts_for_session"].call_args.kwargs
    assert kwargs["difficulty_incident_rule"] is rule
    assert kwargs["incident_rule"] is None
    assert prepared.result is setup["result"]
    assert rng.getstate() == before
    assert setup["connection"].mock_calls == []
    setup["mocks"]["save_stage_attempts_with_party"].assert_not_called()


def _prepare_boundary_unit(setup):
    prepared = stage_attempt_service.prepare_stage_session_with_connection(
        connection=setup["connection"], **setup["kwargs"],
    )
    setup["writes"].reset_mock()
    return prepared


def test_records_boundary_returns_bound_attempt_ids_without_resources_or_progress(stage_orchestration_unit):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    before_rng = setup["kwargs"]["rng"].getstate()
    saved = stage_attempt_service.save_stage_session_records_with_connection(
        setup["connection"], 10, 20, prepared,
    )
    assert isinstance(saved, SavedStageSessionRecords)
    assert saved.prepared is prepared
    assert saved.stage_attempt_ids is setup["mocks"]["save_stage_attempts_with_party"].return_value
    assert saved.stage_attempt_ids == [901, 907, 910, 920]
    assert saved.crash_event_id is None
    assert [entry[0] for entry in setup["writes"].mock_calls] == ["save_stage_attempts_with_party"]
    assert setup["kwargs"]["rng"].getstate() == before_rng
    assert setup["connection"].mock_calls == []


def test_save_wrapper_delegates_both_boundaries_in_order(monkeypatch, stage_orchestration_unit):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    saved = SavedStageSessionRecords(prepared, [901, 907, 910, 920], 555)
    records = Mock(return_value=saved)
    resources = Mock(return_value=prepared.result)
    pipeline = Mock()
    pipeline.attach_mock(records, "records")
    pipeline.attach_mock(resources, "resources")
    monkeypatch.setattr(stage_attempt_service, "save_stage_session_records_with_connection", records)
    monkeypatch.setattr(stage_attempt_service, "save_stage_session_resources_with_connection", resources)
    incident = {"parameter_config": {"crash_code": "BOUNDARY_TEST"}}
    value = stage_attempt_service.save_stage_session_with_connection(
        setup["connection"], 10, 20, prepared, game_version_id=4, incident_rule=incident,
    )
    assert value == (prepared.result, 555)
    assert pipeline.mock_calls == [
        call.records(connection=setup["connection"], user_id=10, session_id=20,
                     prepared=prepared, game_version_id=4, incident_rule=incident),
        call.resources(connection=setup["connection"], user_id=10, session_id=20,
                       saved_records=saved),
    ]


def test_resources_boundary_preserves_full_attempt_mapping_and_event_order(stage_orchestration_unit):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    saved = stage_attempt_service.save_stage_session_records_with_connection(setup["connection"], 10, 20, prepared)
    setup["writes"].reset_mock()
    before_rng = setup["kwargs"]["rng"].getstate()
    value = stage_attempt_service.save_stage_session_resources_with_connection(setup["connection"], 10, 20, saved)
    assert value is prepared.result
    assert [entry[0] for entry in setup["writes"].mock_calls] == [
        "save_stage_stamina_cost_transactions", "save_stage_reward_transactions",
        "save_stage_stamina_cost_transactions", "save_stage_growth_retry_records",
        "save_stage_stamina_cost_transactions", "save_stage_growth_retry_records",
        "save_stage_stamina_cost_transactions", "save_stage_reward_transactions",
        "update_player_progress_state",
    ]
    for entry in setup["mocks"]["save_stage_reward_transactions"].call_args_list:
        assert entry.kwargs["stage_attempt_ids"] is saved.stage_attempt_ids
    assert setup["kwargs"]["rng"].getstate() == before_rng
    assert setup["connection"].mock_calls == []


def test_boundary_preserves_equal_time_reward_growth_stamina_order(stage_orchestration_unit):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    at = setup["kwargs"]["session_started_at"]
    for record in prepared.result.stage_attempt_records:
        record["attempted_at"] = at
    for record in prepared.result.stage_reward_records + prepared.result.growth_retry_records:
        record["occurred_at"] = at
    saved = stage_attempt_service.save_stage_session_records_with_connection(setup["connection"], 10, 20, prepared)
    setup["writes"].reset_mock()
    stage_attempt_service.save_stage_session_resources_with_connection(setup["connection"], 10, 20, saved)
    assert [entry[0] for entry in setup["writes"].mock_calls] == (
        ["save_stage_reward_transactions"] * 2 + ["save_stage_growth_retry_records"] * 2
        + ["save_stage_stamina_cost_transactions"] * 4 + ["update_player_progress_state"]
    )
    assert [entry.kwargs["growth_retry_records"][0] for entry in
            setup["mocks"]["save_stage_growth_retry_records"].call_args_list] == prepared.result.growth_retry_records


@pytest.mark.parametrize("boundary", ["records", "resources"])
@pytest.mark.parametrize("field", ["user_id", "session_id"])
def test_boundaries_reject_wrong_context_before_writes(stage_orchestration_unit, boundary, field):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    context = dict(user_id=10, session_id=20)
    context[field] += 1
    if boundary == "records":
        function = stage_attempt_service.save_stage_session_records_with_connection
        payload = {"prepared": prepared}
    else:
        function = stage_attempt_service.save_stage_session_resources_with_connection
        payload = {"saved_records": SavedStageSessionRecords(prepared, [901, 907, 910, 920], None)}
    with pytest.raises(ValueError, match="must match user_id and session_id"):
        function(connection=setup["connection"], **context, **payload)
    assert setup["writes"].mock_calls == setup["connection"].mock_calls == []


@pytest.mark.parametrize("ids", [[], [901], [901, 907, 910, 920, 921],
                                   [901, 907, 910, 910], [0, 907, 910, 920], [True, 907, 910, 920]])
def test_resources_boundary_rejects_invalid_attempt_mapping_before_writes(stage_orchestration_unit, ids):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    saved = SavedStageSessionRecords(prepared, ids, None)
    with pytest.raises(ValueError, match="saved stage attempt IDs"):
        stage_attempt_service.save_stage_session_resources_with_connection(setup["connection"], 10, 20, saved)
    assert setup["writes"].mock_calls == setup["connection"].mock_calls == []


@pytest.mark.parametrize("change", ["negative_cost", "unsupported_growth", "missing_character", "duplicate_reward", "reward_index"])
def test_resources_boundary_revalidates_payload_before_first_resource_write(stage_orchestration_unit, change):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    saved = stage_attempt_service.save_stage_session_records_with_connection(setup["connection"], 10, 20, prepared)
    setup["writes"].reset_mock()
    if change == "negative_cost":
        prepared.result.growth_retry_records[-1]["gold_cost"] = -1
    elif change == "unsupported_growth":
        prepared.result.growth_retry_records[-1]["growth_type"] = "breakthrough"
    elif change == "missing_character":
        prepared.result.growth_retry_records[-1]["character_id"] = 999
    elif change == "duplicate_reward":
        prepared.result.stage_reward_records.append(prepared.result.stage_reward_records[0].copy())
    else:
        prepared.result.stage_reward_records[-1]["attempt_index"] = len(saved.stage_attempt_ids)
    with pytest.raises(ValueError):
        stage_attempt_service.save_stage_session_resources_with_connection(setup["connection"], 10, 20, saved)
    assert setup["writes"].mock_calls == setup["connection"].mock_calls == []


@pytest.mark.parametrize("function_name", [
    "save_stage_attempts_with_party", "save_stage_reward_transactions",
    "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions", "update_player_progress_state",
])
def test_boundary_errors_propagate_without_transaction_management(stage_orchestration_unit, function_name):
    setup = stage_orchestration_unit
    prepared = _prepare_boundary_unit(setup)
    error = RuntimeError("boundary participant failed")
    setup["mocks"][function_name].side_effect = error
    before_rng = setup["kwargs"]["rng"].getstate()
    with pytest.raises(RuntimeError) as caught:
        stage_attempt_service.save_stage_session_with_connection(setup["connection"], 10, 20, prepared)
    assert caught.value is error
    assert setup["kwargs"]["rng"].getstate() == before_rng
    assert setup["connection"].mock_calls == []


def _boundary_generation_arguments(connection, setup, monkeypatch, crash):
    _force_stage_session_choices(monkeypatch, setup)
    kwargs = {**setup["kwargs"], "rng": random.Random(42)}
    if crash:
        version = connection.execute(text("SELECT game_version_id FROM ops.sessions WHERE session_id=:sid"),
                                     {"sid": kwargs["session_id"]}).scalar_one()
        kwargs.update(platform="android", game_version_id=version, incident_rule={
            "starts_at": kwargs["session_started_at"], "ends_at": kwargs["session_ended_at"],
            "target_platform": "android", "target_version_id": version,
            "target_stage_id": setup["first_stage"].stage_id,
            "parameter_config": {"baseline_crash_probability": 0.01,
                                 "incident_crash_probability": 0.18, "crash_code": "BOUNDARY_TEST"},
        })
        monkeypatch.setattr(stage_attempt_generator, "should_generate_crash", Mock(side_effect=[False, False, True]))
    return kwargs


def _boundary_database_snapshot(connection, setup):
    """재실행마다 달라지는 생성 ID를 입력 index로 치환하고 저장 순서/값은 보존한다."""
    user_id = setup["kwargs"]["user_id"]
    session_id = setup["kwargs"]["session_id"]
    state = _stage_session_database_snapshot(connection, user_id)
    state["user"].pop("updated_at")
    for character in state["characters"]:
        character.pop("updated_at")
    parameters = {"sid": session_id}
    attempts = [dict(row) for row in connection.execute(text(
        "SELECT * FROM ops.stage_attempts WHERE session_id=:sid ORDER BY stage_attempt_id"
    ), parameters).mappings()]
    attempt_indexes = {record["stage_attempt_id"]: index for index, record in enumerate(attempts)}
    for record in attempts:
        record.pop("stage_attempt_id")
    state["attempts"] = attempts
    state["party"] = [dict(row) for row in connection.execute(text("""
        SELECT p.* FROM ops.stage_party_members p JOIN ops.stage_attempts a USING(stage_attempt_id)
        WHERE a.session_id=:sid ORDER BY p.stage_attempt_id, p.slot_number
    """), parameters).mappings()]
    for member in state["party"]:
        member["stage_attempt_id"] = attempt_indexes[member["stage_attempt_id"]]
    growths = [dict(row) for row in connection.execute(text(
        "SELECT * FROM ops.growth_events WHERE session_id=:sid ORDER BY growth_event_id"
    ), parameters).mappings()]
    growth_indexes = {record["growth_event_id"]: index for index, record in enumerate(growths)}
    for record in growths:
        record.pop("growth_event_id")
    state["growths"] = growths
    state["transactions"] = [dict(row) for row in connection.execute(text(
        "SELECT * FROM ops.resource_transactions WHERE session_id=:sid ORDER BY resource_transaction_id"
    ), parameters).mappings()]
    for record in state["transactions"]:
        record.pop("resource_transaction_id")
        if record["reference_type"] == "stage_attempt":
            record["reference_id"] = attempt_indexes[record["reference_id"]]
        elif record["reference_type"] == "growth_event":
            record["reference_id"] = growth_indexes[record["reference_id"]]
    state["session"] = dict(connection.execute(text(
        "SELECT * FROM ops.sessions WHERE session_id=:sid"
    ), parameters).mappings().one())
    state["crashes"] = [dict(row) for row in connection.execute(text(
        "SELECT * FROM ops.crash_events WHERE session_id=:sid ORDER BY crash_event_id"
    ), parameters).mappings()]
    for crash in state["crashes"]:
        crash.pop("crash_event_id")
        crash["stage_attempt_id"] = attempt_indexes[crash["stage_attempt_id"]]
    return state


@pytest.mark.parametrize("crash", [False, True])
def test_both_save_boundaries_match_wrapper_sql_references_and_rng_in_postgres(
    monkeypatch, postgres_stage_session, crash,
):
    setup = postgres_stage_session
    outputs = []
    for split in (False, True):
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                kwargs = _boundary_generation_arguments(connection, setup, monkeypatch, crash)
                prepared = stage_attempt_service.prepare_stage_session_with_connection(connection=connection, **kwargs)
                before = _stage_session_database_snapshot(connection, kwargs["user_id"])
                before_rng = kwargs["rng"].getstate()
                options = {key: kwargs[key] for key in ("game_version_id", "incident_rule") if key in kwargs}
                if split:
                    saved = stage_attempt_service.save_stage_session_records_with_connection(
                        connection, kwargs["user_id"], kwargs["session_id"], prepared, **options,
                    )
                    assert saved.prepared is prepared
                    ids = connection.execute(text(
                        "SELECT stage_attempt_id FROM ops.stage_attempts WHERE session_id=:sid ORDER BY stage_attempt_id"
                    ), {"sid": kwargs["session_id"]}).scalars().all()
                    assert saved.stage_attempt_ids == ids
                    intermediate = _stage_session_database_snapshot(connection, kwargs["user_id"])
                    for key in ("user", "characters", "resources"):
                        assert intermediate[key] == before[key]
                    assert intermediate["counts"]["growth_events"] == before["counts"]["growth_events"]
                    assert intermediate["counts"]["transactions"] == before["counts"]["transactions"]
                    assert intermediate["counts"]["party_members"] == 3 * len(ids)
                    # 기록 단계만으로 Party/Crash 지연 제약이 성립하는지 즉시 검증한다.
                    connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                    result = stage_attempt_service.save_stage_session_resources_with_connection(
                        connection, kwargs["user_id"], kwargs["session_id"], saved,
                    )
                    crash_event_id = saved.crash_event_id
                else:
                    result, crash_event_id = stage_attempt_service.save_stage_session_with_connection(
                        connection, kwargs["user_id"], kwargs["session_id"], prepared, **options,
                    )
                assert result is prepared.result
                assert kwargs["rng"].getstate() == before_rng
                state = _boundary_database_snapshot(connection, setup)
                if crash:
                    assert crash_event_id is not None
                    assert state["crashes"][0]["stage_attempt_id"] == result.crash_attempt_index == 2
                    assert state["session"]["end_reason"] == "crash"
                    assert state["session"]["ended_at"] == result.stage_attempt_records[-1]["ended_at"]
                else:
                    assert crash_event_id is None and state["crashes"] == []
                    assert state["session"]["ended_at"] == kwargs["session_ended_at"]
                assert stage_attempt_service.fetch_player_simulation_state(connection, kwargs["user_id"]) == result.updated_player_state
                outputs.append((result, state, kwargs["rng"].getstate()))
                if split:
                    transaction.commit()
                else:
                    transaction.rollback()
            finally:
                if transaction.is_active:
                    transaction.rollback()
    assert outputs[0] == outputs[1]
    with engine.connect() as connection:
        assert _boundary_database_snapshot(connection, setup) == outputs[1][1]


@pytest.mark.parametrize("failure_point", ["party", "crash", "growth_cost", "progress", "deferred_crash"])
def test_split_save_failure_rolls_back_records_resources_crash_and_progress(
    monkeypatch, postgres_stage_session, failure_point,
):
    setup = postgres_stage_session
    user_id = setup["kwargs"]["user_id"]
    with engine.connect() as connection:
        before = _boundary_database_snapshot(connection, setup)
    observed = []
    participants = {
        "party": "insert_stage_party_member_records", "crash": "insert_crash_event",
        "growth_cost": "insert_growth_cost_resource_transactions", "progress": "update_player_progress_state",
    }
    if failure_point in participants:
        name = participants[failure_point]
        original = getattr(stage_attempt_service, name)

        def save_then_fail(**kwargs):
            original(**kwargs)
            observed.append(_boundary_database_snapshot(kwargs["connection"], setup))
            raise RuntimeError("split save failure")

        monkeypatch.setattr(stage_attempt_service, name, save_then_fail)
    expected_error = DBAPIError if failure_point == "deferred_crash" else RuntimeError
    with pytest.raises(expected_error):
        with engine.begin() as connection:
            kwargs = _boundary_generation_arguments(connection, setup, monkeypatch, crash=True)
            prepared = stage_attempt_service.prepare_stage_session_with_connection(connection=connection, **kwargs)
            version = kwargs["game_version_id"]
            if failure_point == "deferred_crash":
                version = connection.execute(text(
                    "SELECT game_version_id FROM ops.game_versions WHERE game_version_id <> :version ORDER BY game_version_id LIMIT 1"
                ), {"version": version}).scalar_one()
            saved = stage_attempt_service.save_stage_session_records_with_connection(
                connection, user_id, kwargs["session_id"], prepared,
                game_version_id=version, incident_rule=kwargs["incident_rule"],
            )
            stage_attempt_service.save_stage_session_resources_with_connection(connection, user_id, kwargs["session_id"], saved)
            if failure_point == "deferred_crash":
                observed.append(_boundary_database_snapshot(connection, setup))
                # 외부 engine.begin()의 commit에서 실제 Crash 버전 지연 제약이 실패한다.
    assert observed and observed[0]["counts"]["attempts"] == 3
    with engine.connect() as connection:
        assert _boundary_database_snapshot(connection, setup) == before


def test_record_boundary_with_payment_funded_growth_does_not_grant_or_overwrite_balances(
    monkeypatch, postgres_stage_session,
):
    setup = postgres_stage_session
    kwargs = {**setup["kwargs"], "interrupted_attempt_number": None}
    user_id, session_id = kwargs["user_id"], kwargs["session_id"]
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_count", Mock(return_value=4))
    monkeypatch.setattr(stage_attempt_generator, "should_attempt_new_stage", Mock(return_value=True))
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_battle_result", Mock(return_value="loss"))
    monkeypatch.setattr(stage_attempt_generator, "determine_post_loss_action", Mock(return_value="growth_retry"))
    payment = _prepared_stage_payment(user_id, session_id, kwargs["session_started_at"])
    with engine.connect() as connection:
        before = _boundary_database_snapshot(connection, setup)
    with pytest.raises(DBAPIError, match="Insufficient resource balance"):
        with engine.begin() as connection:
            prepared = stage_attempt_service.prepare_stage_session_with_connection(
                connection=connection, **kwargs, prepared_payments=[payment],
            )
            assert len(prepared.result.growth_retry_records) == 4
            assert prepared.result.updated_player_state.current_gold > 1
            saved = stage_attempt_service.save_stage_session_records_with_connection(connection, user_id, session_id, prepared)
            state = _boundary_database_snapshot(connection, setup)
            assert len(state["attempts"]) == 4 and len(state["party"]) == 12
            assert state["resources"] == before["resources"]
            assert state["user"] == before["user"] and state["characters"] == before["characters"]
            assert state["growths"] == state["transactions"] == []
            assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                      {"uid": user_id}).scalar_one() == 0
            # Payment 미저장 상태에서는 기존 DB Trigger가 비용 부족을 그대로 거부해야 한다.
            stage_attempt_service.save_stage_session_resources_with_connection(connection, user_id, session_id, saved)
    with engine.connect() as connection:
        assert _boundary_database_snapshot(connection, setup) == before
