"""SQL 분석 View의 원본 컬럼을 해석하기 위한 정적 메타데이터.

NULL 설명은 각 View가 직접 반환하는 행을 기준으로 한다.
"""

from dataclasses import dataclass, asdict
from typing import Dict, Optional, Tuple, List

import json

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError


@dataclass
class SQLColumnMetadata:
    """SQL 분석 View 컬럼의 의미와 해석 지침을 보존한다."""

    view_name: str  # 원본 View 이름
    column_name: str  # 원본 컬럼 이름
    description: str  # 컬럼의 의미
    unit: Optional[str]  # 데이터 단위
    null_semantics: Optional[str]  # NULL이 의미하는 내용
    interpretation_guidance: Optional[str]  # 데이터 해석 시 주의 사항


@dataclass
class SQLProjectionMetadata:
    """SQL 반환 컬럼의 원본 출처와 연산이 반영된 의미를 보존한다."""

    output_name: str
    expression: str
    source_view: str
    source_column: Optional[str]
    aggregation: Optional[str]
    distinct: bool
    description: str
    unit: Optional[str]
    null_semantics: Optional[str]
    interpretation_guidance: Optional[str]


@dataclass
class SQLAggregation:
    """SQL 집계 표현식의 구조를 보존한다."""

    function: str
    operand: exp.Expression
    distinct: bool


