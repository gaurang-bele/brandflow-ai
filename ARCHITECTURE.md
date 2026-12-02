# System Design & Architecture — BrandFlow AI (boAt)

## 1. End-to-End Pipeline Architecture

```mermaid
flowchart LR
    subgraph Input["1. Trigger & Input"]
        GS_IN[("Google Sheets: Products Tab\n(status = READY)")]
        WH["Production Trigger:\nShopify Webhook / Cron"]
    end

    subgraph Orchestrator["2-4. LangGraph Content Pipeline (Python + OpenRouter)"]
        ING["Ingest & Idempotency Hash\n(SHA-256 Spec Fingerprint)"]
        ENR["Enrich & Ground Facts\n(Live URL Scrape + Brief LLM)"]
        GEN["Multi-Channel Generator\n(boAt Playbook + Pydantic JSON)"]
        DET["Deterministic Guardrails\n(Cliché Ban + Spec Number Regex)"]
        CRT["LLM Brand & Fact Critic\n(Voice Score >= 7 + Zero Hallucination)"]
        REV["Targeted Revision Node\n(Max 2 Iterations)"]

        ING --> ENR --> GEN --> DET --> CRT
        CRT -->|"Failed & rev < 2"| REV --> DET
    end

    subgraph Staging["5. Human-in-the-Loop & Publishing"]
        GS_OUT[("Google Sheets: Content_Staging\n(PENDING_APPROVAL)")]
        REV_UI["Brand Manager Review\n(APPROVED / REJECTED + Notes)"]
        PUB["Downstream Schedulers\n(Meta Graph API, Klaviyo, Flux/Canva)"]

        GS_OUT --> REV_UI -->|"APPROVED"| PUB
    end

    subgraph Reliability["6. Observability & Error Handling"]
        DLQ[("Google Sheets: Error_Log\n(Dead Letter Queue)")]
        FB["OpenRouter Fallback Model\n+ Tenacity Exponential Backoff"]
    end

    GS_IN --> ING
    WH -.->|"Production Scale"| ING
    CRT -->|"Passed or Max Retries"| GS_OUT
    ENR -.->|"Unrecoverable Error"| DLQ
    GEN -.->|"Primary Model 429/5xx"| FB
    FB -.->|"All Retries Exhausted"| DLQ
```

---

## 2. Core Architecture Breakdown

### 1. Trigger & Input
- **Prototype Trigger:** The `Products` tab in Google Sheets acts as the control plane. Any row whose `status` is set to `READY` is picked up by `main.py --run` (or a scheduled cron / Apps Script webhook).
- **Idempotency:** Each row generates a deterministic 16-char SHA-256 `idempotency_key` over `sku`, `product_name`, `selling_price_inr`, `mrp_inr`, `key_specs`, and `target_audience`. Re-running the pipeline skips unchanged rows unless specs were edited or `--force-rerun` is passed.
- **Production Evolution:** Swap the Sheet poller for a Shopify `products/create` & `products/update` webhook pushing events onto a Redis/SQS queue, keeping the exact same LangGraph worker downstream.

### 2. Enrichment & Research
- **Ground-Truth Extraction:** The `enrich` node parses raw pipe-separated specs into atomic `verified_facts` inside an `EnrichedProductBrief` Pydantic schema, computes discount percentages, and maps the SKU to a concrete *boAthead* persona and daily Indian lifestyle scenarios (metro commute, gym, BGMI gaming, WFH).
- **Supplemental Live Scrape:** When `ENABLE_LIVE_URL_SCRAPE=true`, `httpx` + `BeautifulSoup` fetches the product page's `<title>` and meta description (`timeout=6s`). If the storefront blocks bots or times out, the node **degrades gracefully** and relies strictly on verified sheet specs.
- **Production Extension:** Plug in scraped Amazon/Flipkart top customer reviews and competitor price-band benchmarks into `EnrichedProductBrief` for richer objection-handling angles.

