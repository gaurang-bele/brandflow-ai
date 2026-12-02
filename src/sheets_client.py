"""Google Sheets & local CSV/JSON storage adapter for Input, HITL Staging, and Error DLQ."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

from src.config import DATA_DIR, OUTPUTS_DIR, Settings, get_settings
from src.models import (
    ChannelContent,
    GuardrailResult,
    PipelineError,
    ProductInput,
)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

PRODUCTS_HEADERS = [
    "sku",
    "product_name",
    "category",
    "selling_price_inr",
    "mrp_inr",
    "key_specs",
    "target_audience",
    "product_url",
    "status",
    "last_run_at",
    "idempotency_key",
]

STAGING_HEADERS = [
    "run_id",
    "sku",
    "product_name",
    "approval_status",
    "reviewer_notes",
    "guardrail_score",
    "guardrail_passed",
    "revision_count",
    "ig_caption",
    "ig_hashtags",
    "ig_visual_concept",
    "ig_image_prompt",
    "email_subject",
    "email_preview",
    "email_body",
    "email_cta",
    "ad_hook_1",
    "ad_hook_2",
    "ad_hook_3",
    "model_used",
    "generated_at",
]

ERROR_LOG_HEADERS = [
    "run_id",
    "sku",
    "stage",
    "error_type",
    "error_message",
    "retry_count",
    "timestamp",
]


def compute_idempotency_key(product: ProductInput) -> str:
    """Deterministic content hash so unchanged READY SKUs are not double-processed."""
    payload = "|".join(
        [
            product.sku.strip(),
            product.product_name.strip(),
            str(product.selling_price_inr),
            str(product.mrp_inr),
            product.key_specs.strip(),
            product.target_audience.strip(),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def load_seed_products(csv_path: Path | None = None) -> list[dict[str, str]]:
    """Read seed products from `data/sample_products.csv`."""
    path = csv_path or (DATA_DIR / "sample_products.csv")
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def build_staging_record(
    *,
    run_id: str,
    product: ProductInput,
    content: ChannelContent,
    guardrail: GuardrailResult,
    revision_count: int,
    model_used: str,
) -> dict[str, Any]:
    """Flatten pipeline output into a single staging table row."""
    hooks_formatted = [
        f"[{h.angle.upper()}] {h.headline} — {h.primary_text}" for h in content.ad_hooks
    ]
    while len(hooks_formatted) < 3:
        hooks_formatted.append("")

    return {
        "run_id": run_id,
        "sku": product.sku,
        "product_name": product.product_name,
        "approval_status": "PENDING_APPROVAL",
        "reviewer_notes": ""
        if guardrail.passed
        else f"Auto-flagged: {'; '.join(guardrail.deterministic_violations + guardrail.hallucinated_claims)}",
        "guardrail_score": guardrail.brand_voice_score,
        "guardrail_passed": str(guardrail.passed).upper(),
        "revision_count": revision_count,
        "ig_caption": content.instagram.caption,
        "ig_hashtags": " ".join(content.instagram.hashtags),
        "ig_visual_concept": content.instagram.visual_concept,
        "ig_image_prompt": content.instagram.image_generation_prompt,
        "email_subject": content.email.subject_line,
        "email_preview": content.email.preview_text,
        "email_body": content.email.body_markdown,
        "email_cta": content.email.cta_text,
        "ad_hook_1": hooks_formatted[0],
        "ad_hook_2": hooks_formatted[1],
        "ad_hook_3": hooks_formatted[2],
        "model_used": model_used,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


class GoogleSheetsStore:
    """Manages Products, Content_Staging, and Error_Log worksheets in Google Sheets."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        if not self.settings.google_sheet_id:
            raise ValueError("GOOGLE_SHEET_ID is not set in .env.")
        sa_path = self.settings.service_account_path
        if not sa_path.exists():
            raise FileNotFoundError(
                f"Google Service Account file not found at: {sa_path}. "
                "Download your service account JSON and set GOOGLE_SERVICE_ACCOUNT_FILE in .env."
            )
        creds = Credentials.from_service_account_file(str(sa_path), scopes=SCOPES)
        self.client = gspread.authorize(creds)
        self.spreadsheet = self.client.open_by_key(self.settings.google_sheet_id)

    def _ensure_worksheet(self, title: str, headers: list[str], rows: int = 200) -> gspread.Worksheet:
        try:
            ws = self.spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.spreadsheet.add_worksheet(title=title, rows=rows, cols=len(headers))
            ws.update(values=[headers], range_name="A1")
            ws.format("A1:Z1", {"textFormat": {"bold": True}})
            return ws

        existing_headers = ws.row_values(1)
        if existing_headers != headers:
            ws.update(values=[headers], range_name="A1")
            ws.format("A1:Z1", {"textFormat": {"bold": True}})
        return ws

    def seed_workbook(self, force: bool = False) -> dict[str, int]:
        """Initialize the 3 tabs and populate sample boAt products if empty (or force=True)."""
        products_ws = self._ensure_worksheet("Products", PRODUCTS_HEADERS)
        self._ensure_worksheet("Content_Staging", STAGING_HEADERS)
        self._ensure_worksheet("Error_Log", ERROR_LOG_HEADERS)

        existing_rows = products_ws.get_all_records()
        if existing_rows and not force:
            return {"seeded_products": 0, "existing_products": len(existing_rows)}

        seed_rows = load_seed_products()
        matrix = [PRODUCTS_HEADERS]
        for row in seed_rows:
            matrix.append([row.get(col, "") for col in PRODUCTS_HEADERS])

        products_ws.clear()
        products_ws.update(values=matrix, range_name="A1")
        products_ws.format("A1:K1", {"textFormat": {"bold": True}})
        return {"seeded_products": len(seed_rows), "existing_products": 0}

    def fetch_ready_products(self, include_already_staged: bool = False) -> list[tuple[int, ProductInput]]:
        """Return (row_index_1_based, ProductInput) for rows marked READY."""
        ws = self._ensure_worksheet("Products", PRODUCTS_HEADERS)
        records = ws.get_all_records()
        ready: list[tuple[int, ProductInput]] = []

        for idx, rec in enumerate(records, start=2):
            status = str(rec.get("status", "")).strip().upper()
            if status != "READY":
                continue

            product = ProductInput(
                sku=str(rec["sku"]).strip(),
                product_name=str(rec["product_name"]).strip(),
                category=str(rec["category"]).strip(),
                selling_price_inr=int(str(rec["selling_price_inr"]).replace(",", "").strip()),
                mrp_inr=int(str(rec["mrp_inr"]).replace(",", "").strip()),
                key_specs=str(rec["key_specs"]).strip(),
                target_audience=str(rec["target_audience"]).strip(),
                product_url=str(rec.get("product_url", "")).strip(),
                status=status,
            )
            current_key = compute_idempotency_key(product)
            previous_key = str(rec.get("idempotency_key", "")).strip()
            if not include_already_staged and previous_key == current_key:
                # Skip duplicate execution if specs haven't changed since last staged run
                continue
            ready.append((idx, product))

        return ready

    def append_staging_row(self, record: dict[str, Any]) -> None:
        """Append generated multi-channel content into Content_Staging for HITL review."""
        ws = self._ensure_worksheet("Content_Staging", STAGING_HEADERS)
        row_values = [record.get(col, "") for col in STAGING_HEADERS]
        ws.append_row(row_values, value_input_option="USER_ENTERED")

    def update_product_status(
        self, row_idx: int, status: str, idempotency_key: str
    ) -> None:
        """Update status, timestamp, and idempotency key on the Products tab."""
        ws = self._ensure_worksheet("Products", PRODUCTS_HEADERS)
        now_iso = datetime.now(timezone.utc).isoformat()
        status_col = PRODUCTS_HEADERS.index("status") + 1
        ws.update_cell(row_idx, status_col, status)
        ws.update_cell(row_idx, status_col + 1, now_iso)
        ws.update_cell(row_idx, status_col + 2, idempotency_key)

    def append_error_log(self, run_id: str, sku: str, error: PipelineError) -> None:
        """Write failed SKU details to the Error_Log (DLQ) tab."""
        ws = self._ensure_worksheet("Error_Log", ERROR_LOG_HEADERS)
        ws.append_row(
            [
                run_id,
                sku,
                error.stage,
                error.error_type,
                error.error_message[:500],
                error.retry_count,
                error.timestamp,
            ],
            value_input_option="USER_ENTERED",
        )