SQL_SEMANTIC_METADATA: Dict[str, Dict[str, SQLColumnMetadata]] = {
    "ops.v_user_payment_summary": {
        "user_id": SQLColumnMetadata(
            view_name="ops.v_user_payment_summary",
            column_name="user_id",
            description="결제 요약의 사용자 ID. 성공 결제가 없는 사용자를 포함해 사용자당 한 행이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "total_payment_krw": SQLColumnMetadata(
            view_name="ops.v_user_payment_summary",
            column_name="total_payment_krw",
            description="저장된 성공 결제 금액의 사용자별 누적 합계. 성공 결제가 없으면 0원이다.",
            unit="KRW",
            null_semantics=None,
            interpretation_guidance=(
                "환불 차감 전 금액이며 뷰에 기간 필터가 없다. "
                "기간별 결제액은 커머스 이벤트의 결제 시각을 기준으로 집계한다."
            ),
        ),
        "successful_payment_count": SQLColumnMetadata(
            view_name="ops.v_user_payment_summary",
            column_name="successful_payment_count",
            description="저장된 결제 중 상태가 succeeded인 사용자별 누적 건수. 해당 결제가 없으면 0건이다.",
            unit="count",
            null_semantics=None,
            interpretation_guidance="뷰에서 기간 필터를 적용하지 않는다.",
        ),
        "calculated_payment_grade": SQLColumnMetadata(
            view_name="ops.v_user_payment_summary",
            column_name="calculated_payment_grade",
            description=(
                "누적 성공 결제액 기준 등급. 0원은 non_payer, 0원 초과 30,000원 미만은 low, "
                "30,000원 이상 100,000원 미만은 middle, 100,000원 이상은 high다."
            ),
            unit=None,
            null_semantics=None,
            interpretation_guidance="환불 차감 전 금액으로 분류한다.",
        ),
    },
    "ops.v_stage_attempt_details": {
        "stage_attempt_id": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="stage_attempt_id",
            description="전투 시도 고유 ID. 전투 시도 한 건당 한 행이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "user_id": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="user_id",
            description="전투 시도가 발생한 세션의 사용자 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="고유 사용자 수는 행 수 대신 서로 다른 사용자 ID를 센다.",
        ),
        "session_id": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="session_id",
            description="전투 시도가 발생한 접속 세션 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="같은 세션에서 여러 전투를 시도할 수 있다.",
        ),
        "stage_id": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="stage_id",
            description="전투를 시도한 스테이지의 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "stage_code": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="stage_code",
            description="전투를 시도한 스테이지의 코드.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "platform": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="platform",
            description="전투가 발생한 세션에 기록된 클라이언트 플랫폼(ios 또는 android).",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "game_version_id": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="game_version_id",
            description="전투가 발생한 세션에 기록된 플랫폼별 클라이언트 버전 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "attempted_at": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="attempted_at",
            description="전투 시도의 시작 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "ended_at": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="ended_at",
            description="전투 시도의 종료 시각(TIMESTAMPTZ). 중단된 시도에도 기록된다.",
            unit="timestamp",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "result": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="result",
            description="전투 결과. win은 승리, loss는 패배, interrupted는 중단이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=(
                "패배 건수에는 loss를 사용한다. 승률과 패배율은 질문에 맞게 중단 포함 여부와 분모를 명시한다. "
                "장애를 확인하려면 장애 이벤트와의 연결 기록을 확인한다."
            ),
        ),
        "user_power_snapshot": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="user_power_snapshot",
            description="해당 전투 시도에 기록된 당시 사용자 전투력 스냅샷.",
            unit="power",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "recommended_power_snapshot": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="recommended_power_snapshot",
            description="해당 전투 시도에 기록된 당시 스테이지 권장 전투력 스냅샷.",
            unit="power",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "power_ratio": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="power_ratio",
            description="당시 사용자 전투력을 권장 전투력으로 나눈 값을 소수점 넷째 자리까지 반올림한 비율.",
            unit="ratio",
            null_semantics=None,
            interpretation_guidance=(
                "백분율로 표시할 때는 100을 곱한다. 분모에 NULLIF(권장 전투력, 0)를 적용하지만 "
                "원본 CHECK가 권장 전투력을 양수로 제한한다."
            ),
        ),
        "is_first_attempt": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="is_first_attempt",
            description="사용자의 해당 스테이지 최초 시도 표식. 시도 순번 1이면 True, 2 이상이면 False다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="최초 클리어는 이전 승리 이력과 전투 결과를 기준으로 판단한다.",
        ),
        "attempt_number": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="attempt_number",
            description="사용자의 해당 스테이지에 기록된 시도 순번. 최초 시도는 1, 이후 시도는 2 이상이다.",
            unit="count",
            null_semantics=None,
            interpretation_guidance=(
                "시도 건수는 행을 세어 계산한다. 원본 제약은 순번의 유일성과 시간순 연속성을 보장하지 않는다."
            ),
        ),
        "stamina_spent": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="stamina_spent",
            description=(
                "해당 전투 시도에서 소비한 스태미나. 시도가 중단됐거나 이전 클리어 이력이 없으면 0이고, "
                "그 외에는 기록 시 검증한 스테이지 재시도 비용이다."
            ),
            unit="stamina",
            null_semantics=None,
            interpretation_guidance="소비량 0만으로 최초 시도나 중단 여부를 판별할 수 없다.",
        ),
        "has_adena": SQLColumnMetadata(
            view_name="ops.v_stage_attempt_details",
            column_name="has_adena",
            description="해당 전투 시도의 파티에 아데나가 편성됐는지 나타내는 값.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=(
                "캐릭터 보유 여부는 별도 데이터가 필요하다. 편성 집단 비교 시 스테이지와 전투력 비율을 고려하고 "
                "관측된 차이만으로 인과효과를 단정하지 않는다."
            ),
        ),
    },
    "ops.v_session_details": {
        "session_id": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="session_id",
            description="접속 세션 고유 ID. 세션 한 건당 한 행이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "user_id": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="user_id",
            description="접속 세션의 사용자 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="접속 사용자 수는 서로 다른 사용자 ID를 센다.",
        ),
        "platform": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="platform",
            description="세션에 기록된 접속 클라이언트 플랫폼(ios 또는 android).",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "game_version_id": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="game_version_id",
            description="세션에 기록된 플랫폼별 클라이언트 버전 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "version_name": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="version_name",
            description="세션에 기록된 버전 ID에 대응하는 클라이언트 버전명.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="버전명은 플랫폼 간에 중복될 수 있으므로 플랫폼별 집계에서는 플랫폼도 구분한다.",
        ),
        "started_at": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="started_at",
            description="접속 세션이 시작된 원본 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "ended_at": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="ended_at",
            description="접속 세션이 종료된 원본 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics="종료가 기록되지 않은 세션이다. 종료 사유도 함께 NULL이다.",
            interpretation_guidance=None,
        ),
        "started_day_kst": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="started_day_kst",
            description="세션 시작 시각을 Asia/Seoul로 변환한 달력 날짜.",
            unit="date",
            null_semantics=None,
            interpretation_guidance="접속 시작일 기준 집계에 사용한다. 자정을 넘긴 세션의 종료일은 달라질 수 있다.",
        ),
        "ended_day_kst": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="ended_day_kst",
            description="세션 종료 시각을 Asia/Seoul로 변환한 달력 날짜.",
            unit="date",
            null_semantics="세션 종료가 기록되지 않아 종료일을 계산할 수 없다.",
            interpretation_guidance=None,
        ),
        "duration_seconds": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="duration_seconds",
            description="종료 시각에서 시작 시각을 뺀 경과 초. 소수 초를 보존한다.",
            unit="seconds",
            null_semantics="세션 종료가 기록되지 않아 지속 시간을 계산할 수 없다.",
            interpretation_guidance="평균은 종료가 기록된 세션을 대상으로 계산한다.",
        ),
        "end_reason": SQLColumnMetadata(
            view_name="ops.v_session_details",
            column_name="end_reason",
            description="세션 종료 사유. logout은 로그아웃, inactive는 비활성 종료, crash는 강제 종료, completed는 정상 완료다.",
            unit=None,
            null_semantics="종료가 기록되지 않은 세션이다. 종료 시각도 함께 NULL이다.",
            interpretation_guidance=None,
        ),
    },
    "ops.v_user_cohort_base": {
        "user_id": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="user_id",
            description="가입 코호트의 사용자 ID. 사용자당 한 행이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "platform": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="platform",
            description="사용자 계정에 저장된 플랫폼(ios 또는 android).",
            unit=None,
            null_semantics=None,
            interpretation_guidance="개별 접속의 플랫폼을 분석할 때는 세션에 기록된 값을 사용한다.",
        ),
        "signup_at": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="signup_at",
            description="사용자의 원본 가입 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "signup_day_kst": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="signup_day_kst",
            description="가입 시각을 Asia/Seoul로 변환한 달력 날짜.",
            unit="date",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "d1_day_kst": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="d1_day_kst",
            description="서울 기준 가입일에 하루를 더한 다음 달력 날짜.",
            unit="date",
            null_semantics=None,
            interpretation_guidance=(
                "가입 시각으로부터 정확히 24시간이 지난 시각과 구분한다. "
                "실제 D1 재접속 여부는 이 날짜에 시작된 해당 사용자의 세션으로 확인한다."
            ),
        ),
        "account_level": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="account_level",
            description="조회 시점의 현재 계정 레벨(1~100).",
            unit="level",
            null_semantics=None,
            interpretation_guidance="가입 당시 레벨을 분석하려면 별도의 시점별 기록이 필요하다.",
        ),
        "current_stage_code": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="current_stage_code",
            description="조회 시점에 사용자 계정에 저장된 현재 진행 스테이지의 코드.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="가입 당시 스테이지와 개별 전투의 스테이지는 각각 해당 시점의 기록으로 확인한다.",
        ),
        "current_power": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="current_power",
            description="조회 시점에 사용자 계정에 저장된 현재 전투력.",
            unit="power",
            null_semantics=None,
            interpretation_guidance="전투 당시 전투력은 해당 전투 시도의 스냅샷을 사용한다. 가입 당시 값은 별도 기록이 필요하다.",
        ),
        "last_login_at": SQLColumnMetadata(
            view_name="ops.v_user_cohort_base",
            column_name="last_login_at",
            description="사용자 계정에 저장된 최근 로그인 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics="사용자 계정에 최근 로그인 시각이 기록되어 있지 않다.",
            interpretation_guidance="특정 날짜의 접속 여부는 해당 날짜의 세션 기록으로 확인한다.",
        ),
    },
    "ops.v_crash_event_details": {
        "crash_event_id": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="crash_event_id",
            description="클라이언트 강제 종료 이벤트 고유 ID. 장애 이벤트 한 건당 한 행이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="장애율에는 질문에 맞는 전체 전투 시도 또는 전체 세션 분모가 필요하다.",
        ),
        "user_id": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="user_id",
            description="장애의 영향을 받은 사용자 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="영향받은 고유 사용자 수는 서로 다른 사용자 ID를 센다.",
        ),
        "session_id": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="session_id",
            description="장애가 발생한 세션의 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="영향받은 고유 세션 수는 서로 다른 세션 ID를 센다.",
        ),
        "stage_attempt_id": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="stage_attempt_id",
            description="장애 이벤트에 명시적으로 연결된 전투 시도 ID.",
            unit=None,
            null_semantics="장애 이벤트에 연결된 전투 시도가 기록되어 있지 않다.",
            interpretation_guidance="전투의 중단 결과만으로 장애 이벤트가 있었는지 확정할 수 없다.",
        ),
        "stage_code": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="stage_code",
            description="장애에 연결된 전투 시도의 스테이지 코드.",
            unit=None,
            null_semantics="연결된 전투 시도가 없어 LEFT JOIN으로 스테이지 코드가 NULL이 된다.",
            interpretation_guidance=None,
        ),
        "platform": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="platform",
            description="장애 발생 세션에 기록된 클라이언트 플랫폼(ios 또는 android).",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "game_version_id": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="game_version_id",
            description="장애 이벤트에 기록된 플랫폼별 클라이언트 버전 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "version_name": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="version_name",
            description="장애 이벤트에 기록된 버전 ID에 대응하는 클라이언트 버전명.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="버전명은 플랫폼 간에 중복될 수 있으므로 플랫폼별 집계에서는 플랫폼도 구분한다.",
        ),
        "occurred_at": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="occurred_at",
            description="장애가 발생한 원본 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "occurred_day_kst": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="occurred_day_kst",
            description="장애 발생 시각을 Asia/Seoul로 변환한 달력 날짜.",
            unit="date",
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "crash_code": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="crash_code",
            description="장애 이벤트에 기록된 클라이언트 강제 종료 오류 코드.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="오류 코드만으로 장애 원인을 확정할 수 없다.",
        ),
        "reconnected_session_id": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="reconnected_session_id",
            description="장애 후 재접속으로 연결된 별도 세션의 ID.",
            unit=None,
            null_semantics="이 장애 이벤트에 재접속 기록이 없다. 재접속 시각도 함께 NULL이다.",
            interpretation_guidance="재접속률을 해석할 때는 재접속 기록의 관측 범위를 확인한다.",
        ),
        "reconnected_at": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="reconnected_at",
            description="장애 이벤트에 기록된 재접속 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics="이 장애 이벤트에 재접속 기록이 없다. 재접속 세션 ID도 함께 NULL이다.",
            interpretation_guidance=None,
        ),
        "reconnect_seconds": SQLColumnMetadata(
            view_name="ops.v_crash_event_details",
            column_name="reconnect_seconds",
            description="기록된 재접속 시각에서 장애 발생 시각을 뺀 경과 초. 소수 초를 보존한다.",
            unit="seconds",
            null_semantics="재접속 시각이 기록되지 않아 경과 시간을 계산할 수 없다.",
            interpretation_guidance="평균은 재접속이 기록된 장애 이벤트를 대상으로 계산한다.",
        ),
    },
    "ops.v_commerce_events": {
        "event_type": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="event_type",
            description="행의 이벤트 유형. payment는 결제 한 건, refund는 환불 한 건이다.",
            unit=None,
            null_semantics=None,
            interpretation_guidance="이벤트 유형별로 상태와 시간 컬럼의 의미를 적용한다.",
        ),
        "payment_id": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="payment_id",
            description="결제 행의 결제 ID 또는 환불 행이 참조하는 원 결제 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=(
                "원 결제 행과 여러 부분 환불 행에서 같은 ID가 반복될 수 있다. "
                "환불 건수와 환불이 연결된 고유 결제 건수를 구분한다."
            ),
        ),
        "refund_id": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="refund_id",
            description="환불 행의 환불 건 고유 ID.",
            unit=None,
            null_semantics="결제 행에는 이 행에 해당하는 환불 ID가 없어 NULL로 채운다.",
            interpretation_guidance="연결된 환불의 존재는 같은 payment_id를 참조하는 환불 행에서 확인한다.",
        ),
        "user_id": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="user_id",
            description="결제 행과 환불 행 모두에서 원 결제에 기록된 사용자 ID.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "product_code": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="product_code",
            description="원 결제의 상품 ID에 대응하는 상품 코드.",
            unit=None,
            null_semantics=None,
            interpretation_guidance=None,
        ),
        "amount_krw": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="amount_krw",
            description="결제 행의 결제 금액 또는 환불 행의 해당 환불 건 금액. 두 유형 모두 양의 정수 원화 금액이다.",
            unit="KRW",
            null_semantics=None,
            interpretation_guidance=(
                "성공 결제액은 payment의 succeeded, 실제 완료 환불액은 refund의 completed 행을 각각 합산한다. "
                "환불 차감 후 금액을 구할 때는 성공 결제액에서 완료 환불액을 뺀다."
            ),
        ),
        "status": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="status",
            description=(
                "결제 상태는 succeeded(성공), failed(실패), cancelled(취소)다. "
                "환불 상태는 requested(요청), approved(승인), rejected(거절), completed(완료)다."
            ),
            unit=None,
            null_semantics=None,
            interpretation_guidance="실제 환불 완료 여부는 refund 행의 completed 상태로 판단한다.",
        ),
        "refund_reason": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="refund_reason",
            description=(
                "환불 행에 기록된 사유 코드. payment_error(결제 오류), "
                "balance_complaint(밸런스 불만), purchase_regret(구매 후회) 중 하나다."
            ),
            unit=None,
            null_semantics="결제 행에는 환불 사유를 적용하지 않아 NULL로 채운다.",
            interpretation_guidance=None,
        ),
        "event_at": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="event_at",
            description="결제 행의 결제 시각(paid_at) 또는 환불 행의 요청 시각(requested_at). 원본 TIMESTAMPTZ다.",
            unit="timestamp",
            null_semantics=None,
            interpretation_guidance="완료 환불을 기간별로 집계할 때는 refund_completed_at을 사용한다.",
        ),
        "event_day_kst": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="event_day_kst",
            description="결제 시각 또는 환불 요청 시각을 Asia/Seoul로 변환한 달력 날짜.",
            unit="date",
            null_semantics=None,
            interpretation_guidance="완료 환불을 KST 날짜 단위로 집계할 때는 refund_completed_day_kst를 사용한다.",
        ),
        "refund_completed_at": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="refund_completed_at",
            description="완료된 환불의 원본 완료 시각(TIMESTAMPTZ).",
            unit="timestamp",
            null_semantics="결제 행에는 적용되지 않으며, requested·approved·rejected 환불 행에는 완료 시각이 없다.",
            interpretation_guidance=None,
        ),
        "refund_completed_day_kst": SQLColumnMetadata(
            view_name="ops.v_commerce_events",
            column_name="refund_completed_day_kst",
            description="환불 완료 시각을 Asia/Seoul로 변환한 달력 날짜.",
            unit="date",
            null_semantics="결제 행과 완료되지 않은 환불 행은 완료 시각이 없어 날짜도 NULL이다.",
            interpretation_guidance=None,
        ),
    },
}

