from sqlalchemy import insert, text, update
from sqlalchemy.engine import Connection
from datetime import datetime

from src.database import engine
from src.db_tables import (
    sessions,
)
from src.models.session_models import GameVersion, SessionUserProfile


def fetch_users_with_profiles() -> list[SessionUserProfile]:
    """세션 생성에 필요한 사용자와 내부 행동 프로필을 조회한다.

    ``ops.users``와 ``simulation.user_profiles``에 모두 존재하는 사용자를
    사용자 ID 오름차순으로 조회한다.

    내부 engine.connect()에서 읽기 transaction을 사용하고 연결을 닫는다. RNG나 DB 변경은 없다.

    Returns:
        사용자 ID, 플랫폼, 플레이 성향, 로그인 확률, 사용자별 난수 seed를
        담은 ``SessionUserProfile`` 목록. 조회 결과가 없으면 빈 목록.

    Raises:
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """

    query = text(
        """
        SELECT
            u.user_id,
            u.platform,
            p.player_type,
            p.login_probability,
            p.random_seed
        FROM ops.users AS u
        JOIN simulation.user_profiles AS p
          ON p.user_id = u.user_id
        ORDER BY u.user_id ASC
        """
    )

    with engine.connect() as connection:
        result = connection.execute(query)
        rows = result.mappings().all()

    profiles: list[SessionUserProfile] = []

    for row in rows:
        profile = SessionUserProfile(
            user_id=row["user_id"],
            platform=row["platform"],
            player_type=row["player_type"],
            login_probability=float(row["login_probability"]),
            random_seed=row["random_seed"],
        )
        profiles.append(profile)

    return profiles


def fetch_game_versions() -> list[GameVersion]:
    """세션 생성에 사용할 운영 배포 게임 버전을 조회한다.

    내부 engine.connect()로 ops.game_versions를 SELECT하고 연결을 닫는다. DB 변경이나 transaction
    commit은 없다.

    Returns:
        ``production`` 채널 버전을 플랫폼과 배포 시각 오름차순으로 담은
        ``GameVersion`` 목록. ``retired_at``이 없는 버전은 해당 값이
        ``None``이다.

    Raises:
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """

    query = text(
        """
        SELECT
            game_version_id,
            platform,
            version_name,
            released_at,
            retired_at
        FROM
            ops.game_versions
        WHERE
            release_channel = 'production'
        ORDER BY
            platform ASC,
            released_at ASC
        """
    )

    with engine.connect() as connection:
        result = connection.execute(query)
        rows = result.mappings().all()

    versions: list[GameVersion] = []

    for row in rows:
        version = GameVersion(
            game_version_id=row['game_version_id'],
            platform=row['platform'],
            version_name=row['version_name'],
            released_at=row['released_at'],
            retired_at=row['retired_at']
        )
        versions.append(version)

    return versions


def insert_session_records(
    connection: Connection,
    session_records: list[dict[str, object]],
) -> list[int]:
    """Insert session records in bulk using a caller-owned connection.

    The returned ``session_id`` values correspond to the input order. This
    function participates in the caller's transaction and does not commit or
    roll it back directly.

    INSERT 대상은 ops.sessions이며 RNG는 사용하지 않는다.

    Args:
        connection: SQLAlchemy connection whose transaction is managed by the
            calling save operation.
        session_records: Session dictionaries containing ``user_id``,
            ``game_version_id``, ``platform``, ``started_at``, ``ended_at``,
            and ``end_reason``.

    Returns:
        Generated ``session_id`` values in input order. Returns ``[]`` for
        empty input without accessing the database.

    Raises:
        SQLAlchemyError: The bulk insert or generated-ID retrieval failed.
    """

    if not session_records:
        return []

    query = insert(sessions).returning(
        sessions.c.session_id,
        sort_by_parameter_order=True
    )

    session_ids = connection.execute(query, session_records).scalars().all()

    return session_ids


def insert_initial_stage_session_records(
    connection: Connection,
    session_records: list[dict[str, object]],
) -> list[int]:
    """외부 트랜잭션에서 과거 스테이지 세션을 순서대로 저장한다.

    ``RETURNING session_id``로 수집한 ID는 입력 순서에 대응한다.
    전달받은 연결의 트랜잭션을 직접 commit하거나 rollback하지 않는다.

    INSERT 대상은 ops.sessions이며 RNG는 사용하지 않는다.

    Args:
        connection: 상위 저장 작업이 트랜잭션을 관리하는 SQLAlchemy 연결.
        session_records: 입력 순서대로 저장할 과거 스테이지 세션 레코드.

    Returns:
        입력 순서에 대응하는 생성된 ``session_id`` 목록. 입력이 비어 있으면
        데이터베이스에 접근하지 않고 빈 목록.

    Raises:
        SQLAlchemyError: INSERT 또는 생성 ID 조회가 실패한 경우.
    """

    if not session_records:
        return []

    query = text(
        """
            INSERT INTO ops.sessions (
                user_id,
                game_version_id,
                platform,
                started_at,
                ended_at,
                end_reason
            )
            VALUES (
                :user_id,
                :game_version_id,
                :platform,
                :started_at,
                :ended_at,
                :end_reason
            )
            RETURNING session_id
            """
    )

    session_ids = []

    for session_record in session_records:
        session_id = connection.execute(query, session_record).scalar_one()

        session_ids.append(session_id)

    return session_ids


def update_session_after_crash(
    connection: Connection,
    session_id: int,
    crashed_at: datetime,
) -> None:
    """외부 Connection에서 Session을 crashed_at/end_reason=crash로 UPDATE한다.

    session_id가 없으면 ValueError이며 DB 예외는 전파한다. 시각이 실제 도전 종료와
    일치하고 시작보다 늦은지 검증하는 책임은 호출자에게 있다. commit/rollback은
    수행하지 않으며 성공하면 None을 반환한다.

    UPDATE 대상은 ops.sessions이며 관련 Crash 지연 제약의 확정은 호출자의 commit에서 이뤄진다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        session_id: 이벤트가 속한 실제 Session ID.
        crashed_at: 실제 강제 종료 시각.

    Raises:
        ValueError: 대상 Session이 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        update(sessions)
        .where(sessions.c.session_id == session_id)
        .values(
            ended_at=crashed_at,
            end_reason="crash",
        )
    )

    result = connection.execute(query)

    if result.rowcount == 0:
        raise ValueError(f"session_id {session_id} not found")
