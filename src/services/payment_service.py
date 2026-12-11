import random
from datetime import datetime
from typing import Optional, cast

from sqlalchemy.engine import Connection

from src.generators.payment_generator import (
    determine_seven_day_payment_count,
    filter_available_payment_products,
    filter_payment_products_by_release_time,
    generate_payment_provider_reference,
    generate_payment_record,
    generate_payment_times_for_period,
    select_payment_product_id,
    select_payment_product_type,
)
from src.models.payment_models import PreparedPaymentRecord
from src.repositories.payment_repository import (
    PAYMENT_GRANT_RESOURCE_TYPES,
    fetch_active_payment_products,
    fetch_latest_payment_grant_resource_time,
    fetch_payment_product_grants,
    fetch_payment_product_price,
    fetch_payment_product_for_save,
    fetch_payment_session_for_save,
    fetch_user_payment_session_timings,
    fetch_user_successfully_purchased_product_ids,
    insert_payment,
    insert_payment_grant_resource_transactions,
)


def select_payment_product_for_user(
    connection: Connection,
    user_id: int,
    payer_profile: str,
    paid_at: datetime,
    rng: random.Random,
) -> int:
    """활성 상품과 성공 결제 이력으로 사용자가 구매할 상품 ID를 선택한다.

    같은 Connection으로 활성 상품과 구매 이력을 조회한 뒤 반복 구매 불가
    상품을 제외하고 paid_at 기준 출시 필터를 적용한다. 외부 RNG를 상품 유형 선택,
    실제 상품 ID 선택 순서로
    전달한다. 결제 생성·저장·재화 지급과 transaction 관리는 수행하지 않는다.
    조회 및 선택 오류는 호출자에게 전파한다.

    Args:
        connection: 호출자가 관리하는 PostgreSQL Connection.
        user_id: 성공 결제 이력을 조회할 사용자 ID.
        payer_profile: 상품 선택 가중치가 설정된 low/middle/high 성향.
        paid_at: 출시일 필터를 적용할 timezone-aware 결제 시각.
        rng: 유형과 상품 선택에 공유할 외부 난수 생성기.

    Returns:
        선택된 product_id.

    Raises:
        ValueError: naive 결제 시각, 지원하지 않는 성향이나 구매 가능한 후보 없음 등
            Generator의 상품 선택 조건을 만족하지 않는 경우.
        SQLAlchemyError: ops.products/ops.payments 조회가 실패한 경우.
    """
    if paid_at.tzinfo is None or paid_at.utcoffset() is None:
        raise ValueError("paid_at must be a timezone-aware datetime")

    active_products = fetch_active_payment_products(
        connection=connection,
    )

    purchased_product_ids = fetch_user_successfully_purchased_product_ids(
        connection=connection,
        user_id=user_id,
    )

    return _select_payment_product_from_catalog(
        active_products=active_products,
        purchased_product_ids=purchased_product_ids,
        payer_profile=payer_profile,
        paid_at=paid_at,
        rng=rng,
    )


