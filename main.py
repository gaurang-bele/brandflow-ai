"""CLI runner for BrandFlow AI — boAt Automated E-Commerce Content Pipeline."""

from __future__ import annotations

import argparse
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from rich.console import Console
from rich.table import Table

from src.config import get_settings
from src.graph import build_pipeline_graph
from src.models import PipelineError, PipelineState, ProductInput
from src.sheets_client import (
    GoogleSheetsStore,
    build_staging_record,
    export_local_artifacts,
    load_seed_products,
)

console = Console()


def _load_csv_ready_products() -> list[tuple[int, ProductInput]]:
    """Load READY products from `data/sample_products.csv` for local runs."""
    rows = load_seed_products()
    ready: list[tuple[int, ProductInput]] = []
    for idx, rec in enumerate(rows, start=2):
        if str(rec.get("status", "")).strip().upper() != "READY":
            continue
        ready.append(
            (
                idx,
                ProductInput(
                    sku=rec["sku"].strip(),
                    product_name=rec["product_name"].strip(),
                    category=rec["category"].strip(),
                    selling_price_inr=int(rec["selling_price_inr"]),
                    mrp_inr=int(rec["mrp_inr"]),
                    key_specs=rec["key_specs"].strip(),
                    target_audience=rec["target_audience"].strip(),
                    product_url=rec.get("product_url", "").strip(),
                    status="READY",
                ),
            )
        )
    return ready


def _run_single_sku(
    graph: Any,
    run_id: str,
    row_idx: int,
    product: ProductInput,
) -> tuple[int, ProductInput, PipelineState]:
    """Execute the LangGraph pipeline for one SKU."""
    initial_state: PipelineState = {
        "run_id": run_id,
        "product": product,
        "revision_count": 0,
        "errors": [],
    }
    final_state: PipelineState = graph.invoke(initial_state)
    return row_idx, product, final_state


def cmd_seed_sheet(force: bool) -> None:
    """Create tabs and seed boAt products in Google Sheets."""
    store = GoogleSheetsStore()
    stats = store.seed_workbook(force=force)
    console.print(
        f"[bold green]Google Sheet ready![/] Seeded: {stats['seeded_products']} | "
        f"Existing: {stats['existing_products']}"
    )


def cmd_print_graph() -> None:
    """Print the LangGraph compiled Mermaid diagram."""
    graph = build_pipeline_graph()
    console.print(graph.get_graph().draw_mermaid())


def cmd_run(source: str, max_workers: int, force_rerun: bool) -> None:
    """Run the end-to-end content pipeline."""
    cfg = get_settings()
    chosen_source = source
    if chosen_source == "auto":
        chosen_source = "sheets" if cfg.google_sheet_id else "csv"

    store: GoogleSheetsStore | None = None
    if chosen_source == "sheets":
        store = GoogleSheetsStore(cfg)
        items = store.fetch_ready_products(include_already_staged=force_rerun)
    else:
        items = _load_csv_ready_products()

    if not items:
        console.print(
            "[yellow]No new READY products found to process.[/] "
            "Set a row's status to READY (or pass --force-rerun)."
        )
        return

    run_id = f"run-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    console.print(
        f"[bold cyan]Starting BrandFlow AI[/] | run_id=[bold]{run_id}[/] | "
        f"source=[bold]{chosen_source}[/] | SKUs={len(items)} | model=[bold]{cfg.openrouter_model}[/]"
    )

    graph = build_pipeline_graph()
    staged_records: list[dict[str, Any]] = []

    table = Table(title="Pipeline Execution Summary")
    table.add_column("SKU", style="cyan")
    table.add_column("Product")
    table.add_column("Status", style="bold")
    table.add_column("Brand Score")
    table.add_column("Revisions")
    table.add_column("Model Used")

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(items)))) as pool:
        futures = [
            pool.submit(_run_single_sku, graph, run_id, row_idx, product)
            for row_idx, product in items
        ]

        for fut in as_completed(futures):
            row_idx, product, state = fut.result()
            final_status = state.get("final_stage_status", "ERROR")
            errors: list[PipelineError] = state.get("errors", [])

            if final_status == "STAGED" and state.get("content") and state.get("guardrail"):
                guardrail = state["guardrail"]
                content = state["content"]
                revisions = state.get("revision_count", 0)
                model_used = state.get("model_used", cfg.openrouter_model)

                record = build_staging_record(
                    run_id=run_id,
                    product=product,
                    content=content,
                    guardrail=guardrail,
                    revision_count=revisions,
                    model_used=model_used,
                )
                staged_records.append(record)

                if store is not None:
                    store.append_staging_row(record)
                    store.update_product_status(
                        row_idx, "STAGED", state.get("idempotency_key", "")
                    )

                table.add_row(
                    product.sku,
                    product.product_name,
                    "[green]STAGED[/]" if guardrail.passed else "[yellow]STAGED (FLAGGED)[/]",
                    f"{guardrail.brand_voice_score}/10",
                    str(revisions),
                    model_used,
                )
            else:
                if store is not None:
                    store.update_product_status(
                        row_idx, "ERROR", state.get("idempotency_key", "")
                    )
                    for err in errors:
                        store.append_error_log(run_id, product.sku, err)
                err_summary = errors[-1].error_message if errors else "Unknown pipeline error"
                table.add_row(
                    product.sku,
                    product.product_name,
                    "[red]ERROR[/]",
                    "-",
                    str(state.get("revision_count", 0)),
                    err_summary[:40],
                )

    console.print(table)

    if staged_records:
        json_path, csv_path, md_path = export_local_artifacts(staged_records)
        console.print(
            f"[green]Exported local artifacts:[/]\n"
            f"  - {md_path}\n"
            f"  - {json_path}\n"
            f"  - {csv_path}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="BrandFlow AI — Automated boAt E-Commerce Content Pipeline"
    )
    parser.add_argument(
        "--seed-sheet",
        action="store_true",
        help="Initialize Google Sheet tabs (Products, Content_Staging, Error_Log) and seed boAt SKUs.",
    )
    parser.add_argument(
        "--force-seed",
        action="store_true",
        help="Overwrite existing Products rows when running --seed-sheet.",
    )
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run the LangGraph content pipeline for READY products.",
    )
    parser.add_argument(
        "--source",
        choices=["auto", "sheets", "csv"],
        default="auto",
        help="Input/output mode: Google Sheets ('sheets'), local CSV ('csv'), or 'auto'.",
    )
    parser.add_argument(
        "--max-workers",
        type=int,
        default=3,
        help="Max concurrent SKUs to process in a batch.",
    )
    parser.add_argument(
        "--force-rerun",
        action="store_true",
        help="Re-process READY rows in Google Sheets even if idempotency_key matches.",
    )
    parser.add_argument(
        "--print-graph",
        action="store_true",
        help="Print the compiled LangGraph Mermaid diagram.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.seed_sheet:
        cmd_seed_sheet(force=args.force_seed)
    elif args.print_graph:
        cmd_print_graph()
    elif args.run:
        cmd_run(
            source=args.source,
            max_workers=args.max_workers,
            force_rerun=args.force_rerun,
        )
    else:
        console.print(
            "Specify an action: [bold]--seed-sheet[/], [bold]--run[/], or [bold]--print-graph[/]. "
            "Use [bold]--help[/] for options."
        )


if __name__ == "__main__":
    main()
