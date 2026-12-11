"""General login adjustment participant. Owner retains the original RNG draw site."""
from src.generators.d1_generator import d1_date
from src.generators.general_login_generator import (
    GeneralLoginDecision, calculate_general_login_probability,
)
from src.repositories.general_login_repository import fetch_previous_day_login_experience


def prepare_general_login_decision_with_connection(connection, user_id, login_day,
        player_type, base_probability, crash_probability, incident_penalties):
    """SELECT only; no RNG, writes, locks or transaction control.

    The owner stores both outcomes after the original Session generator returns.
    Any SQL/generation error propagates to its whole-user rollback boundary.
    """
    facts = fetch_previous_day_login_experience(connection, user_id, login_day)
    signup_at = facts.pop('signup_at')
    if login_day == d1_date(signup_at):
        raise ValueError('signup next day must use the D1-only decision')
    probability, general, combined = calculate_general_login_probability(
        player_type, base_probability, crash_probability, facts, incident_penalties,
    )
    return GeneralLoginDecision(user_id, login_day, player_type, base_probability,
        crash_probability, probability, general, dict(incident_penalties), combined, facts)