def _select_payment_product_from_catalog(
    active_products: list[dict[str, object]],
    purchased_product_ids: set[int],
    payer_profile: str,
    paid_at: datetime,
    rng: random.Random,
    required_product_type: Optional[str] = None,
    required_product_code: Optional[str] = None,
) -> int:
    """조회한 후보와 구매/예약 집합으로 상품 ID를 선택한다. DB write는 없다.

    활성 상품은 caller가 제공한다. 비반복 구매·출시 필터 뒤 선택적 유형/코드
    제약을 모두 적용하고 기존 외부 RNG로 유형 → diamond ID 순서로 선택한다.
    제약이 없으면 기존 후보와 RNG 소비를 그대로 유지한다.
    입력 집합을 바꾸거나 예약을 추가하지 않으며, 예약 추가는 준비 caller의 책임이다.

    Args:
        active_products: caller가 활성 여부를 필터링한 상품 목록.
        purchased_product_ids: 성공 구매 및 이번 준비에서 예약한 상품 ID 집합.
        payer_profile: 기존 상품 선택 가중치를 사용할 low/middle/high 성향.
        paid_at: 출시 시각과 비교할 timezone-aware 결제 시각.
        rng: 기존 유형 및 diamond 상품 선택에 공유할 외부 난수 생성기.
        required_product_type: 지정 시 해당 유형만 허용하며 None이면 제한하지 않는다.
        required_product_code: 지정 시 해당 코드만 허용하며 None이면 제한하지 않는다.

    Returns:
        구매 조건과 지정한 모든 제약을 만족하는 product_id.

    Raises:
        ValueError: 제약을 만족하는 구매 가능 상품이 없는 경우. 대체 상품은 선택하지
            않는다. 미지원 성향·가중치 등 기존 Generator의 선택 오류도 그대로 전파한다.
    """
    available_products = filter_available_payment_products(
        active_products=active_products,
        purchased_product_ids=purchased_product_ids,
    )

    filtered_products = filter_payment_products_by_release_time(
        available_products=available_products,
        paid_at=paid_at,
    )

    if required_product_type is not None or required_product_code is not None:
        filtered_products = [
            product
            for product in filtered_products
            if (required_product_type is None or product["product_type"] == required_product_type)
            and (required_product_code is None or product["product_code"] == required_product_code)
        ]
        if not filtered_products:
            raise ValueError(
                "No available payment product matches constraints: "
                f"product_type={required_product_type!r}, product_code={required_product_code!r}"
            )

    available_product_types = {
        cast(str, product["product_type"]) for product in filtered_products
    }

    product_type = select_payment_product_type(
        payer_profile=payer_profile,
        available_product_types=available_product_types,
        rng=rng,
    )

    product_id = select_payment_product_id(
        payer_profile=payer_profile,
        product_type=product_type,
        available_products=filtered_products,
        rng=rng,
    )

    return product_id


