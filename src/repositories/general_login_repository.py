"""Read only actual Stage completion prefixes for general next-day login."""
from datetime import date, datetime, time, timedelta

from sqlalchemy import text

from src.generation_config import GAME_TIMEZONE


def fetch_previous_day_login_experience(connection, user_id, login_day):
    """KST previous-day qualifications; completed events at/after login_day excluded.

    Streaks are Session-local and retain preceding same-Session losses across
    midnight. Stage wins close long-stay episodes after their own experience;
    a later clear does not erase a prior qualification on the previous day.
    No final users.current_stage_id or inferred signup-time residence is used.
    """
    if not isinstance(login_day, date) or isinstance(login_day, datetime):
        raise ValueError('login_day must be a calendar date')
    cutoff = datetime.combine(login_day, time.min, tzinfo=GAME_TIMEZONE)
    row = connection.execute(text("""
        WITH known AS (
            SELECT a.* FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid AND a.ended_at<:cutoff
        ), ordered AS (
            SELECT k.*,
                sum((result<>'loss')::int) OVER(PARTITION BY session_id
                    ORDER BY ended_at,attempted_at,stage_attempt_id ROWS UNBOUNDED PRECEDING) streak_group,
                coalesce(sum((result='win')::int) OVER(PARTITION BY stage_id
                    ORDER BY ended_at,attempted_at,stage_attempt_id
                    ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0) clear_epoch
            FROM known k
        ), experienced AS (
            SELECT o.*,
                count(*) FILTER(WHERE result='loss') OVER(PARTITION BY session_id,streak_group
                    ORDER BY ended_at,attempted_at,stage_attempt_id ROWS UNBOUNDED PRECEDING) loss_streak,
                count(*) FILTER(WHERE result='loss') OVER(PARTITION BY stage_id,clear_epoch
                    ORDER BY ended_at,attempted_at,stage_attempt_id ROWS UNBOUNDED PRECEDING) stage_losses,
                min(attempted_at) OVER(PARTITION BY stage_id,clear_epoch
                    ORDER BY ended_at,attempted_at,stage_attempt_id ROWS UNBOUNDED PRECEDING) known_uncleared_since
            FROM ordered o
        ), yesterday AS (
            SELECT * FROM experienced WHERE ended_at>=:start
        ), three_losses AS (
            SELECT DISTINCT ON(session_id) session_id,stage_id,stage_attempt_id,ended_at,loss_streak
            FROM yesterday WHERE result='loss' AND loss_streak>=3
            ORDER BY session_id,ended_at,attempted_at,stage_attempt_id
        ), long_stays AS (
            SELECT DISTINCT ON(stage_id) stage_id,stage_attempt_id,ended_at,stage_losses,known_uncleared_since
            FROM yesterday WHERE stage_losses>=5
                OR (ended_at AT TIME ZONE 'Asia/Seoul')::date
                    -(known_uncleared_since AT TIME ZONE 'Asia/Seoul')::date>=2
            ORDER BY stage_id,ended_at,attempted_at,stage_attempt_id
        )
        SELECT u.signup_at,
            (SELECT count(*) FROM yesterday) attempts,
            (SELECT count(*) FROM yesterday WHERE result='loss') losses,
            coalesce((SELECT max(loss_streak) FROM yesterday WHERE result='loss'),0) max_loss_streak,
            EXISTS(SELECT 1 FROM long_stays) long_stay,
            coalesce((SELECT jsonb_agg(to_jsonb(t) ORDER BY ended_at,stage_attempt_id) FROM three_losses t),'[]'::jsonb) three_loss_experiences,
            coalesce((SELECT jsonb_agg(to_jsonb(t) ORDER BY stage_id) FROM long_stays t),'[]'::jsonb) long_stay_experiences
        FROM ops.users u WHERE u.user_id=:uid
    """), dict(uid=user_id, start=cutoff-timedelta(days=1), cutoff=cutoff)).mappings().one_or_none()
    if row is None:
        raise ValueError('general login requires an actual saved user')
    return dict(row)
