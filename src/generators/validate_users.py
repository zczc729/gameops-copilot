"""기존 ``python -m src.generators.validate_users`` CLI 진입점.

구현과 일반 import는 ``src.validate_users``을 사용한다.
"""

from src.validate_users import main


if __name__ == "__main__":
    main()
