"""
Agent 2 — Financial Ratio Extractor.

Reads all chunk texts from state and extracts 5 target financial ratios
using the fine-tuned LLaMA model (map-reduce approach).

Locally (USE_REAL_LLAMA=false): Returns hardcoded mock ratios instantly.
Server (USE_REAL_LLAMA=true, LLAMA_BACKEND=api, the default): hosted
Llama 3.1 8B Instruct through OpenRouter, map-reduce over chunk batches.
GPU server (LLAMA_BACKEND=local): loads LLaMA 3.1 8B + the QLoRA adapter.

Target ratios:
  1. DSCR (Debt Service Coverage Ratio)
  2. Leverage Ratio (Total Debt / EBITDA)
  3. Interest Coverage Ratio (EBIT / Interest Expense)
  4. Current Ratio (Current Assets / Current Liabilities)
  5. Net Profit Margin (Net Income / Revenue)
"""

import json
import logging
import time
from typing import Any, Optional

from backend.app.config import get_settings
from backend.app.database.session import SyncSessionLocal
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.extracted_ratio import ExtractedRatio

logger = logging.getLogger(__name__)
settings = get_settings()


# ---------------------------------------------------------------------------
# Mock LLaMA extraction — used locally
# ---------------------------------------------------------------------------
def _mock_extract_ratios(chunks: list[str]) -> dict[str, Any]:
    """
    Returns hardcoded financial ratios instantly.
    Used when USE_REAL_LLAMA=false (local development).
    """
    return {
        "dscr": 1.34,
        "leverage_ratio": 4.8,
        "interest_coverage": 3.2,
        "current_ratio": 0.92,
        "net_profit_margin": 0.08,
        "ratios_found_count": 5,
        "raw_extraction": {"mock": True, "source": "hardcoded_values"},
    }


