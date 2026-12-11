import random
import hashlib
from random import Random as _BalanceCSRandom
from datetime import datetime, timedelta

from src.models.refund_models import RefundPaymentContext


REQUIRED_REFUND_CS_CATEGORIES = {"payment_error": "payment", "balance_complaint": "balance"}
INCIDENT_C_GENERAL_CS_PROBABILITY = 0.20  # 2026-11-02 사용자 신규 확정 합성 정책.


def is_incident_c_cs_experience(attempt, party_character_ids, platform, game_version_id, rule):
    """원본 사건 범위에 속한 실제 아데나 편성 win/loss만 최초 CS 후보로 삼는다."""
    if rule is None or rule.get('incident_code') != 'adena_balance_issue':
        return False
    return (attempt['result'] in ('win','loss')
        and rule['parameter_config']['character_id'] in party_character_ids
        and attempt['attempted_at'] >= rule['starts_at']
        and (rule['ends_at'] is None or attempt['attempted_at'] < rule['ends_at'])
        and (rule['target_stage_id'] is None or attempt['stage_id'] == rule['target_stage_id'])
        and (rule['target_platform'] is None or platform == rule['target_platform'])
        and (rule['target_version_id'] is None or game_version_id == rule['target_version_id']))


def should_generate_incident_c_cs(random_seed: int) -> bool:
    """최초 정상 아데나 전투의 CS 전용 결정 스트림. 행동 RNG/DB ID는 쓰지 않는다."""
    material = f"general_balance_cs_v1|{random_seed}|adena_balance_issue".encode()
    rng = _BalanceCSRandom(int.from_bytes(hashlib.sha256(material).digest(), "big"))
    return rng.random() < INCIDENT_C_GENERAL_CS_PROBABILITY


def generate_incident_c_cs_ticket_record(user_id: int, stage_id: int, ended_at: datetime,
                                        character_name: str) -> dict[str, object]:
    """실제 원인 Stage와 정상 종료 시각으로 일반 balance/open CS record를 만든다."""
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in (user_id, stage_id)):
        raise ValueError("CS user and stage IDs must be positive integers")
    if not isinstance(ended_at, datetime) or ended_at.tzinfo is None or ended_at.utcoffset() is None:
        raise ValueError("CS end time must be timezone-aware")
    if not character_name.strip():
        raise ValueError("CS requires the actual character name")
    return dict(user_id=user_id, created_at=ended_at, category="balance", status="open",
        subject=f"{character_name} 캐릭터 밸런스 문의",
        content=f"스테이지 {stage_id}에서 {character_name}를 편성해 전투를 마쳤습니다. "
                "캐릭터 간 성능 차이가 크게 느껴집니다. 밸런스 확인 부탁드립니다.",
        related_stage_id=stage_id, related_payment_id=None, related_crash_event_id=None)


def generate_required_refund_cs_ticket_record(
    context: RefundPaymentContext,
    reason: str,
    requested_at: datetime,
) -> dict[str, object]:
    """실제 필수 요청의 시각으로 open CS를 만든다. 확률·지연·RNG는 없다.

    저장/적격성/중복 검사는 Service가 담당한다. 요청이 승인·완료됐다는
    주장은 본문에 넣지 않으며 실제 원 결제의 상품·시각·금액을 포함한다.
    """
    if reason not in REQUIRED_REFUND_CS_CATEGORIES:
        raise ValueError("CS requires a required refund reason")
    for value in (context.user_id, context.payment_id):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("user_id and payment_id must be positive integers")
    for value in (context.paid_at, requested_at):
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("payment and request times must be timezone-aware")
    if requested_at < context.paid_at:
        raise ValueError("CS cannot precede its payment")
    if reason == "payment_error":
        subject = "결제 오류 환불 요청 확인 부탁드립니다"
        detail = "결제 처리에 문제가 있어 환불을 요청했습니다. 결제와 상품 지급 내역을 확인 부탁드립니다."
    else:
        subject = "아데나 상품 밸런스 관련 환불 문의"
        detail = "아데나 관련 상품의 캐릭터 밸런스에 불만이 있어 환불을 요청했습니다. 검토 부탁드립니다."
    return {
        "user_id": context.user_id,
        "created_at": requested_at,
        "category": REQUIRED_REFUND_CS_CATEGORIES[reason],
        "subject": subject,
        "content": (f"{detail}\n상품: {context.product_code}\n"
                    f"결제 번호: {context.payment_id}\n결제 일시: {context.paid_at.isoformat()}\n"
                    f"결제 금액: {context.amount_krw}원"),
        "status": "open",
        "related_stage_id": None,
        "related_payment_id": context.payment_id,
        "related_crash_event_id": None,
    }

