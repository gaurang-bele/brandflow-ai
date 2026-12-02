"""LangGraph node implementations with retry, model fallback, and hybrid guardrails."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TypeVar

import httpx
from bs4 import BeautifulSoup
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.brand import load_brand_playbook, run_deterministic_guardrails
from src.config import Settings, build_openrouter_llm, get_settings
from src.models import (
    ChannelContent,
    EnrichedProductBrief,
    GuardrailEvaluation,
    GuardrailResult,
    PipelineError,
    PipelineState,
)
from src.prompts import (
    CRITIC_SYSTEM_PROMPT,
    ENRICHMENT_SYSTEM_PROMPT,
    GENERATION_SYSTEM_PROMPT,
    REVISION_SYSTEM_PROMPT,
)
from src.sheets_client import compute_idempotency_key

T = TypeVar("T", bound=BaseModel)


def _fetch_url_metadata(url: str, timeout: float = 6.0) -> str:
    """Best-effort lightweight metadata scrape from a product URL."""
    if not url:
        return ""
    try:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; BrandFlowAI/1.0)"}
        resp = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        title = soup.title.string.strip() if soup.title and soup.title.string else ""
        desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find(
            "meta", attrs={"property": "og:description"}
        )
        desc = desc_tag.get("content", "").strip() if desc_tag else ""
        parts = [p for p in [title, desc] if p]
        return " | ".join(parts)[:400]
    except Exception:
        # Graceful degradation: URL scrape is supplemental; verified sheet specs remain source of truth.
        return ""


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type(Exception),
    reraise=True,
)
def _call_structured_model(
    model_name: str,
    schema: type[T],
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    settings: Settings,
) -> T:
    """Invoke an OpenRouter model with structured Pydantic output."""
    llm = build_openrouter_llm(
        model_name=model_name, temperature=temperature, settings=settings
    )
    structured_llm = llm.with_structured_output(schema)
    result = structured_llm.invoke(
        [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
    )
    if isinstance(result, schema):
        return result
    return schema.model_validate(result)


def invoke_with_fallback(
    schema: type[T],
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.7,
    settings: Settings | None = None,
) -> tuple[T, str]:
    """Call primary OpenRouter model with retries, falling back to secondary model on error."""
    cfg = settings or get_settings()
    try:
        res = _call_structured_model(
            cfg.openrouter_model, schema, system_prompt, user_prompt, temperature, cfg
        )
        return res, cfg.openrouter_model
    except Exception as primary_exc:
        if not cfg.openrouter_fallback_model or cfg.openrouter_fallback_model == cfg.openrouter_model:
            raise primary_exc
        res = _call_structured_model(
            cfg.openrouter_fallback_model,
            schema,
            system_prompt,
            user_prompt,
            temperature,
            cfg,
        )
        return res, f"{cfg.openrouter_fallback_model} (fallback)"


def ingest_node(state: PipelineState) -> PipelineState:
    """Compute idempotency key and initialize per-SKU pipeline tracking fields."""
    product = state["product"]
    cfg = get_settings()
    return {
        "idempotency_key": compute_idempotency_key(product),
        "revision_count": state.get("revision_count", 0),
        "max_revisions": state.get("max_revisions", cfg.max_revisions),
        "min_brand_score": state.get("min_brand_score", cfg.min_brand_score),
        "errors": state.get("errors", []),
        "final_stage_status": "IN_PROGRESS",
    }


def enrich_node(state: PipelineState) -> PipelineState:
    """Enrich raw SKU row with live metadata (best-effort) and structured USP brief."""
    product = state["product"]
    cfg = get_settings()
    scraped = _fetch_url_metadata(product.product_url) if cfg.enable_live_url_scrape else ""

    discount_pct = 0
    if product.mrp_inr > product.selling_price_inr:
        discount_pct = round(
            ((product.mrp_inr - product.selling_price_inr) / product.mrp_inr) * 100
        )

    user_prompt = f"""Product Name: {product.product_name}
SKU: {product.sku}
Category: {product.category}
Selling Price: ₹{product.selling_price_inr} (MRP: ₹{product.mrp_inr}, ~{discount_pct}% off)
Target Audience: {product.target_audience}
Verified Technical Specs:
{product.key_specs}

Supplemental Live Page Metadata (use only if consistent with verified specs above):
{scraped or "N/A"}"""

    try:
        brief, model_used = invoke_with_fallback(
            EnrichedProductBrief,
            ENRICHMENT_SYSTEM_PROMPT,
            user_prompt,
            temperature=0.2,
            settings=cfg,
        )
        if scraped and not brief.scraped_page_summary:
            brief.scraped_page_summary = scraped
        return {"enriched_brief": brief, "model_used": model_used}
    except Exception as exc:
        err = PipelineError(
            stage="enrich",
            error_type=type(exc).__name__,
            error_message=str(exc),
            retry_count=3,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        return {
            "errors": [*state.get("errors", []), err],
            "final_stage_status": "ERROR",
        }


def generate_node(state: PipelineState) -> PipelineState:
    """Generate multi-channel boAt content grounded in the enriched brief."""
    if state.get("final_stage_status") == "ERROR" or not state.get("enriched_brief"):
        return {}

    product = state["product"]
    brief = state["enriched_brief"]
    playbook = load_brand_playbook()
    system_prompt = GENERATION_SYSTEM_PROMPT.format(brand_playbook=playbook)

    user_prompt = f"""Create the multi-channel campaign bundle for:
Product: {product.product_name} ({product.category})
Selling Price: ₹{product.selling_price_inr} | MRP: ₹{product.mrp_inr}

Enriched Brief:
{brief.model_dump_json(indent=2)}"""

    try:
        content, model_used = invoke_with_fallback(
            ChannelContent,
            system_prompt,
            user_prompt,
            temperature=0.75,
            settings=get_settings(),
        )
        return {"content": content, "model_used": model_used}
    except Exception as exc:
        err = PipelineError(
            stage="generate",
            error_type=type(exc).__name__,
            error_message=str(exc),
            retry_count=3,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        return {
            "errors": [*state.get("errors", []), err],
            "final_stage_status": "ERROR",
        }


def guardrail_critic_node(state: PipelineState) -> PipelineState:
    """Run deterministic spec/cliché checks followed by LLM brand-alignment audit."""
    if (
        state.get("final_stage_status") == "ERROR"
        or not state.get("content")
        or not state.get("enriched_brief")
    ):
        return {}

    product = state["product"]
    brief = state["enriched_brief"]
    content = state["content"]
    min_score = state.get("min_brand_score", 7)

    det_violations = run_deterministic_guardrails(content, product, brief)

    system_prompt = CRITIC_SYSTEM_PROMPT.format(min_brand_score=min_score)
    user_prompt = f"""Product: {product.product_name}
Selling Price: ₹{product.selling_price_inr} | MRP: ₹{product.mrp_inr}
Verified Facts:
{chr(10).join(f"- {fact}" for fact in brief.verified_facts)}

Deterministic Pre-Check Violations Found:
{det_violations if det_violations else "None"}

Generated Multi-Channel Content:
{content.model_dump_json(indent=2)}"""

    try:
        llm_eval, _ = invoke_with_fallback(
            GuardrailEvaluation,
            system_prompt,
            user_prompt,
            temperature=0.1,
            settings=get_settings(),
        )
        overall_passed = (
            len(det_violations) == 0
            and llm_eval.passed_llm_check
            and len(llm_eval.hallucinated_claims) == 0
            and llm_eval.brand_voice_score >= min_score
        )
        instructions = llm_eval.revision_instructions
        if det_violations:
            det_text = "Fix deterministic violations: " + "; ".join(det_violations)
            instructions = f"{det_text}\n{instructions}".strip()

        verdict = GuardrailResult(
            passed=overall_passed,
            brand_voice_score=llm_eval.brand_voice_score,
            deterministic_violations=det_violations,
            hallucinated_claims=llm_eval.hallucinated_claims,
            tone_issues=llm_eval.tone_issues,
            revision_instructions=instructions,
        )
        return {"guardrail": verdict}
    except Exception as exc:
        err = PipelineError(
            stage="guardrail_critic",
            error_type=type(exc).__name__,
            error_message=str(exc),
            retry_count=3,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        return {
            "errors": [*state.get("errors", []), err],
            "final_stage_status": "ERROR",
        }


def revise_node(state: PipelineState) -> PipelineState:
    """Revise generated copy based on guardrail critic feedback."""
    product = state["product"]
    brief = state["enriched_brief"]
    content = state["content"]
    guardrail = state["guardrail"]
    assert brief is not None and content is not None and guardrail is not None

    playbook = load_brand_playbook()
    system_prompt = REVISION_SYSTEM_PROMPT.format(brand_playbook=playbook)

    user_prompt = f"""Product: {product.product_name}
Selling Price: ₹{product.selling_price_inr} | MRP: ₹{product.mrp_inr}

Verified Facts (ONLY source of technical truth):
{chr(10).join(f"- {fact}" for fact in brief.verified_facts)}

QA Feedback to Fix:
- Deterministic Violations: {guardrail.deterministic_violations}
- Hallucinated Claims: {guardrail.hallucinated_claims}
- Tone Issues: {guardrail.tone_issues}
- Revision Instructions: {guardrail.revision_instructions}

Previous Draft:
{content.model_dump_json(indent=2)}"""

    try:
        revised, model_used = invoke_with_fallback(
            ChannelContent,
            system_prompt,
            user_prompt,
            temperature=0.6,
            settings=get_settings(),
        )
        return {
            "content": revised,
            "model_used": model_used,
            "revision_count": state.get("revision_count", 0) + 1,
        }
    except Exception as exc:
        err = PipelineError(
            stage="revise",
            error_type=type(exc).__name__,
            error_message=str(exc),
            retry_count=3,
            timestamp=datetime.now(timezone.utc).isoformat(),
        )
        return {
            "errors": [*state.get("errors", []), err],
            "final_stage_status": "ERROR",
        }


def finalize_stage_node(state: PipelineState) -> PipelineState:
    """Mark SKU as STAGED (or ERROR if upstream failed)."""
    if state.get("final_stage_status") == "ERROR" or not state.get("content"):
        return {"final_stage_status": "ERROR"}
    return {"final_stage_status": "STAGED"}