# ---------------------------------------------------------------------------
# Real LLaMA extraction — used on EC2 only
# ---------------------------------------------------------------------------
def _real_extract_ratios(chunks: list[str]) -> dict[str, Any]:
    """
    Uses the fine-tuned LLaMA 3.1 8B + QLoRA adapter to extract ratios.
    Only runs on EC2 where USE_REAL_LLAMA=true and sufficient RAM is available.

    Map-reduce approach:
    - MAP: Process chunks in batches of 5, ask LLaMA to find any ratios
    - REDUCE: Merge partial results, deduplicate, pick most specific values
    """
    try:
        import torch
        from transformers import AutoTokenizer, AutoModelForCausalLM, BitsAndBytesConfig
        from peft import PeftModel

        logger.info("Loading LLaMA 3.1 8B with QLoRA adapter...")

        # Load base model in 4-bit quantization
        bnb_config = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_compute_dtype=torch.float16,
        )
        base_model = AutoModelForCausalLM.from_pretrained(
            "NousResearch/Meta-Llama-3.1-8B-Instruct",
            quantization_config=bnb_config,
            device_map="auto",
        )

        # Load fine-tuned LoRA adapter
        model = PeftModel.from_pretrained(base_model, "models/llama-finance-adapter")
        tokenizer = AutoTokenizer.from_pretrained("models/llama-finance-adapter")

        if tokenizer.pad_token is None:
            tokenizer.pad_token = tokenizer.eos_token

        logger.info("LLaMA loaded. Starting map-reduce extraction...")

        # --- MAP phase: process chunks in batches of 5 ---
        all_partial_results = []
        batch_size = 5

        for i in range(0, len(chunks), batch_size):
            batch = chunks[i:i + batch_size]
            combined_text = "\n\n".join(batch)

            prompt = f"""<|begin_of_text|><|start_header_id|>user<|end_header_id|>

You are a financial analyst. Extract the following ratios from this document excerpt.
Return ONLY a JSON object with these keys (use null if not found):
- dscr (Debt Service Coverage Ratio)
- leverage_ratio (Total Debt / EBITDA)
- interest_coverage (EBIT / Interest Expense)
- current_ratio (Current Assets / Current Liabilities)
- net_profit_margin (Net Income / Revenue)

Document excerpt:
{combined_text[:3000]}

<|eot_id|><|start_header_id|>assistant<|end_header_id|>

"""
            inputs = tokenizer(prompt, return_tensors="pt", truncation=True, max_length=4096)
            inputs = {k: v.to(model.device) for k, v in inputs.items()}

            with torch.no_grad():
                outputs = model.generate(
                    **inputs,
                    max_new_tokens=256,
                    temperature=0.1,
                    do_sample=False,
                )

            response = tokenizer.decode(outputs[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True)

            # Try to parse JSON from response
            try:
                # Find JSON in the response
                json_start = response.find("{")
                json_end = response.rfind("}") + 1
                if json_start >= 0 and json_end > json_start:
                    partial = json.loads(response[json_start:json_end])
                    all_partial_results.append(partial)
            except json.JSONDecodeError:
                logger.warning(f"Failed to parse LLaMA response for batch {i // batch_size}")

        # --- REDUCE phase: merge partial results ---
        merged = {
            "dscr": None,
            "leverage_ratio": None,
            "interest_coverage": None,
            "current_ratio": None,
            "net_profit_margin": None,
        }

        for partial in all_partial_results:
            for key in merged:
                if merged[key] is None and partial.get(key) is not None:
                    try:
                        merged[key] = float(partial[key])
                    except (ValueError, TypeError):
                        pass

        ratios_found = sum(1 for v in merged.values() if v is not None)

        return {
            **merged,
            "ratios_found_count": ratios_found,
            "raw_extraction": {
                "mock": False,
                "partial_results": all_partial_results,
                "batches_processed": len(all_partial_results),
            },
        }

    except Exception as e:
        logger.error(f"Real LLaMA extraction failed: {e}. Falling back to mock.")
        return _mock_extract_ratios(chunks)


# ---------------------------------------------------------------------------
# Hosted Llama 3.1 8B extraction (LLAMA_BACKEND=api) — runs on a CPU server
# ---------------------------------------------------------------------------
RATIO_KEYS = ["dscr", "leverage_ratio", "interest_coverage", "current_ratio", "net_profit_margin"]

EXTRACTION_SYSTEM_PROMPT = (
    "You are a financial analyst. You extract financial ratios from document "
    "excerpts and reply with a single JSON object and nothing else."
)

EXTRACTION_USER_TEMPLATE = """Extract the following ratios from this document excerpt.
Return ONLY a JSON object with exactly these keys (use null if not found):
- dscr (Debt Service Coverage Ratio)
- leverage_ratio (Total Debt / EBITDA)
- interest_coverage (EBIT / Interest Expense)
- current_ratio (Current Assets / Current Liabilities)
- net_profit_margin (Net Income / Revenue, as a decimal fraction, e.g. 0.08 for 8%)

Rules:
- Use plain numbers (1.34, not "1.34x").
- If a ratio is not stated but both of its inputs are clearly given in the
  excerpt for the same period, compute it.
- Prefer the most recent period. Do not guess.

Document excerpt:
{excerpt}"""

# Words that make a chunk likely to contain one of the five ratios.
_RATIO_HINTS = (
    "dscr", "debt service", "leverage", "ebitda", "interest coverage", "ebit",
    "interest expense", "current ratio", "current assets", "current liabilities",
    "net profit", "net income", "profit margin", "revenue", "covenant", "total debt",
)

API_BATCH_SIZE = 5
API_MAX_BATCHES = 12
API_EXCERPT_CHARS = 6000
API_PARALLEL_CALLS = 4


def _to_float(value: Any, key: str) -> Optional[float]:
    """Parse numbers like 1.34, "1.34x", "8%", "(0.5)" into floats."""
    if value is None or isinstance(value, bool):
        return None
    percent = False
    if isinstance(value, str):
        text = value.strip().lower().replace(",", "")
        if text in ("", "null", "none", "n/a", "na", "not found"):
            return None
        percent = text.endswith("%")
        negative = text.startswith("(") and text.endswith(")")
        text = text.strip("()%x ")
        try:
            number = float(text)
        except ValueError:
            return None
        if negative:
            number = -number
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
    if key == "net_profit_margin" and (percent or abs(number) > 1.5):
        number = number / 100.0
    return number


def _select_chunks_for_extraction(chunks: list[str]) -> list[str]:
    """Keep the chunks most likely to contain ratios, in document order."""
    limit = API_BATCH_SIZE * API_MAX_BATCHES
    if len(chunks) <= limit:
        return chunks
    scored = []
    for idx, text in enumerate(chunks):
        lower = text.lower()
        score = sum(lower.count(hint) for hint in _RATIO_HINTS)
        scored.append((score, idx))
    keep = sorted(idx for _, idx in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit])
    return [chunks[i] for i in keep]


def _parse_json_object(text: str) -> Optional[dict]:
    start = text.find("{")
    end = text.rfind("}") + 1
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end])
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        return None


def _api_extract_batch(batch_index: int, combined_text: str) -> tuple[int, Optional[dict], int, Optional[str]]:
    from backend.app.services import llm_client

    try:
        text, tokens = llm_client.chat(
            "llama",
            [
                {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": EXTRACTION_USER_TEMPLATE.format(
                    excerpt=combined_text[:API_EXCERPT_CHARS])},
            ],
            temperature=0.0,
            max_tokens=256,
            json_mode=True,
        )
        partial = _parse_json_object(text)
        if partial is None:
            logger.warning(f"Could not parse JSON from batch {batch_index}: {text[:200]!r}")
        return batch_index, partial, tokens, None
    except Exception as e:
        logger.warning(f"Extraction call failed for batch {batch_index}: {e}")
        return batch_index, None, 0, str(e)


