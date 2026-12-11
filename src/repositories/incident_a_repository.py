"""사건 A의 실제 종료 prefix만 집계한다. 원장/거래 제어/과거 추정은 없다."""
from sqlalchemy import text


def fetch_incident_a_experience(connection, user_id, rule, as_of):
    """Stage Attempt/Session SELECT 집계. 미래 종료·다른 사건 대상은 제외한다."""
    values = dict(uid=user_id, stage=rule["target_stage_id"], start=rule["starts_at"],
                  end=rule["ends_at"], platform=rule["target_platform"],
                  version=rule["target_version_id"], at=as_of)
    return connection.execute(text("""
        WITH known AS (
            SELECT a.*,s.platform,s.game_version_id FROM ops.stage_attempts a
            JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid AND a.stage_id=:stage AND a.ended_at<=:at
        ), last_clear AS (SELECT max(ended_at) at FROM known WHERE result='win')
        SELECT count(*) FILTER(WHERE result='loss') AS stage_losses,
            count(*) FILTER(WHERE result='loss' AND attempted_at>=:start
                AND (CAST(:end AS timestamptz) IS NULL OR attempted_at<:end)
                AND (CAST(:platform AS varchar) IS NULL OR platform=:platform)
                AND (CAST(:version AS integer) IS NULL OR game_version_id=:version)) AS affected_losses,
            min(attempted_at) FILTER(WHERE (SELECT at FROM last_clear) IS NULL
                OR attempted_at>=(SELECT at FROM last_clear)) AS known_uncleared_since
        FROM known
    """), values).mappings().one()


def save_incident_a_difficulty_cs(connection, user_id, stage_attempt_id, rule, occurred_at):
    """실제 두 번째 사건 패배를 검증하고 difficulty CS를 한 번 저장한다.

    users 잠금 및 Stage/Session/CS SELECT, cs_tickets INSERT만 수행한다.
    Stage Attempt FK가 없는 스키마에서는 사용자·Stage·정확한 종료 시각으로
    원인 전투를 조회할 수 있다. 숨겨진 incident code를 CS 본문에 노출하지 않는다.
    호출자의 사용자 transaction에 참여하며 내부 commit/rollback은 없다.
    """
    connection.execute(text("SELECT user_id FROM ops.users WHERE user_id=:uid FOR UPDATE"), dict(uid=user_id)).scalar_one()
    record = connection.execute(text("""
        SELECT a.stage_id,a.result,a.ended_at,a.attempted_at,s.platform,s.game_version_id
        FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
        WHERE a.stage_attempt_id=:aid AND s.user_id=:uid
    """), dict(aid=stage_attempt_id, uid=user_id)).mappings().one()
    if (record["stage_id"] != rule["target_stage_id"] or record["result"] != "loss"
            or record["ended_at"] != occurred_at or record["attempted_at"] < rule["starts_at"]
            or rule["ends_at"] is not None and record["attempted_at"] >= rule["ends_at"]
            or rule["target_platform"] is not None and record["platform"] != rule["target_platform"]
            or rule["target_version_id"] is not None and record["game_version_id"] != rule["target_version_id"]
            or fetch_incident_a_experience(connection,user_id,rule,occurred_at)["affected_losses"] != 2):
        raise ValueError("difficulty CS requires the actual second incident A loss")
    values = dict(uid=user_id, stage=rule["target_stage_id"], at=occurred_at)
    previous = connection.execute(text("""
        SELECT cs_ticket_id FROM ops.cs_tickets WHERE user_id=:uid AND category='difficulty'
            AND related_stage_id=:stage AND created_at=:at
    """), values).scalar_one_or_none()
    if previous is not None:
        return previous
    return connection.execute(text("""
        INSERT INTO ops.cs_tickets(user_id,created_at,category,subject,content,status,related_stage_id)
        VALUES(:uid,:at,'difficulty','1-4에서 진행이 막혔습니다',
            '1-4에서 반복해서 패배했습니다. 권장 전투력이 높아져 진행하기 어렵습니다. 확인 부탁드립니다.',
            'open',:stage) RETURNING cs_ticket_id
    """), values).scalar_one()