SQL_AGGREGATION_TYPES = {
    exp.Sum: "sum",
    exp.Avg: "avg",
    exp.Min: "min",
    exp.Max: "max",
    exp.Count: "count",
}

SQL_AGGREGATION_LABELS: Dict[str, str] = {
    "count": "개수",
    "sum": "합계",
    "avg": "평균",
    "min": "최솟값",
    "max": "최댓값",
}

SQL_AGGREGATION_GUIDANCE: Dict[str, str] = {
    "count": (
        "집계 대상의 개수를 의미하며, "
        "전체 사용자 수나 전체 이벤트 수와 동일하다고 가정하지 마십시오."
    ),
    "sum": ("SQL의 조회 조건과 집계 범위에 해당하는 합계입니다."),
    "avg": (
        "NULL이 아닌 집계 대상 값의 산술 평균이며, "
        "사용자별 평균이나 가중 평균이라고 가정하지 마십시오."
    ),
    "min": ("SQL의 집계 범위에서 가장 작은 값입니다."),
    "max": ("SQL의 집계 범위에서 가장 큰 값입니다."),
}

# Numeric View columns in db/schema.sql, including numeric IDs and ordinals.
_SQL_NUMERIC_COLUMNS = {
    "ops.v_user_payment_summary": {"user_id", "total_payment_krw", "successful_payment_count"},
    "ops.v_stage_attempt_details": {
        "stage_attempt_id", "user_id", "session_id", "stage_id", "game_version_id",
        "user_power_snapshot", "recommended_power_snapshot", "power_ratio",
        "attempt_number", "stamina_spent",
    },
    "ops.v_session_details": {"session_id", "user_id", "game_version_id", "duration_seconds"},
    "ops.v_user_cohort_base": {"user_id", "account_level", "current_power"},
    "ops.v_crash_event_details": {
        "crash_event_id", "user_id", "session_id", "stage_attempt_id", "game_version_id",
        "reconnected_session_id", "reconnect_seconds",
    },
    "ops.v_commerce_events": {"payment_id", "refund_id", "user_id", "amount_krw"},
}
_SQL_BOOLEAN_COLUMNS = {
    ("ops.v_stage_attempt_details", "is_first_attempt"),
    ("ops.v_stage_attempt_details", "has_adena"),
}
_SQL_ATTEMPT_ORDINAL = ("ops.v_stage_attempt_details", "attempt_number")
_SQL_AVERAGE_GUIDANCE_COLUMNS = {
    ("ops.v_session_details", "duration_seconds"),
    ("ops.v_crash_event_details", "reconnect_seconds"),
}
_POSTGRES_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def get_sql_column_metadata(
    view_name: str,
    column_name: str,
) -> Optional[SQLColumnMetadata]:
    """등록된 SQL 분석 View의 컬럼 메타데이터를 조회한다."""

    view_metadata = SQL_SEMANTIC_METADATA.get(view_name)

    if view_metadata is None:
        return None

    return view_metadata.get(column_name)


