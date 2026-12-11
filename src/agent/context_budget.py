from typing import Callable, List, Dict, Optional
from copy import deepcopy
from tokenizers import Tokenizer
from dataclasses import dataclass
import json
import os
from hashlib import sha256
from pathlib import Path
import httpx

from src.agent.answer import build_answer_messages
from src.agent.prompts.answer import DEFAULT_PROMPT_VERSION
from src.agent.evidence_processor import (
    ProcessedAnswerEvidence,
    format_processed_answer_evidence,
    limit_computation_results,
)

from src.agent.answer import MAX_ANSWER_OUTPUT_TOKENS

from src.agent.state import AgentState
from src.agent.answer_context import (
    prepare_answer_context,
    format_selected_sql_evidence,
)
from src.agent.evidence_processor import process_answer_evidence


@dataclass
class AnswerTokenizer:
    tokenizer: Tokenizer
    model_digest: str
    manifest_sha256: str
    tokenizer_digest: str
    vocab_size: int
    renderer: str
    runner: str


@dataclass(frozen=True)
class AnswerRuntimeInfo:
    model: str
    model_digest: str
    server_version: str
    runner: str
    context_window: int


INPUT_HEADROOM_TOKENS = 64
SUPPORTED_OLLAMA_VERSIONS = ("0.40.19", "0.40.21")


def count_answer_input_tokens(
    tokenizer: Tokenizer,
    messages: List[Dict[str, str]],
) -> int:
    """Gemma 4 Answer 요청의 전체 입력 토큰 수를 측정한다."""

    if not isinstance(messages, (list, tuple)) or len(messages) != 2:
        raise ValueError("Exactly two messages are required.")

    if not all(isinstance(message, dict) for message in messages):
        raise ValueError("Each message must be a dictionary.")

    if messages[0].get("role") != "system" or messages[1].get("role") != "user":
        raise ValueError("Expected system and user messages in order.")

    if not all(isinstance(message.get("content"), str) for message in messages):
        raise ValueError("Message content must be a string.")

    system_content = messages[0]["content"].strip()
    user_content = messages[1]["content"].strip()

    rendered = (
        f"<bos><|turn>system\n{system_content}<turn|>\n"
        f"<|turn>user\n{user_content}<turn|>\n"
        "<|turn>model\n"
    )

    return len(tokenizer.encode(rendered, add_special_tokens=False).ids)


def load_answer_tokenizer() -> AnswerTokenizer:
    """설치된 Gemma 4 E4B 모델과 일치하는 토크나이저를 로딩한다."""

    model_root = Path(os.environ.get("OLLAMA_MODELS", "~/.ollama/models")).expanduser()

    manifest_path = model_root / "manifests/registry.ollama.ai/library/gemma4/e4b"

    manifest = manifest_path.read_bytes()
    manifest_data = json.loads(manifest)

    def read_verified_blob(digest: str) -> bytes:
        path = model_root / "blobs" / digest.replace(":", "-")
        content = path.read_bytes()
        actual_digest = "sha256:" + sha256(content).hexdigest()

        if actual_digest != digest:
            raise ValueError(f"Ollama blob does not match its digest: {path.name}")

        return content

    config = json.loads(read_verified_blob(manifest_data["config"]["digest"]))

    renderer = config.get("renderer")
    runner = manifest_data.get("runner")

    if renderer != "gemma4" or runner != "mlx":
        raise ValueError("Unsupported Answer tokenizer renderer or runner.")

    layers = manifest_data["layers"]

    (tokenizer_digest,) = [
        item["digest"] for item in layers if item.get("name") == "tokenizer.json"
    ]

    (model_digest,) = [
        item["digest"]
        for item in layers
        if item["mediaType"] == "application/vnd.docker.distribution.manifest.v2+json"
    ]

    original = json.loads(read_verified_blob(model_digest))

    if not any(
        item.get("name") == "tokenizer.json" and item["digest"] == tokenizer_digest
        for item in original["layers"]
    ):
        raise ValueError("Tag and original model manifests disagree on tokenizer.")

    tokenizer = Tokenizer.from_buffer(read_verified_blob(tokenizer_digest))

    tokenizer.no_truncation()
    tokenizer.no_padding()

    return AnswerTokenizer(
        tokenizer=tokenizer,
        model_digest=model_digest.removeprefix("sha256:"),
        manifest_sha256=sha256(manifest).hexdigest(),
        tokenizer_digest=tokenizer_digest,
        vocab_size=tokenizer.get_vocab_size(),
        renderer=renderer,
        runner=runner,
    )


