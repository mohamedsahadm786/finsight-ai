"""
HyDE — Hypothetical Document Embeddings.

Step 1 of the RAG pipeline.

Problem: A short user question like "What is the DSCR threshold?" has a very
different embedding from the document chunk that contains the answer:
"The Debt Service Coverage Ratio shall not fall below 1.20x per Section 7.1."

Solution: Ask a fast hosted model (gpt-4o-mini) to generate a FAKE hypothetical answer that
sounds like financial document language. Embed THAT hypothetical answer
(not the original question) and use it as the dense search query.

The hypothetical answer doesn't need to be factually correct — it just needs
to sound like the kind of text that would appear in a financial document,
so its embedding lands close to the real answer chunk in vector space.

Cost: a fraction of a cent per query with gpt-4o-mini.
Locally: the LLM call is mocked if OPENAI_API_KEY is empty.
         Dense embedding is mocked (same as Agent 1).
"""

import logging

import numpy as np

from backend.app.config import get_settings
from backend.app.services import llm_client
from backend.app.services.embeddings import embed_text

logger = logging.getLogger(__name__)
settings = get_settings()


# ---------------------------------------------------------------------------
# Generate hypothetical answer with a fast hosted model
# ---------------------------------------------------------------------------
HYDE_SYSTEM_PROMPT = (
    "You are a financial document assistant. Given a user question about a "
    "financial document (annual report, credit agreement, earnings call), "
    "write a short hypothetical answer (2-3 sentences) that sounds like it "
    "came directly from that document. Use formal financial language. "
    "The answer does NOT need to be factually correct — it just needs to "
    "sound like real financial document text so we can use it for search."
)


def _mock_hypothetical(question: str) -> str:
    return (
        f"Based on the financial statements and covenant requirements, "
        f"the analysis indicates that {question} The relevant metrics "
        f"and financial ratios are disclosed in the accompanying notes "
        f"to the consolidated financial statements for the fiscal year."
    )


def _generate_hypothetical_answer(question: str) -> str:
    """
    Ask a fast hosted model (gpt-4o-mini by default) for a short
    document-style hypothetical answer.

    If no API key is set (local dev), returns a mock hypothetical answer.
    """
    if not llm_client.has_llm_key():
        logger.info("HyDE: no LLM API key set, using mock hypothetical answer")
        return _mock_hypothetical(question)

    try:
        hypothetical, _ = llm_client.chat(
            "fast",
            [
                {"role": "system", "content": HYDE_SYSTEM_PROMPT},
                {"role": "user", "content": question},
            ],
            temperature=0.7,
            max_tokens=150,
        )
        if not hypothetical:
            return _mock_hypothetical(question)
        logger.info(f"HyDE: Generated hypothetical answer ({len(hypothetical)} chars)")
        return hypothetical

    except Exception as e:
        logger.error(f"HyDE: LLM call failed: {e}. Using mock fallback.")
        return _mock_hypothetical(question)


# ---------------------------------------------------------------------------
# Embed the hypothetical answer — same approach as Agent 1
# ---------------------------------------------------------------------------
def _embed_hypothetical(text: str) -> list[float]:
    """
    Generate a 768-dim dense embedding for the hypothetical answer.

    Uses the SAME shared embedding function as Agent 1 so the query vector
    lives in the same vector space as the indexed chunks.
    """
    return embed_text(text)


# ---------------------------------------------------------------------------
# Public function — called by the RAG service
# ---------------------------------------------------------------------------
def generate_hyde_embedding(question: str) -> tuple[list[float], str]:
    """
    Full HyDE step: question → hypothetical answer → dense embedding.

    Returns:
        tuple of (embedding_vector, hypothetical_answer_text)
        - embedding_vector: 768-dim list[float] for Qdrant dense search
        - hypothetical_answer_text: the generated text (logged for debugging)
    """
    logger.info(f"HyDE: Processing question: '{question[:80]}...'")

    # Step 1: Generate hypothetical answer
    hypothetical = _generate_hypothetical_answer(question)

    # Step 2: Embed the hypothetical answer
    embedding = _embed_hypothetical(hypothetical)

    logger.info(f"HyDE: Embedding generated (dim={len(embedding)})")
    return embedding, hypothetical