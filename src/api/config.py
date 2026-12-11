import os
from dataclasses import dataclass
from dotenv import load_dotenv
from urllib.parse import urlsplit
import math
import re
from unicodedata import category


@dataclass(frozen=True)
class APISettings:
    """API 서비스 실행에 필요한 환경 설정을 보관한다."""

    ollama_base_url: str = "http://127.0.0.1:11435"

    llm_timeout: float = 120.0

    llm_max_retries: int = 0

    max_concurrent_requests: int = 1

    @property
    def openai_base_url(self) -> str:
        """OpenAI 호환 API의 기본 주소를 반환한다."""

        return self.ollama_base_url.rstrip("/") + "/v1"

    def __post_init__(self) -> None:
        """API 서비스 설정의 유효성을 검증한다."""

        url = self.ollama_base_url
        # urlsplit strips some whitespace and control characters before parsing.
        if any(char.isspace() or category(char) == "Cc" for char in url):
            raise ValueError("Ollama URL must not contain whitespace or control characters.")

        parsed = urlsplit(url)

        if parsed.scheme not in ["http", "https"]:
            raise ValueError("Ollama URL must use HTTP or HTTPS.")
        if parsed.hostname is None:
            raise ValueError("Ollama URL must contain a hostname.")
        if parsed.path not in ["", "/"]:
            raise ValueError("Ollama URL must not contain an API path.")
        if "?" in url or "#" in url:
            raise ValueError("Ollama URL must not contain a query or fragment.")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Ollama URL must not contain credentials.")

        authority = parsed.netloc
        if authority.startswith("["):
            # urlsplit validates the IP literal but can ignore text after the closing bracket.
            suffix = authority.partition("]")[2]
            if suffix and not suffix.startswith(":"):
                raise ValueError("Ollama URL has an invalid authority.")
        else:
            hostname = parsed.hostname.encode("idna")
            if not re.fullmatch(rb"[A-Za-z0-9._-]+", hostname):
                raise ValueError("Ollama URL has an invalid hostname.")

        if authority.endswith(":"):
            raise ValueError("Ollama URL must include a port number after ':'.")

        port = parsed.port
        if port is not None and not (1 <= port <= 65535):
            raise ValueError("Ollama URL port must be between 1 and 65535.")

        if not math.isfinite(self.llm_timeout) or self.llm_timeout <= 0:
            raise ValueError("LLM timeout must be finite and positive.")

        if self.llm_max_retries != 0:
            raise ValueError("LLM max retries must be 0.")

        if self.max_concurrent_requests != 1:
            raise ValueError("Max concurrent requests must be 1.")


def load_api_settings() -> APISettings:
    """환경변수를 읽어 API 서비스 설정을 생성한다."""

    load_dotenv()

    default = APISettings()

    ollama_base_url = os.getenv(
        "GAMEOPS_OLLAMA_SERVER_URL",
        default.ollama_base_url,
    )

    llm_timeout = float(
        os.getenv(
            "GAMEOPS_LLM_TIMEOUT",
            str(default.llm_timeout),
        )
    )

    llm_max_retries = int(
        os.getenv(
            "GAMEOPS_LLM_MAX_RETRIES",
            str(default.llm_max_retries),
        )
    )

    max_concurrent_requests = int(
        os.getenv(
            "GAMEOPS_MAX_CONCURRENT_REQUESTS",
            str(default.max_concurrent_requests),
        )
    )

    return APISettings(
        ollama_base_url=ollama_base_url,
        llm_timeout=llm_timeout,
        llm_max_retries=llm_max_retries,
        max_concurrent_requests=max_concurrent_requests,
    )
