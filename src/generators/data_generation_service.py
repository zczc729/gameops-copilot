"""기존 ``python -m src.generators.data_generation_service`` CLI 진입점.

구현과 일반 import는 ``src.services.data_generation_service``을 사용한다.
"""

from src.services.data_generation_service import main


if __name__ == "__main__":
    main()
