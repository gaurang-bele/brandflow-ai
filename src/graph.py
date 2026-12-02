"""LangGraph StateGraph assembly and conditional routing for BrandFlow AI."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from src.models import PipelineState
from src.nodes import (
    enrich_node,
    finalize_stage_node,
    generate_node,
    guardrail_critic_node,
    ingest_node,
    revise_node,
)


def _route_after_enrich(state: PipelineState) -> str:
    if state.get("final_stage_status") == "ERROR" or not state.get("enriched_brief"):
        return "finalize"
    return "generate"


def _route_after_generate(state: PipelineState) -> str:
    if state.get("final_stage_status") == "ERROR" or not state.get("content"):
        return "finalize"
    return "guardrail_critic"


def _route_after_critic(state: PipelineState) -> str:
    if state.get("final_stage_status") == "ERROR":
        return "finalize"
    guardrail = state.get("guardrail")
    if guardrail and guardrail.passed:
        return "finalize"
    if state.get("revision_count", 0) < state.get("max_revisions", 2):
        return "revise"
    return "finalize"


def _route_after_revise(state: PipelineState) -> str:
    if state.get("final_stage_status") == "ERROR":
        return "finalize"
    return "guardrail_critic"


def build_pipeline_graph():
    """Compile and return the LangGraph content pipeline."""
    builder = StateGraph(PipelineState)

    builder.add_node("ingest", ingest_node)
    builder.add_node("enrich", enrich_node)
    builder.add_node("generate", generate_node)
    builder.add_node("guardrail_critic", guardrail_critic_node)
    builder.add_node("revise", revise_node)
    builder.add_node("finalize", finalize_stage_node)

    builder.add_edge(START, "ingest")
    builder.add_edge("ingest", "enrich")
    builder.add_conditional_edges(
        "enrich", _route_after_enrich, {"generate": "generate", "finalize": "finalize"}
    )
    builder.add_conditional_edges(
        "generate",
        _route_after_generate,
        {"guardrail_critic": "guardrail_critic", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "guardrail_critic",
        _route_after_critic,
        {"revise": "revise", "finalize": "finalize"},
    )
    builder.add_conditional_edges(
        "revise",
        _route_after_revise,
        {"guardrail_critic": "guardrail_critic", "finalize": "finalize"},
    )
    builder.add_edge("finalize", END)

    return builder.compile()