def _api_extract_ratios(chunks: list[str]) -> dict[str, Any]:
    """
    Map-reduce ratio extraction with hosted Llama 3.1 8B Instruct
    (meta-llama/llama-3.1-8b-instruct on OpenRouter by default).

    MAP: batches of 5 chunks, a few calls in parallel.
    REDUCE: first non-null value per ratio, in document order.
    """
    from concurrent.futures import ThreadPoolExecutor

    from backend.app.services import llm_client

    selected = _select_chunks_for_extraction(chunks)
    batches = [
        "\n\n".join(selected[i:i + API_BATCH_SIZE])
        for i in range(0, len(selected), API_BATCH_SIZE)
    ]
    if not batches:
        return {**{k: None for k in RATIO_KEYS}, "ratios_found_count": 0,
                "raw_extraction": {"mock": False, "model": llm_client.model_for("llama"),
                                   "batches_processed": 0}}

    logger.info(
        f"Extracting ratios with {llm_client.model_for('llama')} over "
        f"{len(batches)} batches ({len(selected)}/{len(chunks)} chunks)"
    )
    with ThreadPoolExecutor(max_workers=API_PARALLEL_CALLS) as pool:
        results = list(pool.map(lambda args: _api_extract_batch(*args), enumerate(batches)))
    results.sort(key=lambda r: r[0])

    errors = [r[3] for r in results if r[3]]
    if len(errors) == len(results):
        raise RuntimeError(f"All extraction calls failed: {errors[0]}")

    partials = [r[1] for r in results if r[1] is not None]
    tokens_used = sum(r[2] for r in results)

    merged: dict[str, Optional[float]] = {k: None for k in RATIO_KEYS}
    for partial in partials:
        for key in RATIO_KEYS:
            if merged[key] is None:
                merged[key] = _to_float(partial.get(key), key)

    return {
        **merged,
        "ratios_found_count": sum(1 for v in merged.values() if v is not None),
        "raw_extraction": {
            "mock": False,
            "backend": "api",
            "model": llm_client.model_for("llama"),
            "partial_results": partials,
            "batches_processed": len(results),
            "batches_failed": len(errors),
            "tokens_used": tokens_used,
        },
    }


# ---------------------------------------------------------------------------
# Main agent function
# ---------------------------------------------------------------------------
def agent_2_extractor(state: dict[str, Any]) -> dict[str, Any]:
    """
    Agent 2 — Financial Ratio Extractor.

    Reads from state: chunks, document_id, tenant_id, job_id
    Writes to state: extracted_ratios, ratios_found_count, raw_extraction
    Side effects: extracted_ratios row created in PostgreSQL
    """
    document_id = state["document_id"]
    tenant_id = state["tenant_id"]
    job_id = state["job_id"]
    chunks = state.get("chunks", [])

    start_time = time.time()

    db = SyncSessionLocal()
    try:
        # --- Update job status ---
        job = db.query(ProcessingJob).filter(ProcessingJob.id == job_id).first()
        if job:
            job.current_agent = "Financial Ratio Extractor"
            db.commit()

        logger.info(f"[Job {job_id}] Agent 2: Starting financial ratio extraction...")
        logger.info(f"[Job {job_id}] Processing {len(chunks)} chunks")

        # --- Choose hosted API, local LLaMA, or mock extraction ---
        from backend.app.services import llm_client
        backend = llm_client.llama_backend()
        if backend == "api":
            try:
                result = _api_extract_ratios(chunks)
            except Exception as e:
                logger.error(f"[Job {job_id}] Hosted extraction failed: {e}. Falling back to mock.")
                result = _mock_extract_ratios(chunks)
                result["raw_extraction"] = {**result["raw_extraction"], "fallback_reason": str(e)[:300]}
        elif backend == "local":
            result = _real_extract_ratios(chunks)
        else:
            result = _mock_extract_ratios(chunks)

        # --- Save to PostgreSQL ---
        extracted_ratio = ExtractedRatio(
            document_id=document_id,
            job_id=job_id,
            dscr=result.get("dscr"),
            leverage_ratio=result.get("leverage_ratio"),
            interest_coverage=result.get("interest_coverage"),
            current_ratio=result.get("current_ratio"),
            net_profit_margin=result.get("net_profit_margin"),
            ratios_found_count=result.get("ratios_found_count", 0),
            raw_extraction=result.get("raw_extraction", {}),
        )
        db.add(extracted_ratio)
        db.commit()

        logger.info(
            f"[Job {job_id}] Agent 2 complete: "
            f"{result.get('ratios_found_count', 0)}/5 ratios found"
        )

        return {
            **state,
            "extracted_ratios": {
                "dscr": result.get("dscr"),
                "leverage_ratio": result.get("leverage_ratio"),
                "interest_coverage": result.get("interest_coverage"),
                "current_ratio": result.get("current_ratio"),
                "net_profit_margin": result.get("net_profit_margin"),
            },
            "ratios_found_count": result.get("ratios_found_count", 0),
            "raw_extraction": result.get("raw_extraction", {}),
        }

    except Exception as e:
        db.rollback()
        error_msg = f"Agent 2 failed: {e}"
        logger.error(f"[Job {job_id}] {error_msg}")
        return {**state, "errors": state.get("errors", []) + [error_msg]}

    finally:
        db.close()
        duration = time.time() - start_time
        from backend.app.core.metrics import agent_duration
        agent_duration.labels(agent="extractor").observe(duration)