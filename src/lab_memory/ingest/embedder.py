"""Local ONNX embeddings via FastEmbed (runs cleanly on raven with zero extra API keys)."""

from __future__ import annotations

from functools import lru_cache
from typing import Iterable

from fastembed import TextEmbedding


@lru_cache(maxsize=2)
def _load_model(model_name: str) -> TextEmbedding:
    return TextEmbedding(model_name=model_name)


def embed_texts(texts: Iterable[str], model_name: str = "BAAI/bge-base-en-v1.5") -> list[list[float]]:
    items = list(texts)
    if not items:
        return []
    model = _load_model(model_name)
    return [vec.tolist() for vec in model.embed(items)]


def embed_query(query: str, model_name: str = "BAAI/bge-base-en-v1.5") -> list[float]:
    return embed_texts([query], model_name=model_name)[0]