def verify_answer_runtime(
    client: httpx.Client,
    answer_tokenizer: AnswerTokenizer,
) -> AnswerRuntimeInfo:
    """Answer 모델의 실행 환경과 Context Window를 검증한다."""

    model = "gemma4:e4b"

    def native_json(endpoint: str) -> dict:
        try:
            response = client.get(endpoint)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Ollama {endpoint} returned HTTP {exc.response.status_code}."
            ) from exc
        except httpx.RequestError as exc:
            raise RuntimeError(f"Ollama {endpoint} request failed: {exc}") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"Ollama {endpoint} returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"Ollama {endpoint} must return a JSON object.")
        return payload

    version = native_json("/api/version").get("version")
    if not isinstance(version, str) or not version:
        raise RuntimeError(
            f"Ollama /api/version returned an invalid version: {version!r}."
        )
    if version not in SUPPORTED_OLLAMA_VERSIONS:
        supported = ", ".join(SUPPORTED_OLLAMA_VERSIONS)
        raise RuntimeError(f"Ollama version mismatch: expected one of {supported}, got {version!r}.")

    models = native_json("/api/ps").get("models")
    if not isinstance(models, list) or not all(
        isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]
        for row in models
    ):
        raise RuntimeError(
            "Ollama /api/ps must return a models list with named entries."
        )
    loaded = next((row for row in models if row["name"] == model), None)
    if loaded is None:
        raise RuntimeError(
            f"Ollama /api/ps does not report a loaded model for {model}."
        )

    digest = loaded.get("digest")
    if not isinstance(digest, str) or not digest:
        raise RuntimeError(
            f"Ollama /api/ps returned an invalid digest for {model}: {digest!r}."
        )
    digest = digest.removeprefix("sha256:")
    if digest != answer_tokenizer.model_digest:
        raise RuntimeError(
            f"Ollama {model} digest mismatch: local {answer_tokenizer.model_digest!r}, "
            f"running {digest!r}."
        )

    runner = loaded.get("runner")
    if runner != "mlx" or runner != answer_tokenizer.runner:
        raise RuntimeError(
            f"Ollama {model} runner mismatch: expected 'mlx', "
            f"local {answer_tokenizer.runner!r}, running {runner!r}."
        )

    window = loaded.get("context_length")
    if type(window) is not int or window <= 0:
        raise RuntimeError(
            f"Ollama /api/ps context_length for {model} must be a positive integer, got {window!r}."
        )

    return AnswerRuntimeInfo(
        model=model,
        model_digest=digest,
        server_version=version,
        runner=runner,
        context_window=window,
    )


def calculate_input_token_budget(
    context_window: int,
    max_output_tokens: int = MAX_ANSWER_OUTPUT_TOKENS,
    headroom_tokens: int = INPUT_HEADROOM_TOKENS,
) -> int:
    """전체 입력에 사용할 수 있는 최대 토큰 수를 계산한다."""

    if type(context_window) is not int:
        raise ValueError("Context window must be an integer.")

    if type(max_output_tokens) is not int:
        raise ValueError("Max output tokens must be an integer.")

    if type(headroom_tokens) is not int:
        raise ValueError("Headroom tokens must be an integer.")

    if context_window <= 0:
        raise ValueError("Context window must be positive.")

    if max_output_tokens <= 0:
        raise ValueError("Max output tokens must be positive.")

    if headroom_tokens < 0:
        raise ValueError("Headroom tokens must not be negative.")

    total = context_window - max_output_tokens - headroom_tokens

    if total <= 0:
        raise ValueError("Input token budget must be positive.")

    return total


def fit_computation_budget(
    evidence: ProcessedAnswerEvidence,
    tokenizer: Tokenizer,
    question: str,
    input_budget: int,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
) -> Optional[ProcessedAnswerEvidence]:
    """입력 예산에 맞춰 파생 계산값의 포함 범위를 결정한다."""

    def measure_tokens(candidate: ProcessedAnswerEvidence) -> int:
        context = format_processed_answer_evidence(candidate)
        messages = build_answer_messages(
            question, context, prompt_version
        )

        return count_answer_input_tokens(tokenizer, messages)

    # 전체 계산값 개수 확인
    total_count = sum(
        len(group["values"])
        for group in evidence.grouped_computations["groups"]
    )

    # 모든 계산값을 포함해도 예산을 충족하는 경우
    if measure_tokens(evidence) <= input_budget:
        return evidence

    if total_count == 0:
        return None

    # 계산값을 모두 제외한 근거 구성
    best = limit_computation_results(evidence, 0)

    # 계산값을 모두 제외해도 예산을 초과하는 경우
    if measure_tokens(best) > input_budget:
        return None

    # 이진 탐색으로 포함할 계산값 개수 결정
    low = 1
    high = total_count - 1

    while low <= high:
        mid = (low + high) // 2

        candidate = limit_computation_results(evidence, mid)
        input_tokens = measure_tokens(candidate)

        if input_tokens <= input_budget:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1

    return best