def parse_sql_select(
    query: str,
) -> Optional[exp.Select]:
    """단일 PostgreSQL SELECT 문을 AST 객체로 변환한다."""

    if not query or not query.strip():
        return None

    try:
        parsed_query = sqlglot.parse(query, read="postgres")

    except (ParseError, TokenError):
        return None

    # SQLGlot represents a comment after the final terminator as its own AST node.
    if len(parsed_query) == 2 and isinstance(parsed_query[1], exp.Semicolon):
        parsed_query.pop()

    if len(parsed_query) != 1:
        return None

    if not isinstance(parsed_query[0], exp.Select):
        return None

    return parsed_query[0]


def _postgres_identifier(identifier: Optional[exp.Expression]) -> Optional[str]:
    if not isinstance(identifier, exp.Identifier):
        return None

    name = identifier.name
    if not identifier.quoted:
        name = name.translate(_POSTGRES_ASCII_LOWER)

    return name.encode("utf-8")[:63].decode("utf-8", errors="ignore")


def extract_sql_source_view(
    select: exp.Select,
) -> Optional[Tuple[str, str]]:
    """SELECT AST에서 원본 View 이름과 컬럼 참조 이름을 추출한다."""

    if select.args.get("joins") or select.args.get("with_"):
        return None

    from_clause = select.args.get("from_")

    if from_clause is None:
        return None

    table = from_clause.this

    if not isinstance(table, exp.Table) or any(
        value for key, value in table.args.items() if key not in ("this", "db", "alias", "only")
    ):
        return None

    schema_name = _postgres_identifier(table.args.get("db"))
    view_name = _postgres_identifier(table.this)

    if schema_name is None or view_name is None:
        return None

    full_view_name = f"{schema_name}.{view_name}"

    if full_view_name not in SQL_SEMANTIC_METADATA:
        return None

    alias = table.args.get("alias")
    if alias is None:
        return full_view_name, view_name

    if not isinstance(alias, exp.TableAlias) or alias.columns:
        return None

    source_alias = _postgres_identifier(alias.this)
    return (full_view_name, source_alias) if source_alias else None