### 3. Content Generation & Guardrails (Anti-Hallucination + Brand Voice)
To prevent generic "AI fluff" and fabricated hardware specs, BrandFlow AI uses a **two-layer hybrid guardrail** inside a conditional LangGraph loop (`generate -> guardrail_critic -> revise`):
1. **Prompt & Playbook Grounding:** `data/brand_voice_boat.md` encodes boAt's exact tone ("Plug Into Nirvana", punchy short sentences, bass-first bragging rights, natural Indian youth slang) and forbids corporate stiffness.
2. **Layer 1 — Deterministic Audit (`src/brand.py`):**
   - Scans all generated copy against a hard ban-list of generic AI clichés (`elevate`, `unleash`, `symphony`, `delve`, `game-changer`, `tapestry`, etc.).
   - Enforces channel formatting bounds (IG 30–110 words, `#boAt` hashtag present, Email subject <= 60 chars, Ad hooks <= 28 words).
   - **Regex Numeric Spec Grounding:** Extracts every price (`₹...`) and spec number tied to hardware units (`hours`, `mm`, `dB`, `ms`, `mAh`, `IPX`, `v5.x`) and verifies it appears in the ground-truth product facts. Any invented spec (e.g., claiming `50 hours` when the SKU has `42 hours`) triggers an immediate violation.
3. **Layer 2 — LLM Brand & Fact Critic:** Audits tone alignment (1–10 score, threshold `>= 7`) and semantic claims. If either layer fails, the graph routes to `revise` with surgical instructions (capped at `MAX_REVISIONS=2`, after which the row is still staged with an `Auto-flagged` note for human attention).

### 4. Asset Creation & Formatting
All outputs are enforced via Pydantic `with_structured_output(ChannelContent)` so downstream tools receive clean, schema-validated fields without fragile regex parsing:
- **Instagram:** Caption + 5–8 hashtags + art-directed `visual_concept` (boAt crimson-red & matte-black aesthetic) + ready-to-run `image_generation_prompt` (compatible with Flux / Bannerbear / Canva).
- **Promotional Email:** Subject line, preheader preview text, scannable Markdown body with bulleted specs, and CTA button label.
- **Paid Social Ad Hooks:** 3 distinct angles (`pain_point`, `spec_value_flex`, `lifestyle_vibe`) with headline + primary hook text.

### 5. Human-in-the-Loop (HITL) & Publishing
- **Staging Area:** Every completed SKU is appended to the `Content_Staging` tab in Google Sheets with `approval_status = PENDING_APPROVAL`, `guardrail_score`, `revision_count`, and full channel copy. Simultaneously, the `Products` tab updates `status -> STAGED` and writes `last_run_at`.
- **Approval Gate:** A brand manager reviews the row, optionally edits copy or adds `reviewer_notes`, and flips `approval_status` to `APPROVED` or `REJECTED`.
- **Publishing Handoff:** In production, a lightweight Google Apps Script `onEdit` trigger (or n8n/Make watcher) fires only when `approval_status == APPROVED`, sending the payload to Meta Graph API (IG), Klaviyo/Mailchimp (Email), and Flux/Bannerbear for final visual rendering.

### 6. Scalability & Error Handling
- **1 SKU vs. 100 SKUs:**
  - *Current Prototype:* Uses `ThreadPoolExecutor(max_workers=3)` to process SKUs concurrently while respecting OpenRouter and Google Sheets API rate limits (60 writes/min per user on Sheets).
  - *100+ SKUs Scale-Out:* Decouple ingestion from workers using a task queue (Celery/Redis or Cloud Tasks) with a token-bucket rate limiter, batch Google Sheets `append_rows` calls instead of per-row writes, and cache the static `brand_voice_boat.md` system prefix for prompt-caching savings.
- **API Failure & Resilience:**
  - **Transient Retries:** Every OpenRouter call uses `tenacity` exponential backoff (3 attempts, 1s–8s).
  - **Model Fallback:** If `OPENROUTER_MODEL` fails after retries (e.g., provider outage or 429), `invoke_with_fallback` automatically routes the call to `OPENROUTER_FALLBACK_MODEL` and records which model fulfilled it.
  - **Dead Letter Queue (DLQ):** If a SKU still fails, `Products.status` is marked `ERROR` (without crashing the rest of the batch) and the exact stage, exception type, retry count, and timestamp are written to the `Error_Log` worksheet for one-click retry.
