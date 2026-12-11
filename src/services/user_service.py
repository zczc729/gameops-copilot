import argparse
from collections import Counter
from typing import Sequence

from src.generation_config import DEFAULT_RANDOM_SEED
from src.generators.initial_user_generator import build_users
from src.models.user_models import GeneratedUser
from src.repositories.master_data_repository import fetch_required_exp_by_level
from src.repositories.user_repository import (
    ensure_users_table_is_empty,
    reset_generated_user_data,
    save_users,
)


def print_generation_summary(
    users: Sequence[GeneratedUser],
    seed: int,
) -> None:
    """사용자 생성 결과의 인원수와 주요 분포를 표준 출력에 표시한다.

    Args:
        users: 요약할 생성 사용자 시퀀스.
        seed: 결과와 함께 표시할 전역 난수 seed.
    """
    platform_counts = Counter(
        user.platform
        for user in users
    )

    player_type_counts = Counter(
        user.player_type
        for user in users
    )

    payer_counts = Counter(
        user.payer_profile
        for user in users
    )

    print()
    print("사용자 생성 완료")
    print(f"난수 시드: {seed}")
    print(f"총 사용자: {len(users)}명")
    print(f"플랫폼: {dict(platform_counts)}")
    print(f"플레이 성향: {dict(player_type_counts)}")
    print(f"결제 성향: {dict(payer_counts)}")


def parse_arguments() -> argparse.Namespace:
    """사용자 생성 스크립트의 명령행 옵션을 해석한다.

    Returns:
        정수 ``seed``와 bool ``reset`` 속성을 가진 명령행 인자 Namespace.

    Raises:
        SystemExit: 인자가 유효하지 않거나 도움말 출력이 요청된 경우.
    """
    parser = argparse.ArgumentParser(
        description="GameOps Copilot 합성 사용자 생성기"
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_RANDOM_SEED,
        help="난수 시드",
    )

    parser.add_argument(
        "--reset",
        action="store_true",
        help="기존 사용자 및 연결된 합성 로그를 모두 삭제",
    )

    return parser.parse_args()


def main() -> None:
    """사용자 초기화 확인부터 생성·저장·요약까지 순서대로 실행한다.

    ``--reset``이면 기존 사용자와 참조 데이터를 먼저 초기화하고, 그렇지
    않으면 사용자 테이블이 비어 있을 때만 저장을 진행한다.

    Raises:
        SystemExit: 명령행 인자가 유효하지 않거나 도움말이 요청된 경우.
        RuntimeError: 기존 사용자가 있거나 생성 분포 설정이 유효하지 않은
            경우.
        SQLAlchemyError: 데이터베이스 조회·초기화·저장이 실패한 경우.
    """
    arguments = parse_arguments()

    if arguments.reset:
        reset_generated_user_data()
    else:
        ensure_users_table_is_empty()

    required_exp_by_level = fetch_required_exp_by_level()

    users = build_users(
        seed=arguments.seed,
        required_exp_by_level=required_exp_by_level
    )

    save_users(users)

    print_generation_summary(
        users=users,
        seed=arguments.seed,
    )


if __name__ == "__main__":
    main()