def resolve_sql_column(
    column: exp.Column,
    view_name: str,
    source_alias: str,
) -> Optional[SQLColumnMetadata]:
    """확인된 FROM 바인딩에 대한 SQL 컬럼 메타데이터를 조회한다."""

    column_name = _postgres_identifier(column.this)
    if column_name is None or column.args.get("catalog") is not None:
        return None

    qualifier = column.args.get("table")
    if qualifier is not None and _postgres_identifier(qualifier) != source_alias:
        return None

    schema = column.args.get("db")
    if schema is not None:
        if qualifier is None or f"{_postgres_identifier(schema)}.{source_alias}" != view_name:
            return None

        # A table alias hides the original qualified name, even when spelled the same.
        select = column.find_ancestor(exp.Select)
        from_clause = select.args.get("from_") if select is not None else None
        table = from_clause.this if from_clause is not None else None
        if (
            not isinstance(table, exp.Table)
            or table.args.get("alias") is not None
            or extract_sql_source_view(select) != (view_name, source_alias)
        ):
            return None

    return get_sql_column_metadata(
        view_name=view_name,
        column_name=column_name,
    )


def unwrap_sql_projection(
    projection: exp.Expression,
) -> Tuple[exp.Expression, Optional[str]]:
    """SELECT 표현식에서 원본 표현식과 명시적 별칭을 분리한다."""

    if isinstance(projection, exp.Alias):
        return projection.this, projection.alias

    return projection, None


