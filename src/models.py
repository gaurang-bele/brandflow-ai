"""Pydantic schemas and LangGraph state definition."""

from __future__ import annotations

from typing import Literal, TypedDict

from pydantic import BaseModel, Field


class ProductInput(BaseModel):
    """Raw product row ingested from Google Sheets or CSV."""

    sku: str = Field(..., min_length=1, description="Unique product SKU")
    product_name: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)
    selling_price_inr: int = Field(..., gt=0)
    mrp_inr: int = Field(..., gt=0)
    key_specs: str = Field(..., min_length=1, description="Pipe-separated verified specs")
    target_audience: str = Field(..., min_length=1)
    product_url: str = Field(default="")
    status: str = Field(default="READY")


class EnrichedProductBrief(BaseModel):
    """Structured enrichment output grounding all downstream generation."""

    verified_facts: list[str] = Field(
        ..., description="Atomic, verbatim technical facts extracted from input specs"
    )
    primary_usp: str = Field(..., description="Single strongest consumer hook")
    secondary_usps: list[str] = Field(..., min_length=2, max_length=4)
    boathead_persona: str = Field(
        ..., description="Specific Indian youth/consumer persona this SKU fits"
    )
    lifestyle_scenarios: list[str] = Field(
        ..., min_length=2, max_length=4, description="Relatable real-world moments"
    )
    competitor_differentiation: str = Field(
        ..., description="Why this beats generic alternatives at this price point"
    )
    scraped_page_summary: str = Field(
        default="", description="Optional metadata summary fetched from product_url"
    )


class InstagramAsset(BaseModel):
    """Instagram post copy plus art direction and image prompt."""

    caption: str = Field(..., description="40-90 word boAt-voiced Instagram caption")
    hashtags: list[str] = Field(..., min_length=4, max_length=10)
    visual_concept: str = Field(
        ..., description="Art direction, framing, mood, and boAt palette notes"
    )
    image_generation_prompt: str = Field(
        ..., description="Ready-to-run text-to-image prompt for Flux/DALL-E/Midjourney"
    )


class EmailAsset(BaseModel):
    """Promotional email asset."""

    subject_line: str = Field(..., description="Punchy subject line <= 55 characters")
    preview_text: str = Field(..., description="Preheader text <= 90 characters")
    body_markdown: str = Field(..., description="Scannable 100-160 word promotional email")
    cta_text: str = Field(..., description="Short action-oriented CTA button label")


class AdHook(BaseModel):
    """Single paid social ad hook variation."""

    angle: Literal["pain_point", "spec_value_flex", "lifestyle_vibe"]
    headline: str = Field(..., description="Punchy <= 10 word ad headline")
    primary_text: str = Field(..., description="Scroll-stopping <= 25 word opening hook")


class ChannelContent(BaseModel):
    """Complete multi-channel content bundle for one SKU."""

    instagram: InstagramAsset
    email: EmailAsset
    ad_hooks: list[AdHook] = Field(..., min_length=3, max_length=3)


class GuardrailEvaluation(BaseModel):
    """LLM critic evaluation of brand alignment and factual grounding."""

    brand_voice_score: int = Field(..., ge=1, le=10)
    hallucinated_claims: list[str] = Field(default_factory=list)
    tone_issues: list[str] = Field(default_factory=list)
    passed_llm_check: bool
    revision_instructions: str = Field(
        default="", description="Actionable edits required if check fails"
    )


class GuardrailResult(BaseModel):
    """Combined deterministic + LLM guardrail verdict."""

    passed: bool
    brand_voice_score: int = Field(..., ge=1, le=10)
    deterministic_violations: list[str] = Field(default_factory=list)
    hallucinated_claims: list[str] = Field(default_factory=list)
    tone_issues: list[str] = Field(default_factory=list)
    revision_instructions: str = Field(default="")


class PipelineError(BaseModel):
    """Structured error record for Dead Letter Queue logging."""

    stage: str
    error_type: str
    error_message: str
    retry_count: int = 0
    timestamp: str


class PipelineState(TypedDict, total=False):
    """LangGraph shared state across nodes for a single product SKU."""

    run_id: str
    product: ProductInput
    idempotency_key: str
    enriched_brief: EnrichedProductBrief | None
    content: ChannelContent | None
    guardrail: GuardrailResult | None
    revision_count: int
    max_revisions: int
    min_brand_score: int
    model_used: str
    errors: list[PipelineError]
    final_stage_status: str