def prepare_payment_records_with_connection(
    connection: Connection,
    user_id: int,
    payer_profile: str,
    payment_times: list[tuple[datetime, int]],
    payment_sequence_start: int,
    rng: random.Random,
    required_first_product_type: Optional[str] = None,
    required_first_product_code: Optional[str] = None,
) -> list[PreparedPaymentRecord]:
    """외부의 시각/Session 계획에 상품·가격·지급량을 확정하며 저장하지 않는다.

    ops.sessions/products/payments를 같은 Connection으로 한 번씩 SELECT한다.
    저장된 사용자 Session 범위를 검증한 뒤 시각순으로 기존 상품 선택 규칙을
    적용한다. 같은 시각은 입력 순서를 유지한다. 가격과 네 지급량은 활성 상품
    조회 결과에서 가져와 추가 조회/재추첨 없이 불변 record에 복사한다.
    선택적 상품 제약은 정렬된 첫 결제에만 적용하며 이후 결제는 기존 규칙으로
    선택한다. 제약이 없으면 기존 선택 호출과 RNG 소비를 그대로 유지한다.

    성공 구매 집합을 복사하여 이번 호출의 비반복 상품만 로컬 예약한다. 예약은
    DB/외부 상태를 바꾸지 않으므로 Crash로 record를 버리면 다음 호출에 남지
    않는다. 다음 Session을 준비하기 전 살아남은 이전 결제를 저장해야 한다.
    여러 미저장 목록 사이의 예약이나 동시 writer를 조정하는 기능은 아니다.

    순번은 시각순으로 payment_sequence_start부터 부여한다. caller는 성공 횟수와
    별개로 입력 전체의 순번을 선점하고 취소/실패 시 재사용하지 않아야 한다.
    다음 시작값은 payment_sequence_start + len(payment_times) 이상이어야 한다.
    기존 provider_reference 형식을 재사용하며 사용자별 중복 없는 순번 할당은
    caller 책임이다. DB의 기존 참조값 중복 검사는 하지 않는다.

    이 단계의 Session 종료는 Stage 전 예정 종료일 수 있다. 실제 Crash 확정 후
    통합 원장이 종료 이후 record와 Crash 정각 record를 취소하고, 저장 함수가
    실제 Session 범위를 다시 검증한다. 준비 자체는 성공 결제가 아니다.
    준비는 목표/실제 횟수를 변경하지 않는다. 결제 발생 확률/횟수/시각도 추첨하지
    않는다. 외부 RNG는 시각순 상품 유형 → diamond 상품 선택에만 사용한다.
    빈 계획은 제약 유무와 관계없이 DB/RNG 없이 []이며 결제를 추가하지 않는다.
    제약 없는 non_payer의 비어 있지 않은 계획은 기존 상품 Generator의 미지원 성향
    오류를 그대로 전파한다.

    Args:
        connection: 호출자가 소유한 Connection과 사용자 transaction.
        user_id: 양의 정수 사용자 ID.
        payer_profile: 상품 가중치가 정의된 low/middle/high 성향.
        payment_times: 외부에서 정한 (aware 결제 시각, 양의 정수 Session ID) 목록.
            같은 Session/시각의 복수 결제를 허용하며 입력 목록은 변경하지 않는다.
        payment_sequence_start: 1 이상의 정수 예약 순번 시작값. 취소분도 소비한다.
        rng: 상품 선택에 공유하는 기존 RNG. 새 Random을 생성하지 않는다.
        required_first_product_type: 시각순 첫 결제의 상품 유형 제약. None이면 제한하지 않는다.
        required_first_product_code: 시각순 첫 결제의 상품 코드 제약. None이면 제한하지 않는다.

    Returns:
        시각순 PreparedPaymentRecord 목록. 성공 상태나 payment_id는 아직 없다.

    Raises:
        ValueError: ID/순번/시각/Session 범위/상품 후보/가격/지급량 조건 위반.
            후보 소진 시 기존 선택 오류를 전파하며 대체 상품이나 부분 결과는 없다.
        SQLAlchemyError: 조회 실패. 예외 전에 소비한 RNG는 되돌리지 않는다.
            INSERT/UPDATE/DELETE와 transaction 관리는 일절 수행하지 않는다.
    """
    if not payment_times:
        return []
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id must be a positive integer")
    if (
        isinstance(payment_sequence_start, bool)
        or not isinstance(payment_sequence_start, int)
        or payment_sequence_start < 1
    ):
        raise ValueError("payment_sequence_start must be a positive integer")
    for paid_at, session_id in payment_times:
        if (
            not isinstance(paid_at, datetime)
            or paid_at.tzinfo is None
            or paid_at.utcoffset() is None
        ):
            raise ValueError("paid_at must be a timezone-aware datetime")
        if (
            isinstance(session_id, bool)
            or not isinstance(session_id, int)
            or session_id <= 0
        ):
            raise ValueError("session_id must be a positive integer")

    ordered_times = sorted(payment_times, key=lambda timing: timing[0])
    actual_timings = fetch_user_payment_session_timings(
        connection=connection,
        user_id=user_id,
        session_ids=list(dict.fromkeys(session_id for _, session_id in ordered_times)),
    )
    ranges_by_id = {
        session_id: (started_at, ended_at)
        for started_at, ended_at, session_id in actual_timings
    }
    for paid_at, session_id in ordered_times:
        started_at, ended_at = ranges_by_id[session_id]
        if not started_at <= paid_at <= ended_at:
            raise ValueError("payment falls outside stored session time")

    active_products = fetch_active_payment_products(connection=connection)
    products_by_id = {
        cast(int, product["product_id"]): product for product in active_products
    }
    purchased_or_reserved_ids = set(
        fetch_user_successfully_purchased_product_ids(
            connection=connection,
            user_id=user_id,
        )
    )
    prepared: list[PreparedPaymentRecord] = []
    for sequence, (paid_at, session_id) in enumerate(
        ordered_times, start=payment_sequence_start
    ):
        provider_reference = generate_payment_provider_reference(
            user_id=user_id,
            paid_at=paid_at,
            payment_sequence=sequence,
        )
        product_constraints: dict[str, str] = {}
        if sequence == payment_sequence_start:
            if required_first_product_type is not None:
                product_constraints["required_product_type"] = required_first_product_type
            if required_first_product_code is not None:
                product_constraints["required_product_code"] = required_first_product_code
        product_id = _select_payment_product_from_catalog(
            active_products=active_products,
            purchased_product_ids=purchased_or_reserved_ids,
            payer_profile=payer_profile,
            paid_at=paid_at,
            rng=rng,
            **product_constraints,
        )
        product = products_by_id[product_id]
        amount_krw = cast(int, product["price_krw"])
        # 기존 INSERT용 Generator의 ID/가격/참조값 검증만 재사용한다. 저장하지 않는다.
        generate_payment_record(
            user_id=user_id,
            product_id=product_id,
            amount_krw=amount_krw,
            paid_at=paid_at,
            provider_reference=provider_reference,
        )
        grants = {
            key: cast(int, product[key])
            for key in ("grant_diamonds", "grant_gold", "grant_material", "grant_tickets")
        }
        if any(value < 0 for value in grants.values()):
            raise ValueError("payment grants must be non-negative")
        prepared.append(
            PreparedPaymentRecord(
                user_id=user_id,
                session_id=session_id,
                paid_at=paid_at,
                payment_sequence=sequence,
                product_id=product_id,
                amount_krw=amount_krw,
                provider_reference=provider_reference,
                **grants,
            )
        )
        if product["is_repeatable"] is not True:
            purchased_or_reserved_ids.add(product_id)
    return prepared