def extract_sql_aggregation(
    expression: exp.Expression,
) -> Optional[SQLAggregation]:
    """지원하는 SQL 집계 함수와 집계 대상을 식별한다."""

    function = SQL_AGGREGATION_TYPES.get(type(expression))

    if function is None:
        return None

    # COUNT's big_int flag is set by the PostgreSQL parser, independently of its operands.
    allowed_args = {"this", "big_int"} if function == "count" else {"this"}
    if any(value for key, value in expression.args.items() if key not in allowed_args):
        return None

    distinct = False

    operand = expression.this

    if isinstance(operand, exp.Distinct):
        if operand.args.get("on") is not None or len(operand.expressions) != 1:
            return None

        operand = operand.expressions[0]
        distinct = True

    if isinstance(operand, exp.Column):
        if operand.is_star:
            return None
    elif isinstance(operand, exp.Star):
        if function != "count" or distinct or any(operand.args.values()):
            return None
    else:
        return None

    return SQLAggregation(function=function, operand=operand, distinct=distinct)


def _supports_column_aggregation(function: str, column: SQLColumnMetadata) -> bool:
    if function in ("sum", "avg"):
        return column.column_name in _SQL_NUMERIC_COLUMNS.get(column.view_name, ())

    if function in ("min", "max"):
        return (column.view_name, column.column_name) not in _SQL_BOOLEAN_COLUMNS

    return function == "count"


