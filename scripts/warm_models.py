"""
Pre-download and check every model and service the server uses.

Run inside the API container after `docker compose up` (the deploy script
does this). Downloads land in the shared Hugging Face cache volume, so the
API and the Celery worker start fast afterwards.

    docker exec finsight-api python scripts/warm_models.py

Exit code is the number of failed checks (0 = all good).
"""

import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.app.config import get_settings  # noqa: E402

settings = get_settings()
failures = 0


def check(name, fn):
    global failures
    start = time.time()
    try:
        detail = fn()
        extra = f" — {detail}" if detail else ""
        print(f"  ✓ {name} ({time.time() - start:.1f}s){extra}", flush=True)
    except Exception as e:  # report and keep going
        failures += 1
        print(f"  ✗ {name}: {type(e).__name__}: {str(e)[:300]}", flush=True)


def embeddings():
    from backend.app.services.embeddings import _get_model

    model = _get_model()
    if model is None:
        raise RuntimeError(f"could not load {settings.EMBEDDING_MODEL}")
    dim = len(model.encode("debt service coverage ratio"))
    if dim != 768:
        raise RuntimeError(f"expected 768 dimensions, got {dim}")
    return settings.EMBEDDING_MODEL


def reranker():
    from backend.rag.reranker import _get_cross_encoder

    ce = _get_cross_encoder()
    if ce is None or ce == "FAILED":
        raise RuntimeError("cross-encoder failed to load")
    ce.predict([("What is the DSCR?", "The DSCR was 1.34x in FY2024.")])
    return settings.RERANKER_MODEL


def bm25():
    from fastembed import SparseTextEmbedding

    model = SparseTextEmbedding(model_name="Qdrant/bm25")
    vec = list(model.embed(["The borrower breached the leverage covenant."]))[0]
    if len(vec.indices) == 0:
        raise RuntimeError("empty sparse vector")
    return "Qdrant/bm25"


def finbert(path):
    def _check():
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        tok = AutoTokenizer.from_pretrained(path)
        model = AutoModelForSequenceClassification.from_pretrained(path)
        model.eval()
        with torch.no_grad():
            out = model(**tok("Revenue fell sharply.", return_tensors="pt"))
        return f"{out.logits.shape[-1]} labels"
    return _check


def xgboost_model():
    from backend.agents.agent_5_risk_scorer import _load_medians, _load_model, _load_thresholds

    _load_model()
    _load_medians()
    _load_thresholds()
    return "credit_risk_model.pkl + medians + thresholds"


def spacy_model():
    import spacy

    spacy.load("en_core_web_sm")
    return "en_core_web_sm"


def llm(role):
    def _check():
        from backend.app.services import llm_client

        text, _ = llm_client.chat(
            role,
            [{"role": "user", "content": "Reply with the single word: ready"}],
            temperature=0,
            max_tokens=5,
        )
        return f"{llm_client.model_for(role)} replied {text[:20]!r}"
    return _check


def storage():
    from backend.app.services import storage_service

    storage_service.ensure_bucket_exists()
    key = f"healthcheck/{uuid.uuid4()}.txt"
    storage_service.upload_file(b"ok", key, content_type="text/plain")
    assert storage_service.download_file(key) == b"ok"
    storage_service.delete_file(key)
    return storage_service.bucket_name()


def main() -> int:
    print("Checking models and services:", flush=True)
    check("Embedding model", embeddings)
    check("Re-ranker", reranker)
    check("BM25 sparse model", bm25)
    check("FinBERT sentiment", finbert("models/finbert-sentiment"))
    check("FinBERT breach", finbert("models/finbert-breach"))
    check("XGBoost risk model", xgboost_model)
    check("spaCy", spacy_model)
    check("LLM (Llama 3.1 8B: extraction + chat)", llm("llama"))
    check("LLM (report writer)", llm("report"))
    check("Document storage", storage)
    return failures


if __name__ == "__main__":
    sys.exit(main())
