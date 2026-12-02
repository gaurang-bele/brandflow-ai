"""boAt brand voice loader and deterministic anti-hallucination guardrails."""

from __future__ import annotations

import re

from src.config import DATA_DIR
from src.models import ChannelContent, EnrichedProductBrief, ProductInput

BANNED_CLICHES: tuple[str, ...] = (
    "elevate",
    "unleash",
    "symphony",
    "delve",
    "testament",
    "game-changer",
    "game changer",
    "revolutionize",
    "cutting-edge",
    "seamless blend",
    "tapestry",
    "immerse yourself in a world of",
    "crafted to perfection",
    "redefine your audio journey",
)

# Regex matching numeric tokens tied to hardware/pricing units so we can verify
# every technical claim against the verified product brief.
SPEC_NUMBER_PATTERN = re.compile(
    r"(?:"
    r"(?:₹|\brs\.?\s*)\s*(\d[\d,]*(?:\.\d+)?)"
    r"|"
    r"\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h\b|mins?|minutes?|mm\b|db\b|ms\b|mah\b)"
    r"|"
    r"\b(?:ipx\s*\d+|v\s*5\.\d+)\b"
    r")",
    flags=re.IGNORECASE,
)


def load_brand_playbook() -> str:
    """Read the boAt brand voice playbook from disk."""
    path = DATA_DIR / "brand_voice_boat.md"
    return path.read_text(encoding="utf-8")


def _extract_allowed_spec_tokens(product: ProductInput, brief: EnrichedProductBrief) -> set[str]:
    """Collect normalized numeric & rating tokens present in ground-truth specs."""
    corpus = " | ".join(
        [
            product.product_name,
            product.key_specs,
            str(product.selling_price_inr),
            f"{product.selling_price_inr:,}",
            str(product.mrp_inr),
            f"{product.mrp_inr:,}",
            *brief.verified_facts,
        ]
    ).lower()

    tokens: set[str] = set()
    for num in re.findall(r"\d+(?:\.\d+)?", corpus.replace(",", "")):
        tokens.add(num)
    for tag in re.findall(r"\bipx\s*\d+\b|\bv\s*5\.\d+\b", corpus):
        tokens.add(re.sub(r"\s+", "", tag))
    # Also allow calculated discount percentage if close to (MRP - selling)/MRP
    if product.mrp_inr > product.selling_price_inr:
        pct = round(((product.mrp_inr - product.selling_price_inr) / product.mrp_inr) * 100)
        tokens.add(str(pct))
    return tokens


def _all_generated_text(content: ChannelContent) -> str:
    """Flatten all user-facing copy into a single string for auditing."""
    parts = [
        content.instagram.caption,
        " ".join(content.instagram.hashtags),
        content.email.subject_line,
        content.email.preview_text,
        content.email.body_markdown,
        content.email.cta_text,
    ]
    for hook in content.ad_hooks:
        parts.extend([hook.headline, hook.primary_text])
    return "\n".join(parts)


def run_deterministic_guardrails(
    content: ChannelContent,
    product: ProductInput,
    brief: EnrichedProductBrief,
) -> list[str]:
    """Run fast, deterministic checks for clichés, channel bounds, and spec grounding."""
    violations: list[str] = []
    full_text = _all_generated_text(content)
    lower_text = full_text.lower()

    # 1. Banned generic AI clichés
    for cliche in BANNED_CLICHES:
        if re.search(rf"\b{re.escape(cliche)}\b", lower_text):
            violations.append(f"Contains banned generic AI cliché: '{cliche}'")

    # 2. Channel formatting & length constraints
    ig_words = len(content.instagram.caption.split())
    if ig_words < 30 or ig_words > 110:
        violations.append(
            f"Instagram caption word count ({ig_words}) outside 30-110 word target range."
        )

    normalized_tags = {tag.lower().lstrip("#") for tag in content.instagram.hashtags}
    if "boat" not in normalized_tags:
        violations.append("Instagram hashtags must include #boAt.")

    if len(content.email.subject_line) > 60:
        violations.append(
            f"Email subject line too long ({len(content.email.subject_line)} chars > 60)."
        )

    if len(content.email.preview_text) > 100:
        violations.append(
            f"Email preview text too long ({len(content.email.preview_text)} chars > 100)."
        )

    for idx, hook in enumerate(content.ad_hooks, start=1):
        hook_words = len(hook.primary_text.split())
        if hook_words > 28:
            violations.append(
                f"Ad hook #{idx} ({hook.angle}) primary text too long ({hook_words} words > 28)."
            )

    # 3. Grounded numeric spec check against verified facts
    allowed_tokens = _extract_allowed_spec_tokens(product, brief)
    for match in SPEC_NUMBER_PATTERN.finditer(full_text):
        raw_match = match.group(0).strip()
        price_val = match.group(1)
        unit_val = match.group(2)

        if price_val:
            normalized = price_val.replace(",", "")
            if normalized not in allowed_tokens:
                violations.append(
                    f"Ungrounded price claim '{raw_match}' not found in verified product data."
                )
        elif unit_val:
            if unit_val not in allowed_tokens:
                violations.append(
                    f"Ungrounded numeric spec '{raw_match}' not found in verified specs."
                )
        else:
            tag = re.sub(r"\s+", "", raw_match.lower())
            if tag not in allowed_tokens:
                violations.append(
                    f"Ungrounded spec rating '{raw_match}' not found in verified specs."
                )

    return violations