def resolve_aggregation_unit(
    aggregation: SQLAggregation,
    column_metadata: Optional[SQLColumnMetadata],
) -> Optional[str]:
    """집계 표현식의 결과 단위를 결정한다."""

    if aggregation.function == "count":
        return "count"

    if column_metadata is None or not _supports_column_aggregation(
        aggregation.function, column_metadata
    ):
        return None

    if (column_metadata.view_name, column_metadata.column_name) == _SQL_ATTEMPT_ORDINAL:
        return None

    return column_metadata.unit


def resolve_aggregation_null_semantics(
    aggregation: SQLAggregation,
) -> Optional[str]:
    """집계 결과의 NULL 의미를 결정한다."""

    if aggregation.function in ("sum", "avg", "min", "max"):
        return "집계 대상 행이 없거나 집계 대상 값이 모두 NULL이어서 유효한 집계값이 없습니다. NULL을 0으로 해석하지 마십시오."

    return None


def build_aggregation_description(
    aggregation: SQLAggregation,
    column_metadata: Optional[SQLColumnMetadata],
) -> Optional[str]:
    """원본 컬럼과 집계 연산을 기반으로 결과의 의미를 생성한다."""

    if aggregation.function == "count" and isinstance(aggregation.operand, exp.Star):
        return "조회 조건을 만족하는 행의 개수."

    if column_metadata is None or not _supports_column_aggregation(
        aggregation.function, column_metadata
    ):
        return None

    aggregation_label = SQL_AGGREGATION_LABELS[aggregation.function]
    column_name = column_metadata.column_name
    column_description = column_metadata.description

    if aggregation.distinct:
        operand_description = "NULL과 중복을 제외한 값"
    else:
        operand_description = "NULL을 제외한 값"

    return (
        f"{column_name} 컬럼에서 {operand_description}의 {aggregation_label}. "
        f"원본 컬럼 의미: {column_description}"
    )


def build_aggregation_guidance(
    aggregation: SQLAggregation,
    column_metadata: Optional[SQLColumnMetadata],
) -> Optional[str]:
    """집계 연산에 적용할 수 있는 지침만 제공한다."""

    guidance = SQL_AGGREGATION_GUIDANCE.get(aggregation.function)

    if guidance is None:
        return None

    guidance_list = [guidance]

    if aggregation.function == "count":
        guidance_list.append("집계 대상이 비어 있으면 0을 반환합니다.")

    if aggregation.distinct:
        guidance_list.append(
            "동일한 집계 대상 값은 한 번만 반영됩니다. 행의 중복 제거와 혼동하지 마십시오."
        )

    if column_metadata is not None:
        source = (column_metadata.view_name, column_metadata.column_name)
        if (
            aggregation.function == "avg"
            and not aggregation.distinct
            and source in _SQL_AVERAGE_GUIDANCE_COLUMNS
            and column_metadata.interpretation_guidance
        ):
            guidance_list.append(column_metadata.interpretation_guidance)

        if aggregation.function in ("sum", "avg") and source == _SQL_ATTEMPT_ORDINAL:
            guidance_list.append("시도 순번을 계산한 값입니다. 실제 시도 건수는 대상 행을 세어 구합니다.")

    return " ".join(guidance_list)


def build_aggregation_projection_metadata(
    aggregation: SQLAggregation,
    output_name: str,
    expression: exp.Expression,
    view_name: str,
    source_alias: str,
) -> Optional[SQLProjectionMetadata]:
    """집계 표현식의 반환 컬럼 메타데이터를 생성한다."""

    column_metadata = None
    source_column = None

    if isinstance(aggregation.operand, exp.Column):
        column_metadata = resolve_sql_column(
            column=aggregation.operand,
            view_name=view_name,
            source_alias=source_alias,
        )

        if column_metadata is None:
            return None

        source_column = column_metadata.column_name
    elif isinstance(aggregation.operand, exp.Star):
        if aggregation.function != "count" or aggregation.distinct:
            return None
    else:
        return None

    description = build_aggregation_description(
        aggregation=aggregation,
        column_metadata=column_metadata,
    )

    if description is None:
        return None

    unit = resolve_aggregation_unit(
        aggregation=aggregation,
        column_metadata=column_metadata,
    )

    null_semantics = resolve_aggregation_null_semantics(
        aggregation=aggregation,
    )

    interpretation_guidance = build_aggregation_guidance(
        aggregation=aggregation,
        column_metadata=column_metadata,
    )

    return SQLProjectionMetadata(
        output_name=output_name,
        expression=expression.sql(dialect="postgres"),
        source_view=view_name,
        source_column=source_column,
        aggregation=aggregation.function,
        distinct=aggregation.distinct,
        description=description,
        unit=unit,
        null_semantics=null_semantics,
        interpretation_guidance=interpretation_guidance,
    )