CRASH_CS_TICKET_TEMPLATES = [
    (
        "전투 중 게임이 종료됩니다",
        "스테이지를 진행하던 중 갑자기 게임이 종료됐습니다. 확인 부탁드립니다.",
    ),
    (
        "게임이 계속 튕겨요",
        "전투를 하려고 하면 자꾸 게임이 튕깁니다. 몇 번이나 다시 접속했는데 같은 문제가 생깁니다.",
    ),
    (
        "전투 도중 앱이 꺼졌습니다",
        "전투를 진행하고 있었는데 아무런 안내 없이 앱이 종료됐습니다. 갑자기 이런 문제가 발생하는 이유가 뭔가요?",
    ),
    (
        "스테이지 진행이 불가능합니다",
        "전투를 시작하면 중간에 게임이 종료되는 문제가 발생합니다. 이 문제 때문에 스테이지를 진행하기 어렵습니다.",
    ),
    (
        "전투 화면에서 갑자기 종료돼요",
        "캐릭터들이 전투하는 도중 화면이 멈추더니 게임이 꺼졌습니다. 오류가 있는 것 같습니다.",
    ),
    (
        "게임 강제 종료 문제 확인 부탁드립니다",
        "평소에는 문제가 없었는데 오늘 전투 중 앱이 갑자기 종료됐습니다. 확인 부탁드립니다.",
    ),
    (
        "게임이 갑자기 꺼지는 현상",
        "전투 중에 예고 없이 게임이 종료됩니다. 기기 문제인지 게임 문제인지 확인하고 싶습니다.",
    ),
    (
        "전투를 끝내지 못했습니다",
        "거의 전투를 끝내가는 상황에서 게임이 종료됐습니다. 다시 도전해야 하는 상황이라 불편합니다.",
    ),
    (
        "강제 종료 이후 전투 기록 문의",
        "전투 중 게임이 꺼졌는데 해당 전투가 어떻게 처리됐는지 궁금합니다. 확인할 방법이 있을까요?",
    ),
    (
        "강제 종료로 인한 스태미나 확인 요청",
        "전투 도중 앱이 종료됐습니다. 이 과정에서 스태미나가 정상적으로 처리됐는지 확인 부탁드립니다.",
    ),
    (
        "전투 보상을 받지 못했습니다",
        "전투 중 게임이 갑자기 종료되어 보상을 받지 못했습니다. 이런 경우에는 보상을 받을 수 없는 건가요?",
    ),
    (
        "게임 오류로 진행 시간이 낭비됐어요",
        "시간을 들여 전투를 진행하고 있었는데 갑자기 게임이 꺼졌습니다. 이런 오류가 반복되지 않았으면 좋겠습니다.",
    ),
    (
        "강제 종료 오류가 언제 수정되나요?",
        "전투 도중 게임이 종료되는 현상이 발생하고 있습니다. 현재 확인 중인 오류인지, 언제 수정되는지 궁금합니다.",
    ),
    (
        "전투 중 오류가 발생하는 것 같습니다",
        "다른 화면에서는 문제가 없었는데 전투를 진행하는 도중 게임이 종료됐습니다. 전투 관련 오류인지 확인 부탁드립니다.",
    ),
    (
        "게임을 정상적으로 플레이하기 어렵습니다",
        "전투 중에 앱이 종료되는 일이 발생해서 게임을 계속하기 어렵습니다. 빠른 조치 부탁드립니다.",
    ),
    (
        "갑자기 게임이 종료되는데 해결 방법이 있나요?",
        "전투를 진행하다가 게임이 꺼졌습니다. 재설치나 설정 변경으로 해결할 수 있는 문제인지 알고 싶습니다.",
    ),
    (
        "전투 진행 중 접속이 끊겼습니다",
        "플레이하고 있었는데 갑자기 게임이 종료돼서 다시 접속해야 했습니다. 서버 문제인지 확인 부탁드립니다.",
    ),
    (
        "강제 종료 관련 문의드립니다",
        "게임을 이용하던 중 전투 화면에서 갑자기 종료되는 현상을 경험했습니다. 관련 오류가 접수되어 있는지 궁금합니다.",
    ),
]


def generate_crash_cs_ticket_record(
    user_id: int,
    crash_event_id: int,
    related_stage_id: int,
    crashed_at: datetime,
    rng: random.Random,
) -> dict[str, object]:
    """실제 Crash를 참조하는 open 상태의 CS 문의 record를 생성한다.

    CS 생성 여부는 호출자가 먼저 판정한다. 같은 RNG를 제목·본문 template
    선택, Crash 이후 60~86400초 지연 선택 순서로 소비한다. DB에 접근하지
    않으며 문의 시각을 분석 기간 안으로 제한하지 않는다.

    Args:
        user_id: Crash를 겪은 사용자의 양의 ID.
        crash_event_id: 저장된 실제 Crash Event의 양의 ID.
        related_stage_id: 실제 Crash 도전의 양의 Stage ID.
        crashed_at: 실제 Crash 종료 시각.
        rng: template과 문의 생성 시각 선택에 공유할 난수 생성기.

    Returns:
        category=crash, status=open인 ops.cs_tickets 삽입용 dict.
        related_payment_id는 None이며 Crash/Stage 참조를 포함한다.

    Raises:
        ValueError: ID가 양수가 아니거나 선택한 제목·본문이 저장 조건을
            만족하지 않는 경우.
    """
    if any(value <= 0 for value in [user_id, crash_event_id, related_stage_id]):
        raise ValueError("user_id, crash_event_id, related_stage_id must be positive")

    subject, content = rng.choice(CRASH_CS_TICKET_TEMPLATES)

    if not subject.strip() or 200 < len(subject):
        raise ValueError("subject must be non-empty and at most 200 characters")

    if not content.strip():
        raise ValueError("content must not be empty")

    random_seconds = rng.randint(60, 86400)

    created_at = crashed_at + timedelta(seconds=random_seconds)

    return {
        "user_id": user_id,
        "created_at": created_at,
        "category": "crash",
        "subject": subject,
        "content": content,
        "status": "open",
        "related_stage_id": related_stage_id,
        "related_payment_id": None,
        "related_crash_event_id": crash_event_id,
    }
