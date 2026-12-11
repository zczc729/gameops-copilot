"""새 신규 cohort의 과거 D1: 첫날 저장 → 판정 → 이후 이력. 기존 행 수정 없음."""
from datetime import datetime, time, timedelta

from src.generation_config import GAME_TIMEZONE
from src.generators.d1_generator import d1_date
from src.generators.initial_user_generator import generate_initial_user_character_data,build_initial_user_character_id_by_character_id
from src.generators.stage_attempt_generator import (
    determine_initial_cleared_stage_ids,generate_initial_stage_clear_times,
    determine_initial_stage_user_power,generate_initial_stage_attempt_history,
    generate_initial_stage_party_member_records,
)
from src.generators.session_generator import generate_initial_stage_session_records,generate_session_records_for_user
from src.models.session_models import SessionUserProfile
from src.repositories.session_repository import insert_initial_stage_session_records,insert_session_records
from src.repositories.user_character_repository import insert_initial_user_character_records
from src.repositories.stage_attempt_repository import insert_stage_attempt_records,insert_stage_party_member_records
from src.services.d1_service import decide_d1_login_with_connection


def _save_stage_phase(connection, user, history, versions, owned, acquired, mapping, rng):
    """기존 historical Session/Attempt/Party 저장 participant들을 그대로 사용한다."""
    records=generate_initial_stage_session_records(user.user_id,user.platform,history,versions)
    sessions=insert_initial_stage_session_records(connection,records)
    ids=insert_stage_attempt_records(connection,history,sessions)
    parties=generate_initial_stage_party_member_records(ids,history,owned,acquired,mapping,rng)
    insert_stage_party_member_records(connection,parties)
    return records


def _generate_stages(stage_ids, anchors, period_start, user, configs, rng):
    """원래 Stage 최초 클리어 생성기를 사용한다. 승패·횟수·확률은 바꾸지 않는다."""
    history=[]
    for stage_id,at in zip(stage_ids,anchors):
        config=configs[stage_id]
        power=determine_initial_stage_user_power(user.current_power,config,rng)
        history.extend(generate_initial_stage_attempt_history(stage_id,period_start,at,user.player_type,power,config,rng))
        period_start=at
    return history


def generate_and_save_new_user_d1_history(connection, user, analysis_start, stage_configs, characters, versions, rng):
    """관측 전 D1이 완전히 닫히는 신규 사용자만 새 bootstrap에서 계획한다.

    D1을 제외한 최소 진행 이력을 먼저 날짜 계획한다. 그중 가입일 부분만 실제
    생성/저장하고 D1을 판정한다. D1 정상 Session은 원래 Session 생성기를 쓴다.
    이후 Stage 이력은 D2부터 실제 D1 Session 종료 뒤에 생성한다. 미래 결과를
    첫날 보정에 사용하지 않으며 저장된 과거 행의 이동/수정은 하지 않는다.
    """
    day=d1_date(user.signup_at)
    cutoff=datetime.combine(day,time.min,tzinfo=GAME_TIMEZONE)
    if cutoff>=analysis_start or day+timedelta(days=1)>analysis_start.astimezone(GAME_TIMEZONE).date():
        raise ValueError('historical D1 requires a fully covered D1 day')
    stage_ids=determine_initial_cleared_stage_ids(user.current_stage_id,False,stage_configs)
    # Remove D1 from the planning horizon before any decision. Age-two users'
    # required initial proof therefore fits Day0 or fails closed; never move an
    # event into Day0 after a negative draw to repair initial progress.
    anchors=generate_initial_stage_clear_times(user.signup_at,analysis_start-timedelta(days=1),len(stage_ids),rng)
    day0_anchors=[at for at in anchors if at<cutoff]
    first_ids=stage_ids[:len(day0_anchors)]
    first=_generate_stages(first_ids,day0_anchors,user.signup_at,user,stage_configs,rng)
    # The bound-only record below is an acquisition deadline, never a stored
    # battle/experience: ensure a future required 3-person Party can exist.
    acquisition_bounds=first or ([{'attempted_at':cutoff}] if stage_ids else [])
    char_records,owned,acquired=generate_initial_user_character_data(user.user_id,user.signup_at,
        cutoff-timedelta(microseconds=1),user.current_power,acquisition_bounds,characters,rng)
    actual_ids=insert_initial_user_character_records(connection,char_records)
    mapping=build_initial_user_character_id_by_character_id(owned,actual_ids)
    first_sessions=_save_stage_phase(connection,user,first,versions,owned,acquired,mapping,rng)
    decision=decide_d1_login_with_connection(connection,user.user_id,user.signup_at,user.player_type,rng,
        user.login_probability,user.login_probability,{})
    occupied=[(r['started_at'],r['ended_at'],0) for r in first_sessions]
    occupied.append((analysis_start,datetime.max.replace(tzinfo=GAME_TIMEZONE),0))
    sessions=generate_session_records_for_user(
        user_profile=SessionUserProfile(user.user_id,user.platform,user.player_type,user.login_probability,user.random_seed),
        start_date=day,end_date=day,game_versions=versions,rng=rng,
        login_probability_override=decision.probability,login_decision_override=decision.is_login,
        existing_session_timings=occupied,calendar_day_only=True)
    insert_session_records(connection,sessions)
    remaining=stage_ids[len(first_ids):]
    if remaining:
        begin=max([cutoff+timedelta(days=1)]+[r['ended_at'] for r in sessions])
        anchors=generate_initial_stage_clear_times(begin,analysis_start,len(remaining),rng)
        tail=_generate_stages(remaining,anchors,begin,user,stage_configs,rng)
        _save_stage_phase(connection,user,tail,versions,owned,acquired,mapping,rng)
    return decision