def plan_user_payment_times_with_connection(
    connection: Connection,
    user_id: int,
    payment_count: int,
    session_timings: list[tuple[datetime, datetime, int]],
    rng: random.Random,
) -> list[tuple[datetime, int]]:
    """확정된 실제 Session에서 결제 시각만 계획하고 INSERT하지 않는다.

    횟수 결정은 caller 책임이다. 기존 Session 균등 선택·Session 내 uniform·
    시각순 정렬 규칙과 입력 후보 순서를 유지한다. 입력의 계획 시각 대신 DB의
    실제 범위(Crash 단축 포함)를 사용하며, 미저장 후보는 거부한다. 미래 Session을
    예측하거나 상품을 선점하지 않는다. RNG와 transaction은 caller와 공유한다.

    Args:
        connection: 호출자가 begin/commit/rollback을 관리하는 PostgreSQL 연결.
        user_id: Session 소유자의 정수 ID.
        payment_count: 음수가 아닌 정수 결제 횟수. 이 함수에서 추첨하지 않는다.
        session_timings: (시작 datetime, 종료 datetime, 정수 Session ID) 목록.
            ID와 후보 순서만 사용하며 실제 시각은 ops.sessions에서 다시 읽는다.
        rng: 결제마다 choice → uniform 순서로 사용하는 외부 RNG.

    Returns:
        시각순 (결제 datetime, 정수 Session ID) 목록. 0회면 DB·RNG 없이 [].

    Raises:
        ValueError: 음수 횟수, 양수 횟수의 빈 후보, 중복 ID 또는 실제 사용자의
            종료된 양의 길이 Session이 아닌 경우.
        SQLAlchemyError: Session 조회 실패. DB write는 수행하지 않는다.
    """
    if payment_count < 0:
        raise ValueError("payment_count must be non-negative")
    if payment_count == 0:
        return []
    actual_timings = fetch_user_payment_session_timings(
        connection=connection,
        user_id=user_id,
        session_ids=[session_id for _, _, session_id in session_timings],
    )
    return generate_payment_times_for_period(
        payment_count=payment_count,
        session_timings=actual_timings,
        rng=rng,
    )