def export_local_artifacts(
    staged_records: list[dict[str, Any]],
    output_dir: Path | None = None,
) -> tuple[Path, Path, Path]:
    """Save staged outputs to JSON, CSV, and human-readable Markdown in `outputs/`."""
    out_dir = output_dir or OUTPUTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / "sample_outputs.json"
    csv_path = out_dir / "content_staging.csv"
    md_path = out_dir / "sample_outputs.md"

    json_path.write_text(
        json.dumps(staged_records, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=STAGING_HEADERS)
        writer.writeheader()
        for rec in staged_records:
            writer.writerow({k: rec.get(k, "") for k in STAGING_HEADERS})

    md_lines = [
        "# BrandFlow AI — Generated Sample Outputs (boAt)",
        "",
        f"Generated at: `{datetime.now(timezone.utc).isoformat()}`",
        "",
    ]
    for rec in staged_records:
        md_lines.extend(
            [
                f"## {rec['product_name']} (`{rec['sku']}`)",
                f"- **Approval Status:** `{rec['approval_status']}`",
                f"- **Guardrail Score:** `{rec['guardrail_score']}/10` | **Passed:** `{rec['guardrail_passed']}` | **Revisions:** `{rec['revision_count']}`",
                f"- **Model:** `{rec['model_used']}`",
                "",
                "### Instagram Post",
                rec["ig_caption"],
                "",
                f"**Hashtags:** {rec['ig_hashtags']}",
                "",
                f"**Visual Concept:** {rec['ig_visual_concept']}",
                "",
                f"**Image Prompt:** `{rec['ig_image_prompt']}`",
                "",
                "### Promotional Email",
                f"- **Subject:** {rec['email_subject']}",
                f"- **Preview:** {rec['email_preview']}",
                f"- **CTA:** `{rec['email_cta']}`",
                "",
                rec["email_body"],
                "",
                "### Paid Ad Hooks",
                f"1. {rec['ad_hook_1']}",
                f"2. {rec['ad_hook_2']}",
                f"3. {rec['ad_hook_3']}",
                "",
                "---",
                "",
            ]
        )

    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, csv_path, md_path
