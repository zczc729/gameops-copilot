import re
from pathlib import Path

import pytest

SCHEMA_SQL = (Path(__file__).parents[1] / "db" / "schema.sql").read_text(
    encoding="utf-8"
)


def extract_between_bounds(constraint_name: str, column_name: str) -> tuple[int, int]:
    pattern = rf"""
        CONSTRAINT\s+{re.escape(constraint_name)}\s+
        CHECK\s*\(\s*{re.escape(column_name)}\s+BETWEEN\s+(-?\d+)\s+AND\s+(-?\d+)\s*\)
    """
    match = re.search(pattern, SCHEMA_SQL, flags=re.IGNORECASE | re.VERBOSE)

    assert match is not None, f"Could not find {constraint_name} in db/schema.sql"
    return int(match.group(1)), int(match.group(2))


def extract_in_values(constraint_name: str, column_name: str) -> set[str]:
    pattern = rf"""
        CONSTRAINT\s+{re.escape(constraint_name)}\s+
        CHECK\s*\(\s*{re.escape(column_name)}\s+IN\s*\(
        (?P<values>.*?)
        \)\s*\)
    """
    match = re.search(
        pattern,
        SCHEMA_SQL,
        flags=re.IGNORECASE | re.VERBOSE | re.DOTALL,
    )

    assert match is not None, f"Could not find {constraint_name} in db/schema.sql"
    return set(re.findall(r"'([^']+)'", match.group("values")))


def test_refund_reasons_allow_exactly_the_supported_values():
    assert extract_in_values("ck_refunds_reason", "reason") == {
        "payment_error", "balance_complaint", "purchase_regret",
    }


def test_resource_transaction_types_include_stage_cost():
    transaction_types = extract_in_values(
        "ck_resource_transactions_transaction_type",
        "transaction_type",
    )

    assert transaction_types == {
        "initial_balance",
        "stage_cost",
        "stage_reward",
        "daily_mission_reward",
        "growth_cost",
        "gacha_cost",
        "payment_grant",
        "refund_revoke",
        "daily_recovery",
        "admin_adjustment",
    }


@pytest.mark.parametrize(
    ("constraint_name", "column_name"),
    [
        ("ck_user_characters_breakthrough", "breakthrough_level"),
        ("ck_gacha_pulls_breakthrough", "breakthrough_level_after"),
    ],
)
def test_breakthrough_constraints_allow_six_and_reject_seven(
    constraint_name: str,
    column_name: str,
):
    minimum, maximum = extract_between_bounds(constraint_name, column_name)

    assert (minimum, maximum) == (0, 6)
    assert minimum <= 6 <= maximum
    assert not minimum <= 7 <= maximum


@pytest.mark.parametrize(
    ("constraint_name", "constraint_definition"),
    [
        (
            "uq_sessions_session_user",
            r"UNIQUE\s*\(\s*session_id\s*,\s*user_id\s*\)",
        ),
        (
            "uq_user_characters_character_user",
            r"UNIQUE\s*\(\s*user_character_id\s*,\s*user_id\s*\)",
        ),
        (
            "fk_gacha_pulls_session_user",
            r"FOREIGN\s+KEY\s*\(\s*session_id\s*,\s*user_id\s*\)"
            r"\s*REFERENCES\s+ops\.sessions\s*"
            r"\(\s*session_id\s*,\s*user_id\s*\)",
        ),
        (
            "fk_growth_events_session_user",
            r"FOREIGN\s+KEY\s*\(\s*session_id\s*,\s*user_id\s*\)"
            r"\s*REFERENCES\s+ops\.sessions\s*"
            r"\(\s*session_id\s*,\s*user_id\s*\)",
        ),
        (
            "fk_growth_events_character_user",
            r"FOREIGN\s+KEY\s*"
            r"\(\s*user_character_id\s*,\s*user_id\s*\)"
            r"\s*REFERENCES\s+ops\.user_characters\s*"
            r"\(\s*user_character_id\s*,\s*user_id\s*\)",
        ),
        (
            "fk_resource_transactions_session_user",
            r"FOREIGN\s+KEY\s*\(\s*session_id\s*,\s*user_id\s*\)"
            r"\s*REFERENCES\s+ops\.sessions\s*"
            r"\(\s*session_id\s*,\s*user_id\s*\)",
        ),
    ],
)
def test_ownership_constraints_are_declared_in_source_schema(
    constraint_name: str,
    constraint_definition: str,
):
    pattern = rf"CONSTRAINT\s+{constraint_name}\s+{constraint_definition}"

    assert re.search(pattern, SCHEMA_SQL, flags=re.IGNORECASE) is not None


@pytest.mark.parametrize(
    "removed_constraint_name",
    [
        "fk_gacha_pulls_session",
        "fk_growth_events_session",
        "fk_growth_events_user_character",
        "fk_resource_transactions_session",
    ],
)
def test_replaced_single_column_foreign_keys_are_absent(
    removed_constraint_name: str,
):
    pattern = rf"CONSTRAINT\s+{removed_constraint_name}\s+"

    assert re.search(pattern, SCHEMA_SQL, flags=re.IGNORECASE) is None