def save_prepared_payment_with_connection(
    connection: Connection,
    prepared: PreparedPaymentRecord,
) -> int:
    """확정된 결제와 네 지급을 재추첨 없이 외부 transaction에 저장한다.

    준비 값의 유효성과 실제 Session 소유권/범위를 재검증한다. 정상 종료는
    ended_at 포함, Crash는 paid_at < ended_at만 허용한다. 사용자/Session 행을
    잠근 뒤 상품의 활성/출시/재구매 조건을 확인한다. 이 신규 경로의 같은 사용자
    저장은 기본 READ COMMITTED에서 직렬화된다. 다른 경로의 임의 writer나 더 높은
    격리 수준까지 조정하는 범용 원장은 아니다.

    상품은 공유 잠금으로 검증하며 가격은 준비 값을 그대로 INSERT해 기존 DB
    Trigger가 검사한다. 현재 master 지급량으로 준비 지급량을 바꾸지 않는다.
    참조값도 재생성하지 않으며 중복은 DB UNIQUE 제약에 맡긴다. 같은 지급 재화에
    더 늦은 거래가 이미 있으면 INSERT 전에 거부한다. 같은 시각은 허용하므로
    caller의 통합 원장에서 Payment를 해당 시각 성장 소비보다 먼저 호출해야 한다.

    ops.users/sessions/products/payments/resource_transactions를 SELECT하고
    ops.payments/resource_transactions를 INSERT한다. 기존 resource Trigger가
    user_resources/balance_after를 갱신한다. RNG나 성공 횟수 상태는 사용하지 않는다.

    Args:
        connection: caller가 관리하는 동일 사용자 Connection/transaction.
        prepared: 상품/가격/시각/참조값/지급량이 확정된 미저장 결제.

    Returns:
        실제 INSERT된 정수 payment_id. 반환만으로 commit 성공을 뜻하지 않는다.

    Raises:
        ValueError: 입력/Session/상품 조건 위반, 비반복 성공 구매 중복 또는 과거 지급.
        NoResultFound: 준비된 상품이 더 이상 존재하지 않는 경우.
        SQLAlchemyError: 조회/잠금/가격 Trigger/참조값 UNIQUE/지급 저장 실패.
            별도 Connection/transaction/savepoint, commit/rollback은 만들지 않는다.
            모든 예외를 전파하며 caller는 Payment와 이전 지급/활동까지 rollback해야 한다.
    """
    for name in ("user_id", "session_id", "product_id", "amount_krw", "payment_sequence"):
        value = getattr(prepared, name)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    if (
        not isinstance(prepared.paid_at, datetime)
        or prepared.paid_at.tzinfo is None
        or prepared.paid_at.utcoffset() is None
    ):
        raise ValueError("paid_at must be a timezone-aware datetime")
    if not isinstance(prepared.provider_reference, str):
        raise ValueError("provider_reference must be a string")
    grants = {key: getattr(prepared, key) for key in PAYMENT_GRANT_RESOURCE_TYPES}
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in grants.values()
    ):
        raise ValueError("payment grants must be non-negative integers")
    record = generate_payment_record(
        user_id=prepared.user_id,
        product_id=prepared.product_id,
        amount_krw=prepared.amount_krw,
        paid_at=prepared.paid_at,
        provider_reference=prepared.provider_reference,
    )
    started_at, ended_at, end_reason = fetch_payment_session_for_save(
        connection=connection, user_id=prepared.user_id, session_id=prepared.session_id,
    )
    if not started_at <= prepared.paid_at <= ended_at or (
        end_reason == "crash" and prepared.paid_at == ended_at
    ):
        raise ValueError("payment falls outside valid session time (Crash requires paid_at < ended_at)")

    product = fetch_payment_product_for_save(
        connection=connection, product_id=prepared.product_id,
    )
    if product["is_active"] is not True:
        raise ValueError("prepared payment product must be active")
    if not filter_payment_products_by_release_time([product], prepared.paid_at):
        raise ValueError("prepared payment product is not released at paid_at")
    if product["is_repeatable"] is not True:
        purchased_ids = fetch_user_successfully_purchased_product_ids(
            connection=connection, user_id=prepared.user_id,
        )
        if prepared.product_id in purchased_ids:
            raise ValueError("non-repeatable payment product has already been purchased successfully")

    latest_resource_time = fetch_latest_payment_grant_resource_time(
        connection=connection, user_id=prepared.user_id, grants=grants,
    )
    if latest_resource_time is not None and prepared.paid_at < latest_resource_time:
        raise ValueError("payment grant precedes an already saved transaction for the same resource")
    payment_id = insert_payment(connection=connection, record=record)
    insert_payment_grant_resource_transactions(
        connection=connection, user_id=prepared.user_id, payment_id=payment_id,
        grants=grants, occurred_at=prepared.paid_at, session_id=prepared.session_id,
    )
    return payment_id


