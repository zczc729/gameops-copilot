from typing import Sequence

from sqlalchemy import text, select
from sqlalchemy.engine import Connection

from src.database import engine
from src.generation_config import ANALYSIS_START
from src.models.user_models import GeneratedUser
from src.db_tables import user_profiles


def sync_user_last_login_with_connection(connection: Connection, user_id: int) -> None:
    """저장된 실제 Session으로 마지막 접속 상태를 같은 사용자 transaction에 반영한다.

    취소된 메모리 후보는 사용하지 않는다. 과거 이력과 기간 밖 직접 재접속도
    실제 INSERT된 경우에만 포함하며, Session이 없으면 NULL을 유지한다.
    RNG 및 자체 commit/rollback은 없고 실패는 호출자에게 전파한다.
    """
    connection.execute(text("""
        UPDATE ops.users AS u
        SET last_login_at = latest.started_at
        FROM (
            SELECT MAX(started_at) AS started_at
            FROM ops.sessions WHERE user_id = :user_id
        ) AS latest
        WHERE u.user_id = :user_id
          AND u.last_login_at IS DISTINCT FROM latest.started_at
    """), {"user_id": user_id})


def fetch_user_current_power(
    connection: Connection,
    user_id: int,
) -> int:
    """사용자의 현재 전투력을 조회한다.

    ops.users만 SELECT하며 외부 transaction을 관리하거나 DB 상태를 변경하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        사용자 행의 current_power 정수 값.

    Raises:
        NoResultFound: 대상 사용자가 없는 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = text("""
            SELECT current_power
            FROM ops.users
            WHERE user_id = :user_id
        """)

    current_user_power = connection.execute(query, {"user_id": user_id}).scalar_one()

    return int(current_user_power)


def reset_generated_user_data() -> None:
    """사용자와 이를 참조하는 합성 데이터를 CASCADE 방식으로 초기화한다.

    ``ops.users``를 ``RESTART IDENTITY CASCADE``로 비우므로 사용자 ID
    sequence와 사용자 참조 로그가 함께 제거된다. 기준 정보와 사건 시드는
    직접 삭제하지 않는다. 이 함수가 engine.begin() transaction을 소유하며
    context manager가 commit 또는 예외 시 rollback을 처리한다.

    Raises:
        SQLAlchemyError: TRUNCATE 또는 트랜잭션 처리가 실패한 경우.
    """
    print("주의: ops.users를 참조하는 모든 합성 로그가 함께 삭제됩니다.")

    with engine.begin() as connection:
        connection.execute(text("""
                TRUNCATE TABLE ops.users
                RESTART IDENTITY
                CASCADE
                """))


def ensure_users_table_is_empty() -> None:
    """새 사용자 저장 전에 ``ops.users``가 비어 있는지 확인한다.

    내부 engine.connect()로 읽기 transaction을 사용하고 연결을 닫는다. 초기화나 DB 변경은 수행하지 않는다.

    Raises:
        RuntimeError: 기존 사용자가 한 명 이상 존재하는 경우.
        SQLAlchemyError: 사용자 수 조회가 실패한 경우.
    """
    with engine.connect() as connection:
        existing_count = connection.execute(
            text("SELECT COUNT(*) FROM ops.users")
        ).scalar_one()

    if existing_count > 0:
        raise RuntimeError(
            "ops.users에 기존 데이터가 있습니다. "
            "전체 합성 데이터를 초기화하려면 --reset 옵션을 사용하세요."
        )


def save_users(users: Sequence[GeneratedUser]) -> None:
    """생성된 사용자와 내부 프로필을 한 트랜잭션으로 저장한다.

    사용자 현재 상태는 ``ops.users``에, 플레이·결제 성향과 확률·seed는
    ``simulation.user_profiles``에 같은 사용자 ID로 삽입한다. 삽입 후
    ``ops.users``의 identity sequence를 최대 사용자 ID에 맞춘다. 입력
    사용자 객체는 변경하지 않는다. 이 함수가 engine.begin() transaction을
    소유하며 사용자·프로필·sequence 변경의 commit/rollback을 함께 처리한다.

    Args:
        users: 저장할 ``GeneratedUser`` 시퀀스.

    Raises:
        SQLAlchemyError: 사용자·프로필 삽입, 제약조건 검사, sequence 동기화
            또는 트랜잭션 처리가 실패한 경우.
    """
    user_rows = [
        {
            "user_id": user.user_id,
            "signup_at": user.signup_at,
            "platform": user.platform,
            "account_level": user.account_level,
            "current_power": user.current_power,
            "current_stage_id": user.current_stage_id,
            "account_exp_total": user.account_exp_total,
            "created_at": ANALYSIS_START,
            "updated_at": ANALYSIS_START,
        }
        for user in users
    ]

    profile_rows = [
        {
            "user_id": user.user_id,
            "player_type": user.player_type,
            "payer_profile": user.payer_profile,
            "login_probability": user.login_probability,
            "failure_sensitivity": user.failure_sensitivity,
            "crash_sensitivity": user.crash_sensitivity,
            "random_seed": user.random_seed,
        }
        for user in users
    ]

    insert_users_sql = text("""
        INSERT INTO ops.users (
            user_id,
            signup_at,
            platform,
            account_level,
            account_exp_total,
            current_power,
            current_stage_id,
            last_login_at,
            created_at,
            updated_at
        )
        VALUES (
            :user_id,
            :signup_at,
            :platform,
            :account_level,
            :account_exp_total,
            :current_power,
            :current_stage_id,
            NULL,
            :created_at,
            :updated_at
        )
        """)

    insert_profiles_sql = text("""
        INSERT INTO simulation.user_profiles (
            user_id,
            player_type,
            payer_profile,
            login_probability,
            failure_sensitivity,
            crash_sensitivity,
            random_seed
        )
        VALUES (
            :user_id,
            :player_type,
            :payer_profile,
            :login_probability,
            :failure_sensitivity,
            :crash_sensitivity,
            :random_seed
        )
        """)

    with engine.begin() as connection:
        connection.execute(insert_users_sql, user_rows)
        connection.execute(insert_profiles_sql, profile_rows)

        connection.execute(text("""
                SELECT SETVAL(
                    PG_GET_SERIAL_SEQUENCE(
                        'ops.users',
                        'user_id'
                    ),
                    (
                        SELECT MAX(user_id)
                        FROM ops.users
                    ),
                    TRUE
                )
                """))


def fetch_user_payer_profile_with_connection(
    connection: Connection,
    user_id: int,
) -> str:
    """외부 Connection으로 원본 결제 성향을 한 번 읽는다.

    simulation.user_profiles만 SELECT하며 계산 결제 등급과 구분한다.
    프로필이 없으면 scalar_one()의 NoResultFound를 전파하고 non_payer로
    대체하지 않는다. RNG, DB write와 transaction 관리는 수행하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        프로필에 저장된 원본 payer_profile.

    Raises:
        NoResultFound: 대상 사용자의 프로필 행이 없는 경우.
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = select(user_profiles.c.payer_profile).where(
        user_profiles.c.user_id == user_id
    )

    return connection.execute(query).scalar_one()
