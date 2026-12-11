"""기존 ``python -m src.generators.user_generator`` CLI 진입점.

구현과 일반 import는 ``src.services.user_service``을 사용한다.
"""

from src.services.user_service import main


if __name__ == "__main__":
    main()
