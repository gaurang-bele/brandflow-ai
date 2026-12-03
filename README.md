# BrandFlow AI — Automated E-Commerce Content Pipeline (boAt)

> **Automated end-to-end multi-channel content pipeline** built for **boAt** using **Python**, **LangGraph**, **OpenRouter**, and **Google Sheets**.

BrandFlow AI ingests real product SKUs from Google Sheets, enriches them into a grounded creative brief, generates channel-formatted campaigns (Instagram caption + art-directed visual concept & image prompt, promotional email, and 3 paid ad hooks), audits every draft through a **hybrid deterministic + LLM guardrail loop**, and stages verified assets into Google Sheets for **Human-in-the-Loop (HITL)** approval.

---

## Submission Deliverables

| Deliverable | Link | Details |
| :--- | :--- | :--- |
| **Walkthrough Video** | [Watch Screen Recording (Google Drive)](https://drive.google.com/file/d/1pD2XfKR-SmKcEKMIbxjrU77Tquf3ReCn/view?usp=sharing) | End-to-end architecture walkthrough + live Google Sheets trigger demo |
| **System Design & Architecture** | [ARCHITECTURE.md](ARCHITECTURE.md) | Mermaid diagram + 6-part design (Triggers, Enrichment, Guardrails, Formatting, HITL, Scale/DLQ) |
| **Pipeline Code** | [src/graph.py](src/graph.py) · [src/nodes.py](src/nodes.py) · [src/brand.py](src/brand.py) | Modular LangGraph `StateGraph`, OpenRouter fallback routing & hybrid guardrails |
| **Sample Outputs (3 SKUs)** | [outputs/sample_outputs.md](outputs/sample_outputs.md) · [outputs/sample_outputs.json](outputs/sample_outputs.json) | Live generated campaigns for Airdopes 141, Nirvana Ion ANC, and Rockerz 450 Pro |

---

## Why This Architecture Stands Out

- **Hybrid Anti-Hallucination Guardrails ([`src/brand.py`](src/brand.py)):** Combines deterministic regex spec/price verification (`₹`, hours, `mm`, `dB`, `ms`, `IPX`, Bluetooth version) + banned AI-cliché checks with an LLM Brand & Fact Critic. Failing drafts automatically loop through `revise` (up to 2 retries) before staging.
- **Unmistakable boAt Voice ([`data/brand_voice_boat.md`](data/brand_voice_boat.md)):** Enforces boAt's high-energy, bass-first Indian youth tone while blocking generic LLM fluff (*"elevate"*, *"unleash"*, *"symphony"*, etc.).
- **Idempotent Triggers & HITL Control Plane ([`src/sheets_client.py`](src/sheets_client.py)):** Computes a SHA-256 `idempotency_key` over SKU specs and prices so unchanged rows aren't re-run, stages drafts to `Content_Staging` as `PENDING_APPROVAL`, and logs unrecoverable errors to `Error_Log` (DLQ).
- **Resilient Execution ([`src/nodes.py`](src/nodes.py)):** Bounded concurrent batching (`ThreadPoolExecutor`), `tenacity` exponential backoff, and automatic OpenRouter primary -> fallback model routing.

---

## Live Pipeline Run Summary (3 Real boAt SKUs)

| SKU | Product | Stage Status | Brand Score | Revisions | Model Used |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `BOAT-NIRV-ION-ANC` | boAt Nirvana Ion ANC | `STAGED` (`PENDING_APPROVAL`) | `9/10` | `0` | `openai/gpt-4o-mini` |
| `BOAT-AD141` | boAt Airdopes 141 | `STAGED` (`PENDING_APPROVAL`) | `9/10` | `1` *(auto-revised by critic loop)* | `openai/gpt-4o-mini` |
| `BOAT-RCKZ-450PRO` | boAt Rockerz 450 Pro | `STAGED` (`PENDING_APPROVAL`) | `9/10` | `0` | `openai/gpt-4o-mini` |

> See full generated Instagram captions, visual concepts, image prompts, emails, and ad hooks in [`outputs/sample_outputs.md`](outputs/sample_outputs.md).

---

## Project Structure

```text
brandflow-ai/
├── ARCHITECTURE.md           # Part A: Full System Design, Mermaid diagram & scaling notes
├── README.md                 # Overview, deliverables, setup & demo guide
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
├── outputs/                  # Exported sample outputs (.md, .json, .csv)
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
- `GOOGLE_SHEET_ID`: Your Google Sheet ID or full URL.
- `GOOGLE_SERVICE_ACCOUNT_FILE`: Path to your Google Cloud Service Account JSON (default: `service_account.json`).

### 3. Google Sheets Setup (2 Minutes)
1. Create a blank Google Sheet.
2. In Google Cloud Console, enable **Google Sheets API** & **Google Drive API**, create a Service Account JSON key, and save it as `service_account.json` in the repo root (git-ignored).
3. **Share** the Google Sheet (**Editor** access) with the `client_email` inside `service_account.json`.
4. Seed the `Products`, `Content_Staging`, and `Error_Log` tabs automatically:
   ```powershell
   .venv\Scripts\python.exe main.py --seed-sheet
   ```

### 4. Run the Pipeline
Run end-to-end against Google Sheets:
```powershell
.venv\Scripts\python.exe main.py --run --source sheets
```

Or run locally against `data/sample_products.csv` without Google Sheets credentials:
```powershell
.venv\Scripts\python.exe main.py --run --source csv
```

Print the compiled LangGraph Mermaid diagram:
```powershell
.venv\Scripts\python.exe main.py --print-graph
```

### 5. Run Tests
```powershell
.venv\Scripts\pytest.exe -v
```