def generate_and_save_payment_with_connection(
    connection: Connection,
    user_id: int,
    payer_profile: str,
    session_id: int,
    paid_at: datetime,
    payment_sequence: int,
    rng: random.Random,
) -> int:
    """단건 결제와 상품 재화 지급을 caller의 transaction에 함께 저장한다.

    횟수·Session·시각은 재추첨하지 않는다. 실제 Session 소유권/시간을 재검증한
    뒤 실행 시각과 성공 구매 이력으로 기존 상품 선택 함수를 호출한다.
    지급할 재화에 이미 더 늦은 거래가 있으면 INSERT 전에 거부한다. 이는
    Trigger의 과거 잔액 재계산이 아니며, caller는 이후 소비도 시간순으로 실행해야 한다.

    payment_id를 반환한다. commit/rollback/savepoint는 만들지 않으며 지급 중
    실패가 전파되면 caller가 결제와 이전 지급을 포함한 transaction을 rollback한다.

    ops.sessions/products/payments/resource_transactions를 조회하고,
    ops.payments와 ops.resource_transactions를 INSERT한다. 지급 Trigger가
    ops.user_resources를 갱신한다. payments에는 session_id 컬럼이 없으며
    지급 거래의 session_id와 payment 참조로 실제 Session을 연결한다.
    같은 시각의 기존 거래는 허용한다. 검사는 이후 다른 Service의 과거 소비나
    동시 writer를 막는 DB 제약이 아니며 과거 balance_after를 재계산하지 않는다.

    Args:
        connection: 호출자가 소유한 PostgreSQL Connection과 transaction.
        user_id: 양의 정수 결제 사용자 ID.
        payer_profile: 상품 선택 가중치가 설정된 low/middle/high 성향.
        session_id: 해당 사용자의 실제 저장된 종료 Session 정수 ID.
        paid_at: 실제 Session 시작·종료를 포함하는 범위의 aware datetime.
        payment_sequence: 참조값에 사용할 1 이상의 정수 순번. 중복 방지는 caller 책임.
        rng: 상품 유형·상품 ID 선택에만 사용하는 외부 RNG.

    Returns:
        저장된 정수 payment_id. 반환만으로 commit 성공을 보장하지 않는다.

    Raises:
        ValueError: 잘못된 ID·순번·시각·실제 Session·상품 후보·지급량,
            또는 관련 재화의 마지막 거래보다 과거인 지급 시각인 경우.
            상품 선택 이후의 검증 실패는 이미 RNG를 소비했을 수 있다.
        SQLAlchemyError: 조회·저장·Trigger 검증 실패. RNG는 rollback되지 않는다.
    """
    provider_reference = generate_payment_provider_reference(
        user_id=user_id,
        paid_at=paid_at,
        payment_sequence=payment_sequence,
    )
    started_at, ended_at, _ = fetch_user_payment_session_timings(
        connection=connection,
        user_id=user_id,
        session_ids=[session_id],
    )[0]
    if not started_at <= paid_at <= ended_at:
        raise ValueError("payment falls outside actual session time")

    product_id = select_payment_product_for_user(
        connection=connection,
        user_id=user_id,
        payer_profile=payer_profile,
        paid_at=paid_at,
        rng=rng,
    )
    amount_krw = fetch_payment_product_price(
        connection=connection,
        product_id=product_id,
    )
    grants = fetch_payment_product_grants(connection=connection, product_id=product_id)
    latest_resource_time = fetch_latest_payment_grant_resource_time(
        connection=connection,
        user_id=user_id,
        grants=grants,
    )
    if latest_resource_time is not None and paid_at < latest_resource_time:
        raise ValueError(
            "payment grant precedes an already saved transaction for the same resource"
        )

    record = generate_payment_record(
        user_id=user_id,
        product_id=product_id,
        amount_krw=amount_krw,
        paid_at=paid_at,
        provider_reference=provider_reference,
    )
    payment_id = insert_payment(connection=connection, record=record)
    insert_payment_grant_resource_transactions(
        connection=connection,
        user_id=user_id,
        payment_id=payment_id,
        grants=grants,
        occurred_at=paid_at,
        session_id=session_id,
    )
    return payment_id


