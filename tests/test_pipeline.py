"""Unit tests for BrandFlow AI deterministic guardrails, graph routing, and exports."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from src.brand import run_deterministic_guardrails
from src.config import Settings
from src.graph import build_pipeline_graph
from src.models import (
    AdHook,
    ChannelContent,
    EmailAsset,
    EnrichedProductBrief,
    GuardrailEvaluation,
    InstagramAsset,
    ProductInput,
)
from src.sheets_client import (
    build_staging_record,
    compute_idempotency_key,
    export_local_artifacts,
    load_seed_products,
)


def _sample_product() -> ProductInput:
    return ProductInput(
        sku="BOAT-AD141",
        product_name="boAt Airdopes 141",
        category="TWS Earbuds",
        selling_price_inr=1299,
        mrp_inr=4490,
        key_specs=(
            "8mm dynamic drivers | Up to 42 hours total playback | "
            "ASAP Charge: 5 min = 75 min playback | BEAST Mode 80ms low latency | "
            "ENx Technology | IPX4 water resistance | Bluetooth v5.1"
        ),
        target_audience="College students and daily commuters",
        product_url="https://www.boat-lifestyle.com/products/airdopes-141",
    )


def _sample_brief() -> EnrichedProductBrief:
    return EnrichedProductBrief(
        verified_facts=[
            "8mm dynamic drivers",
            "Up to 42 hours total playback",
            "ASAP Charge: 5 min = 75 min playback",
            "BEAST Mode 80ms low latency",
            "ENx Technology",
            "IPX4 water resistance",
            "Bluetooth v5.1",
        ],
        primary_usp="42 hours of non-stop playback with 5-minute ASAP Charge",
        secondary_usps=[
            "BEAST Mode 80ms low latency for gaming",
            "ENx clear calling in noisy commutes",
        ],
        boathead_persona="Hostel hustler & metro commuter",
        lifestyle_scenarios=["Late-night BGMI squad runs", "Rainy metro commutes"],
        competitor_differentiation="Full-week battery and fast charge under ₹1,299",
    )


def _valid_content() -> ChannelContent:
    return ChannelContent(
        instagram=InstagramAsset(
            caption=(
                "Battery anxiety? Left it on read. With up to 42 hours of total playback "
                "and ASAP Charge giving 75 mins in just 5 mins, the boAt Airdopes 141 keeps "
                "your playlist locked from Monday metro rides to Friday night BGMI lobbies at "
                "80ms BEAST Mode latency. Grab yours at ₹1299 and plug into Nirvana today!"
            ),
            hashtags=["#boAt", "#boAtheads", "#Airdopes141", "#PlugIntoNirvana", "#TWS"],
            visual_concept="Matte-black Airdopes 141 case on crimson neon acrylic plinth.",
            image_generation_prompt="Studio product shot of matte black TWS earbuds, crimson rim lighting.",
        ),
        email=EmailAsset(
            subject_line="42 hrs non-stop bass for ₹1299. No cap.",
            preview_text="ASAP Charge + 80ms BEAST Mode inside. Meet Airdopes 141.",
            body_markdown=(
                "Hey boAthead,\n\nStill hunting for a charger mid-commute? "
                "Meet Airdopes 141:\n- 42 hours total playback\n- 8mm drivers\n"
                "- 80ms BEAST Mode\n\nAll yours at ₹1299."
            ),
            cta_text="Plug Into Nirvana",
        ),
        ad_hooks=[
            AdHook(
                angle="pain_point",
                headline="Dead buds mid-commute?",
                primary_text="5 mins of ASAP Charge gives 75 mins playback. Switch to Airdopes 141.",
            ),
            AdHook(
                angle="spec_value_flex",
                headline="42 hrs playback at ₹1299",
                primary_text="8mm drivers, ENx calling, and 80ms BEAST Mode without breaking the bank.",
            ),
            AdHook(
                angle="lifestyle_vibe",
                headline="Built for boAtheads",
                primary_text="Gym sweat? IPX4 handles it. Late-night gaming? 80ms keeps up.",
            ),
        ],
    )


def test_seed_products_csv_columns_aligned() -> None:
    rows = load_seed_products()
    assert len(rows) == 3
    for row in rows:
        assert row["status"] in {"READY", "DRAFT"}
        assert row["product_url"].startswith("https://")
        assert int(row["selling_price_inr"]) > 0
        assert None not in row


def test_settings_extracts_sheet_id_from_full_url() -> None:
    cfg = Settings(
        google_sheet_id="https://docs.google.com/spreadsheets/d/1sFy3fpjTJ7Tlt_FZLdGjgd_HTp73ZWocX73zxrShz34/edit?gid=0#gid=0"
    )
    assert cfg.google_sheet_id == "1sFy3fpjTJ7Tlt_FZLdGjgd_HTp73ZWocX73zxrShz34"


def test_idempotency_key_changes_with_specs() -> None:
    p1 = _sample_product()
    p2 = _sample_product()
    assert compute_idempotency_key(p1) == compute_idempotency_key(p2)

    p2.selling_price_inr = 1199
    assert compute_idempotency_key(p1) != compute_idempotency_key(p2)


def test_deterministic_guardrails_pass_on_valid_copy() -> None:
    violations = run_deterministic_guardrails(
        _valid_content(), _sample_product(), _sample_brief()
    )
    assert violations == []


def test_deterministic_guardrails_catch_cliches_and_hallucinated_specs() -> None:
    bad = _valid_content()
    bad.instagram.caption = (
        "Elevate your audio journey with 99 hours of playback and IPX8 protection! "
        "Unleash a symphony of sound across every commute, gym rep, and late-night session. "
        "Grab this game-changer right now for ₹999 before stocks vanish from the store."
    )
    violations = run_deterministic_guardrails(bad, _sample_product(), _sample_brief())
    joined = " | ".join(violations)
    assert "elevate" in joined.lower()
    assert "unleash" in joined.lower()
    assert "99 hours" in joined.lower()
    assert "ipx8" in joined.lower()
    assert "999" in joined.lower()


def test_graph_revision_loop_executes_and_recovers(tmp_path: Path) -> None:
    product = _sample_product()
    brief = _sample_brief()

    bad_draft = _valid_content()
    bad_draft.instagram.caption = (
        "Elevate your playlist with 99 hours of battery life and 8mm drivers for ₹1299! "
        "Plug in for metro commutes, hostel jams, gym reps, and late-night gaming sessions "
        "without ever worrying about your charger dying mid-track."
    )
    fixed_draft = _valid_content()

    critic_calls = {"count": 0}

    def fake_invoke(schema, system_prompt, user_prompt, temperature=0.7, settings=None):
        if schema is EnrichedProductBrief:
            return brief, "mock/model"
        if schema is ChannelContent:
            # First call is initial generation; second call is revision
            if "Previous Draft:" in user_prompt:
                return fixed_draft, "mock/model"
            return bad_draft, "mock/model"
        if schema is GuardrailEvaluation:
            critic_calls["count"] += 1
            if critic_calls["count"] == 1:
                return (
                    GuardrailEvaluation(
                        brand_voice_score=6,
                        hallucinated_claims=["99 hours"],
                        tone_issues=["Used cliché 'Elevate'"],
                        passed_llm_check=False,
                        revision_instructions="Use 42 hours and remove Elevate.",
                    ),
                    "mock/model",
                )
            return (
                GuardrailEvaluation(
                    brand_voice_score=9,
                    hallucinated_claims=[],
                    tone_issues=[],
                    passed_llm_check=True,
                    revision_instructions="",
                ),
                "mock/model",
            )
        raise AssertionError(f"Unexpected schema: {schema}")

    graph = build_pipeline_graph()
    with (
        patch("src.nodes.invoke_with_fallback", side_effect=fake_invoke),
        patch("src.nodes._fetch_url_metadata", return_value=""),
    ):
        final_state = graph.invoke(
            {
                "run_id": "test-run-1",
                "product": product,
                "revision_count": 0,
                "max_revisions": 2,
                "min_brand_score": 7,
                "errors": [],
            }
        )

    assert final_state["final_stage_status"] == "STAGED"
    assert final_state["revision_count"] == 1
    assert final_state["guardrail"].passed is True
    assert final_state["guardrail"].brand_voice_score == 9

    record = build_staging_record(
        run_id="test-run-1",
        product=product,
        content=final_state["content"],
        guardrail=final_state["guardrail"],
        revision_count=final_state["revision_count"],
        model_used=final_state["model_used"],
    )
    json_p, csv_p, md_p = export_local_artifacts([record], output_dir=tmp_path)
    assert json_p.exists() and csv_p.exists() and md_p.exists()
    assert "boAt Airdopes 141" in md_p.read_text(encoding="utf-8")