def build_column_projection_metadata(
    column: exp.Column,
    output_name: str,
    view_name: str,
    source_alias: str,
) -> Optional[SQLProjectionMetadata]:
    """일반 컬럼의 반환 메타데이터를 생성한다."""

    column_metadata = resolve_sql_column(
        column=column,
        view_name=view_name,
        source_alias=source_alias,
    )

    if column_metadata is None:
        return None

    return SQLProjectionMetadata(
        output_name=output_name,
        expression=column.sql(dialect="postgres"),
        source_view=view_name,
        source_column=column_metadata.column_name,
        aggregation=None,
        distinct=False,
        description=column_metadata.description,
        unit=column_metadata.unit,
        null_semantics=column_metadata.null_semantics,
        interpretation_guidance=column_metadata.interpretation_guidance,
    )



def build_sql_projection_metadata(
    projection: exp.Expression,
    output_name: str,
    view_name: str,
    source_alias: str,
) -> Optional[SQLProjectionMetadata]:
    """SELECT 표현식의 반환 컬럼 메타데이터를 생성한다."""

    expression, _ = unwrap_sql_projection(projection)

    if isinstance(expression, exp.Column):
        return build_column_projection_metadata(
            column=expression,
            output_name=output_name,
            view_name=view_name,
            source_alias=source_alias,
        )

    aggregation = extract_sql_aggregation(expression=expression)

    if aggregation is None:
        return None

    return build_aggregation_projection_metadata(
        aggregation=aggregation,
        output_name=output_name,
        expression=expression,
        view_name=view_name,
        source_alias=source_alias,
    )


def extract_sql_projection_metadata(
    query: str,
    output_columns: List[str],
) -> List[SQLProjectionMetadata]:
    """성공적으로 실행된 SQL과 그 결과의 컬럼명으로 투영 의미를 추출한다.

    런타임 호출자는 Validator 변환을 거쳐 실제 실행된 SQL과 동일한
    결과의 컬럼명을 반환 순서대로 전달한다. 지원 범위가 불확실하면
    메타데이터를 생략하며 여기서 SQL의 실행 가능성은 판정하지 않는다.
    """

    select = parse_sql_select(query)

    if select is None:
        return []

    source_view = extract_sql_source_view(select)

    if source_view is None:
        return []

    view_name, source_alias = source_view

    projections = select.expressions

    # SELECT 표현식과 실제 반환 컬럼의 개수 확인
    if len(projections) != len(output_columns):
        return []

    # 와일드카드 표현식이 존재하면 위치 기반 매핑 중단
    for projection in projections:
        expression, _ = unwrap_sql_projection(projection)

        if isinstance(expression, exp.Star):
            return []

        if isinstance(expression, exp.Column) and expression.is_star:
            return []

    metadata_list: List[SQLProjectionMetadata] = []

    # SELECT 표현식과 실제 반환 컬럼을 순서대로 매핑
    for projection, output_name in zip(projections, output_columns):
        metadata = build_sql_projection_metadata(
            projection=projection,
            output_name=output_name,
            view_name=view_name,
            source_alias=source_alias,
        )

        if metadata is not None:
            metadata_list.append(metadata)

    return metadata_list


def format_sql_projection_metadata(
    metadata_list: List[SQLProjectionMetadata],
    compact: bool = False,
) -> str:
    """SQL 반환 컬럼의 의미 메타데이터를 문자열로 변환한다."""

    if not metadata_list:
        return ""

    if compact:
        return "[SQL Semantic Metadata]\n" + json.dumps(
            [asdict(metadata) for metadata in metadata_list],
            ensure_ascii=False,
            default=str,
            separators=(",", ":"), 
            allow_nan=False,
        )
    
    return "[SQL Semantic Metadata]\n" + json.dumps(
        [asdict(metadata) for metadata in metadata_list],
        ensure_ascii=False,
        default=str,
        indent=2
    )