def generate_and_save_user_payments_with_connection(
    connection: Connection,
    user_id: int,
    payer_profile: str,
    session_timings: list[tuple[datetime, datetime, int]],
    rng: random.Random,
) -> list[int]:
    """기존 7일 결제 규칙으로 횟수를 한 번 결정해 계획·저장을 실행한다.

    이 standalone wrapper는 Analysis Period owner에 연결하지 않는다. 실제
    Session만 사용하고 단건 participant에 저장을 위임한다. 기존의 전체 기간
    시각 계획 → 상품 선택 RNG 순서를 유지한다. 90일 횟수 환산은 수행하지 않는다.
    이미 저장된 관련 재화 거래보다 과거 지급이면 예외로 거부하며 caller는
    전체 transaction을 rollback해야 한다. Analysis Period owner는 이 wrapper 대신
    Session별 온라인 계획·확정 상품 준비·통합 원장 저장 경로를 사용한다.

    Args:
        connection: 호출자가 begin/commit/rollback을 관리하는 PostgreSQL 연결.
        user_id: 양의 정수 결제 사용자 ID.
        payer_profile: 7일 횟수 규칙의 non_payer/low/middle/high 성향.
        session_timings: (시작 datetime, 종료 datetime, 정수 Session ID) 후보 목록.
        rng: 횟수 → 모든 시각 → 각 상품 선택에 공유하는 외부 RNG.

    Returns:
        결제 시각순 정수 payment_id 목록. 빈 Session 후보면 입력 검증·DB·RNG
        없이 [], non_payer면 횟수 결정 이후 DB·RNG 없이 []를 반환한다.

    Raises:
        ValueError: 횟수·계획·단건 실행의 입력 또는 원장 시각 조건 위반.
        SQLAlchemyError: 조회·결제·재화 지급 실패. 이전 결제까지 rollback할
            책임은 caller에게 있다. 테이블 영향은 단건 실행과 같다.
    """

    if not session_timings:
        return []

    payment_count = determine_seven_day_payment_count(
        payer_profile=payer_profile,
        rng=rng,
    )

    if payment_count == 0:
        return []

    payment_times = plan_user_payment_times_with_connection(
        connection=connection,
        user_id=user_id,
        payment_count=payment_count,
        session_timings=session_timings,
        rng=rng,
    )

    payment_ids = []

    for payment_sequence, (payment_time, session_id) in enumerate(
        payment_times, start=1
    ):
        payment_id = generate_and_save_payment_with_connection(
            connection=connection,
            user_id=user_id,
            payer_profile=payer_profile,
            session_id=session_id,
            paid_at=payment_time,
            payment_sequence=payment_sequence,
            rng=rng,
        )
        payment_ids.append(payment_id)

    return payment_ids
