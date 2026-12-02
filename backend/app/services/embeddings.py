"""
Dense embeddings shared by indexing (Agent 1) and querying (HyDE).

Both sides MUST produce vectors in the same space, so they both call
embed_text() here. The sentence-transformers model is loaded once per
process and reused (loading it per chunk was very slow).

USE_REAL_LLAMA=false (local dev): deterministic pseudo-random 768-dim
vectors, so the pipeline runs without downloading anything.
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

from backend.app.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

EMBEDDING_DIM = 768
_RETRY_AFTER_SECONDS = 300

_model = None
_failed_at: float | None = None
_lock = threading.Lock()


def _get_model():
    """Load the sentence-transformers model once; None if it cannot load."""
    global _model, _failed_at
    if _model is not None:
        return _model
    if _failed_at is not None and time.time() - _failed_at < _RETRY_AFTER_SECONDS:
        return None
    with _lock:
        if _model is None:
            try:
                from sentence_transformers import SentenceTransformer

                logger.info(f"Loading embedding model {settings.EMBEDDING_MODEL} ...")
                _model = SentenceTransformer(settings.EMBEDDING_MODEL, device="cpu")
                _failed_at = None
                logger.info("Embedding model loaded.")
            except Exception as e:
                _failed_at = time.time()
                logger.error(f"Embedding model failed to load: {e}")
                return None
    return _model


def mock_embedding(text: str) -> list[float]:
    """Deterministic pseudo-random unit vector (local dev / fallback)."""
    rng = np.random.RandomState(seed=len(text) % 10000)
    vec = rng.randn(EMBEDDING_DIM).astype(np.float32)
    vec = vec / np.linalg.norm(vec)
    return vec.tolist()


def embed_text(text: str) -> list[float]:
    """Return a normalized 768-dim embedding for one text."""
    if settings.USE_REAL_LLAMA:
        model = _get_model()
        if model is not None:
            try:
                return model.encode(text, normalize_embeddings=True).tolist()
            except Exception as e:
                logger.error(f"Real dense embedding failed: {e}. Falling back to mock.")
    return mock_embedding(text)


def embed_texts(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """Batch version of embed_text (much faster for many chunks)."""
    if not texts:
        return []
    if settings.USE_REAL_LLAMA:
        model = _get_model()
        if model is not None:
            try:
                vectors = model.encode(
                    texts,
                    batch_size=batch_size,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                )
                return [v.tolist() for v in vectors]
            except Exception as e:
                logger.error(f"Batch embedding failed: {e}. Falling back to mock.")
    return [mock_embedding(t) for t in texts]