def fit_answer_evidence_budget(
    state: AgentState,
    tokenizer: Tokenizer,
    input_budget: int,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    *,
    legacy_context: bool = False,
) -> Optional[ProcessedAnswerEvidence]:
    """전달 형식의 전체 메시지에 맞춰 답변 근거의 포함 범위를 결정한다.

    Legacy는 선택된 원본 근거에서 계산 가능한 내부 값을 모두 보존한다.
    Full 형식은 기존 평가의 계산값 예산 정책을 사용한다.
    """

    question = state["question"]
    route = state["route"]

    sql_result = state.get("sql_result")
    rag_documents = state.get("rag_documents") or []

    row_count = (
        len(sql_result.rows)
        if route in ("sql", "both")
        and state.get("sql_generation_status") == "success"
        and state.get("sql_execution_status") == "success"
        and sql_result is not None
        else 0
    )

    document_count = (
        len(rag_documents)
        if route in ("rag", "both")
        else 0
    )

    def prepare_evidence(rows: int, documents: int) -> ProcessedAnswerEvidence:
        return process_answer_evidence(
            prepare_answer_context(
                state,
                included_row_count=rows,
                included_document_count=documents,
            )
        )

    original_counts = (row_count, document_count)
    evidence = prepare_evidence(row_count, document_count)

    def original_fits(candidate: ProcessedAnswerEvidence) -> bool:
        context = (
            candidate.prepared.context if legacy_context
            else format_processed_answer_evidence(limit_computation_results(candidate, 0))
        )
        messages = build_answer_messages(question, context, prompt_version)
        return count_answer_input_tokens(tokenizer, messages) <= input_budget

    if legacy_context:
        if original_fits(evidence):
            return deepcopy(evidence)
    else:
        fitted = fit_computation_budget(
            evidence, tokenizer, question, input_budget, prompt_version
        )
        if fitted is not None:
            return fitted

    rejected_counts = original_counts

    while True:
        can_reduce_sql = row_count > 1
        can_reduce_rag = document_count > 1

        if not can_reduce_sql and not can_reduce_rag:
            return None

        if can_reduce_sql and can_reduce_rag:
            prepared = evidence.prepared
            sql_context = (
                prepared.sql_evidence.context if legacy_context
                else format_selected_sql_evidence(
                    prepared.sql_evidence.query,
                    prepared.sql_evidence.payload,
                    compact=True,
                )
            )

            sql_tokens = len(
                tokenizer.encode(
                    sql_context, add_special_tokens=False
                ).ids
            )

            rag_tokens = len(
                tokenizer.encode(
                    prepared.rag_evidence.context,
                    add_special_tokens=False,
                ).ids
            )

            if sql_tokens >= rag_tokens:
                row_count = max(1, row_count // 2)
            else:
                document_count -= 1

        elif can_reduce_sql:
            row_count = 1

        else:
            document_count = 1

        evidence = prepare_evidence(row_count, document_count)
        if original_fits(evidence):
            break
        rejected_counts = (row_count, document_count)

    def fit_original(rows: int, documents: int) -> Optional[ProcessedAnswerEvidence]:
        if (rows, documents) in (original_counts, rejected_counts):
            return None
        candidate = prepare_evidence(rows, documents)
        return candidate if original_fits(candidate) else None

    def restore_prefix(
        count: int,
        total: int,
        best: ProcessedAnswerEvidence,
        fit_candidate: Callable[[int], Optional[ProcessedAnswerEvidence]],
    ) -> tuple[int, ProcessedAnswerEvidence]:
        # Truncation indicators change at the full prefix and can reduce token cost.
        # Checking one item short also avoids bisection for a small overflow.
        for endpoint in (total, total - 1):
            if endpoint <= count:
                return count, best
            candidate = fit_candidate(endpoint)
            if candidate is not None:
                return endpoint, candidate

        high = total - 2
        while count < high:
            mid = (count + high + 1) // 2
            candidate = fit_candidate(mid)
            if candidate is None:
                high = mid - 1
            else:
                count, best = mid, candidate
        return count, best

    row_count, evidence = restore_prefix(
        row_count, original_counts[0], evidence,
        lambda rows: fit_original(rows, document_count),
    )
    _, evidence = restore_prefix(
        document_count, original_counts[1], evidence,
        lambda documents: fit_original(row_count, documents),
    )

    if legacy_context:
        return deepcopy(evidence)
    if not evidence.grouped_computations["groups"]:
        return evidence
    return fit_computation_budget(
        evidence, tokenizer, question, input_budget, prompt_version
    )
