"""D1 사실 조회만 수행한다. 과거 삽입·수정·거래 제어·추정은 없다."""
from datetime import datetime,time
from sqlalchemy import text
from src.generation_config import GAME_TIMEZONE
from src.generators.d1_generator import d1_date


def fetch_user_signup_at(connection,user_id):
    """실제 사용자 가입 시각을 외부 transaction에서 SELECT한다."""
    value=connection.execute(text('SELECT signup_at FROM ops.users WHERE user_id=:uid'),dict(uid=user_id)).scalar_one_or_none()
    if value is None:
        raise ValueError('D1 requires an actual saved user')
    d1_date(value)
    return value


def fetch_d1_first_day_experience(connection,user_id,signup_at):
    """가입 시각 이상·D1 자정 미만의 실제 완료/발생 기록만 읽는다.

    연패는 가입일 전체의 실제 전투 시간순이며 win/interrupted에서 끊는다.
    미래 완료·재접속·획득, 초기 상태의 추정 전투력/체류는 사용하지 않는다.
    """
    cutoff=datetime.combine(d1_date(signup_at),time.min,tzinfo=GAME_TIMEZONE)
    row=connection.execute(text("""
        WITH attempts AS (
            SELECT a.*,sum((a.result<>'loss')::int) OVER(ORDER BY a.ended_at,a.attempted_at,a.stage_attempt_id) grp
            FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid AND a.ended_at>=:signup AND a.ended_at<:cutoff
        ), streaks AS (SELECT count(*) n FROM attempts WHERE result='loss' GROUP BY grp),
        growth AS (SELECT * FROM ops.growth_events WHERE user_id=:uid AND growth_type<>'breakthrough'
            AND occurred_at>=:signup AND occurred_at<:cutoff),
        crashes AS (SELECT * FROM ops.crash_events WHERE user_id=:uid AND occurred_at>=:signup AND occurred_at<:cutoff)
        SELECT u.signup_at,
            EXISTS(SELECT 1 FROM attempts a WHERE a.result='win' AND NOT EXISTS(
                SELECT 1 FROM ops.stage_attempts p JOIN ops.sessions s USING(session_id)
                WHERE s.user_id=:uid AND p.stage_id=a.stage_id AND p.result='win'
                AND (p.ended_at,p.stage_attempt_id)<(a.ended_at,a.stage_attempt_id))) new_stage_clear,
            (SELECT count(*) FROM attempts WHERE result='loss') losses,
            coalesce((SELECT max(n) FROM streaks),0) max_loss_streak,
            coalesce((SELECT power_before FROM growth ORDER BY occurred_at,growth_event_id LIMIT 1),0) regular_growth_before,
            coalesce((SELECT sum(power_delta) FROM growth),0) regular_growth_delta,
            EXISTS(SELECT 1 FROM ops.user_characters uc JOIN ops.characters ch USING(character_id)
                WHERE uc.user_id=:uid AND uc.acquired_at>=:signup AND uc.acquired_at<:cutoff AND ch.rarity=5 AND ch.character_code<>'ADENA') general_five,
            EXISTS(SELECT 1 FROM ops.user_characters uc JOIN ops.characters ch USING(character_id)
                WHERE uc.user_id=:uid AND uc.acquired_at>=:signup AND uc.acquired_at<:cutoff AND ch.character_code='ADENA') adena,
            EXISTS(SELECT 1 FROM ops.payments WHERE user_id=:uid AND status='succeeded' AND paid_at>=:signup AND paid_at<:cutoff) successful_payment,
            (SELECT count(*) FROM crashes) crashes,
            (SELECT count(*) FROM crashes WHERE reconnected_at IS NULL OR reconnected_at>=:cutoff) unreconnected_crashes,
            (SELECT count(*)>=5 FROM attempts WHERE stage_id=4 AND result='loss') long_stay
        FROM ops.users u WHERE u.user_id=:uid
    """),dict(uid=user_id,signup=signup_at,cutoff=cutoff)).mappings().one()
    if row['signup_at']!=signup_at:
        raise ValueError('D1 signup does not match the actual user')
    return {key:value for key,value in row.items() if key!='signup_at'}
