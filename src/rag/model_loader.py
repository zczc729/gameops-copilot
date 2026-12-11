from sentence_transformers import SentenceTransformer
from sentence_transformers import CrossEncoder


def create_embedding_model(
    device: str = "mps",
) -> SentenceTransformer:
    return SentenceTransformer(
        "Qwen/Qwen3-Embedding-0.6B",
        device=device,
    )


def create_bge_m3_model(
    device: str = "mps",
) -> SentenceTransformer:
    return SentenceTransformer(
        "BAAI/bge-m3",
        device=device,
    )


def create_reranker_model(
    device: str = "mps",
) -> CrossEncoder:
    prompts = {
        "gameops": (
            "Given a question about game operations, identify passages "
            "that directly provide the evidence needed to answer the question. "
            "Prefer complete answers over passages that only discuss a related topic."
        )
    }

    return CrossEncoder(
        "Qwen/Qwen3-Reranker-0.6B",
        device=device,
        prompts=prompts,
        default_prompt_name="gameops",
    )
    


