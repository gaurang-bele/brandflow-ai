# BrandFlow AI — Automated E-Commerce Content Pipeline (boAt)

An end-to-end, brand-safe content automation pipeline built for **boAt** using **Python**, **LangGraph**, **OpenRouter**, and **Google Sheets**.

It ingests real product SKUs, enriches them into a grounded creative brief, generates multi-channel assets (Instagram caption + visual concept/image prompt, promotional email, and 3 paid ad hooks), audits copy through a **hybrid deterministic + LLM guardrail loop**, and stages everything in Google Sheets for **Human-in-the-Loop (HITL)** approval.

---

## Project Structure

```text
brandflow-ai/
├── ARCHITECTURE.md           # Part A: Full System Design, Mermaid diagram & scaling notes
├── README.md                 # Setup, usage & Loom walkthrough guide
├── main.py                   # CLI entrypoint (--seed-sheet, --run, --print-graph)
├── requirements.txt          # Pinned Python dependencies
├── .env.example              # Environment configuration template
├── data/
│   ├── brand_voice_boat.md   # boAt tone playbook, visual palette & banned AI clichés
│   └── sample_products.csv   # 3 real boAt SKUs (Airdopes 141, Nirvana Ion ANC, Rockerz 450 Pro)
├── src/
│   ├── config.py             # Pydantic settings & OpenRouter LLM factory
│   ├── models.py             # Pydantic v2 schemas & LangGraph PipelineState
│   ├── brand.py              # Deterministic spec-grounding regex & cliché guardrails
│   ├── prompts.py            # Enrichment, Generation, Critic & Revision prompts
│   ├── nodes.py              # LangGraph nodes with Tenacity retries & model fallback
│   ├── graph.py              # Compiled StateGraph with conditional revision loop
│   └── sheets_client.py      # Google Sheets adapter (Products, Content_Staging, Error_Log)
├── outputs/                  # Auto-exported sample outputs (.md, .json, .csv)
└── tests/
    └── test_pipeline.py      # Unit tests for guardrails, idempotency & graph routing
```

---

## Quickstart

### 1. Create Virtual Environment & Install Dependencies
```powershell
python -m venv .venv
.venv\Scripts\pip.exe install -r requirements.txt
```

### 2. Configure `.env`
Copy `.env.example` to `.env` and add your keys:
```powershell
Copy-Item .env.example .env
```
Required in `.env`:
- `OPENROUTER_API_KEY`: Your OpenRouter API key.
- `GOOGLE_SHEET_ID`: The ID from your Google Sheet URL (`https://docs.google.com/spreadsheets/d/<GOOGLE_SHEET_ID>/edit`).
- `GOOGLE_SERVICE_ACCOUNT_FILE`: Path to your Google Cloud Service Account JSON (default: `service_account.json`).

### 3. Google Sheets Setup (2 Minutes)
1. Create a blank Google Sheet.
2. In Google Cloud Console, enable **Google Sheets API** & **Google Drive API**, create a Service Account key JSON, and save it as `service_account.json` in the repo root (git-ignored).
3. **Share** the Google Sheet (Editor access) with the `client_email` inside `service_account.json`.
4. Seed the 3 tabs (`Products`, `Content_Staging`, `Error_Log`) and sample boAt SKUs automatically:
   ```powershell
   .venv\Scripts\python.exe main.py --seed-sheet
   ```
   This seeds:
   - `BOAT-AD141` (**boAt Airdopes 141**) — `READY`
   - `BOAT-NIRV-ION-ANC` (**boAt Nirvana Ion ANC**) — `READY`
   - `BOAT-RCKZ-450PRO` (**boAt Rockerz 450 Pro**) — `DRAFT` *(kept as DRAFT for live demo triggering!)*

### 4. Run the Pipeline
Run against Google Sheets (reads `READY` rows, executes LangGraph, stages to `Content_Staging`, updates `Products` to `STAGED`, and saves copies in `outputs/`):
```powershell
.venv\Scripts\python.exe main.py --run --source sheets
```

Or run locally against `data/sample_products.csv` without Google Sheets credentials:
```powershell
.venv\Scripts\python.exe main.py --run --source csv
```

Print the live LangGraph Mermaid diagram:
```powershell
.venv\Scripts\python.exe main.py --print-graph
```

### 5. Run Tests
```powershell
.venv\Scripts\pytest.exe -v
```

---

## Live Demo Flow (for 5-Min Walkthrough)
1. Show [ARCHITECTURE.md](ARCHITECTURE.md) and explain the 6 components + hybrid guardrail loop.
2. Open the Google Sheet showing `Products` (`2 STAGED/READY`, `Rockerz 450 Pro` as `DRAFT`).
3. Flip `BOAT-RCKZ-450PRO` status from `DRAFT` to `READY`.
4. Run `.venv\Scripts\python.exe main.py --run --source sheets` in the terminal.
5. Watch `Rockerz 450 Pro` get enriched, generated, audited, staged into `Content_Staging` with `PENDING_APPROVAL`, and marked `STAGED` in `Products`.
