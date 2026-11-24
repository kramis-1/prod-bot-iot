# Production IoT Data Analysis Bot (Open-Source Hybrid RAG)

An enterprise **Microsoft Teams Bot** and **Claude-style Web Chat UI** for real-time industrial IoT anomaly detection, read-only SQL analytics, and operational runbook triage using **LangGraph Hybrid RAG (Text-to-SQL + Semantic Vector Search)**.

The codebase is strictly **provider-agnostic** via `.env` (`MODE=LOCAL` vs `MODE=DATABRICKS`), allowing you to run it locally on any Windows, macOS, or Linux machine and promote the exact same code to **Databricks Mosaic AI + Unity Catalog + AI Vector Search** without rewriting application logic.

![High-Level Architecture Overview](docs/diagrams/flow_0_architecture.svg)

> For detailed sequence diagrams, architecture walkthroughs, and GenAI/Data Engineering concepts demonstrated in this project, see [PROJECT_FLOW_AND_CONCEPTS.md](./PROJECT_FLOW_AND_CONCEPTS.md) and [PROJECT_SPEC.md](./PROJECT_SPEC.md).

---

## Features

- **4-Node LangGraph Hybrid RAG Agent (`backend/agent.py`):** Routes questions across `SQL_ONLY`, `RAG_ONLY`, and `HYBRID` modes, automatically using SQL-discovered `anomaly_code` values to fetch matching troubleshooting runbook steps.
- **Read-Only SQL Guardrails & Data Governance (`backend/db_connector.py`):** Enforces `SELECT`/`WITH`-only queries, blocks DML/DDL (`DROP`, `UPDATE`, `DELETE`, etc.), blocks direct access to `raw_iot_telemetry` (masking `internal_device_secret`), appends `LIMIT 100`, and performs 1-pass LLM self-correction on SQL errors.
- **Multi-Channel Interfaces:**
  - **Claude-style Web Chat UI (`GET /`):** Rendered Markdown/tables, starter prompts, live `/health` status, and collapsible drawers for executed SQL, telemetry rows, runbook citations, and Adaptive Card JSON.
  - **Microsoft Teams Bot (`POST /api/messages`):** Microsoft Bot Framework (`botbuilder-core`) handler returning rich **Adaptive Cards v1.5** with plain-text fallback.
- **Cross-System Hardware Resilience:** Subprocess probing in `backend/rag_retriever.py` automatically falls back to a pure-Python/NumPy vector store (`LocalPersistentVectorStore`) if PyTorch or ChromaDB native bindings fail on older CPUs, and `backend/agent.py` falls back cleanly to a deterministic engine if no LLM key/server is configured.

---

## Prerequisites

- **Python 3.11+** (recommended: `3.11.9`)
- **Git**
- **One LLM backend:**
  - **Option B (Recommended for laptops / no GPU):** A free [Groq API key](https://console.groq.com/keys) (fast cloud open-source LLMs with local DuckDB + local vector search)
  - **Option A (100% Offline):** [Ollama](https://ollama.com/) installed locally
  - **Production:** Databricks Workspace with Mosaic AI Model Serving, SQL Warehouse, and Vector Search

---

## Quick Start (Run on Any Machine)

### 1. Clone the Repository

```bash
git clone https://github.com/kramis-1/prod-bot-iot.git
cd prod-bot-iot
```

### 2. Create & Activate a Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```
*(If PowerShell blocks script activation, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or invoke `.\.venv\Scripts\python.exe` and `.\.venv\Scripts\uvicorn.exe` directly.)*

**macOS / Linux (Bash / Zsh):**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install Dependencies

On laptops without a modern CUDA GPU (or to save ~2 GB of disk space), install **CPU-only PyTorch** first, then install `requirements.txt`:

```bash
python -m pip install --upgrade pip
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

*(On Apple Silicon macOS or Linux machines with a modern CUDA GPU, you can skip the CPU wheel line and run `pip install -r requirements.txt` directly.)*

### 4. Configure `.env`

Copy `.env.example` to `.env`:

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
```

**macOS / Linux:**
```bash
cp .env.example .env
```

Now open `.env` and configure **one** of the 3 modes below:

#### Option B — Fast Cloud Open-Source LLM + Local DuckDB/Vector Store (Recommended for Laptops)
Keep `MODE=LOCAL` and paste your free Groq API key from https://console.groq.com/keys:

```env
MODE=LOCAL
OLLAMA_BASE_URL=https://api.groq.com/openai/v1
OLLAMA_MODEL=openai/gpt-oss-120b
OLLAMA_FALLBACK_MODEL=qwen/qwen3.8-27b
OLLAMA_API_KEY=gsk_your_actual_groq_api_key
```

#### Option A — 100% Offline Local Ollama
Install [Ollama](https://ollama.com/), pull a model sized for your machine's RAM/VRAM:
- **8–16 GB RAM laptops (no dedicated GPU):** `ollama pull qwen2.5-coder:3b` and `ollama pull qwen2.5-coder:1.5b`
- **32 GB+ RAM or 12 GB+ VRAM workstations:** `ollama pull qwen2.5-coder:14b` and `ollama pull qwen2.5-coder:7b`

Then update `.env`:
```env
MODE=LOCAL
OLLAMA_BASE_URL=http://localhost:11434/v1
OLLAMA_MODEL=qwen2.5-coder:3b
OLLAMA_FALLBACK_MODEL=qwen2.5-coder:1.5b
OLLAMA_API_KEY=ollama
```

#### Production — Databricks Mode (`MODE=DATABRICKS`)
Switch `MODE=DATABRICKS` and populate your workspace credentials in `.env`:
```env
MODE=DATABRICKS
DATABRICKS_HOST=https://your-workspace.cloud.databricks.com
DATABRICKS_TOKEN=dapi-your-databricks-token
DATABRICKS_SERVING_ENDPOINT=https://your-workspace.cloud.databricks.com/serving-endpoints
DATABRICKS_MODEL=databricks-meta-llama-3-1-70b-instruct
DATABRICKS_HTTP_PATH=/sql/1.0/warehouses/your-warehouse-id
DATABRICKS_CATALOG=prod_catalog
DATABRICKS_SCHEMA=iot_analytics
DATABRICKS_VECTOR_SEARCH_INDEX=prod_catalog.iot_analytics.iot_runbooks_index
```

### 5. Build the Local DuckDB Database

Generate `data/prod_iot.duckdb` (`raw_iot_telemetry` + governed view `v_customer_iot_health` with 10,000 IoT telemetry records):

```bash
python data/prepare_iot_data.py
```

Optional flags:
- `--force` — Rebuild the DuckDB file from scratch.
- `--offline` — Skip Hugging Face Hub download and use the deterministic AI4I 2020 statistical generator directly.

*(Note: `backend/main.py` also auto-initializes DuckDB and ingests `data/runbooks/iot_errors.md` on server startup if they do not yet exist.)*

### 6. Start the Server

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 3978
```

Add `--reload` during active development if you want auto-restarts on file edits.

---

## How to Use & Test

### 1. Claude-Style Web Chat UI (Easiest)
Open your browser to:
- **Chat Interface:** http://127.0.0.1:3978
- **Health Check:** http://127.0.0.1:3978/health
- **Swagger API Docs:** http://127.0.0.1:3978/docs

Click any starter card in the UI or ask your own questions, then expand the drawers below each reply to inspect:
- **Executed Read-Only SQL & Telemetry Table**
- **Runbook Citations** (with `ERR_*`/`DQ_*` codes and relevance scores)
- **Microsoft Teams Adaptive Card v1.5 JSON**

### 2. CLI / API Testing (All 3 Routing Modes)

**macOS / Linux (`curl`):**
```bash
# HYBRID (Text-to-SQL + Runbook RAG + Synthesis)
curl -X POST http://127.0.0.1:3978/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question": "What anomalies are affecting CUST-101 and how do we resolve them?"}'

# SQL_ONLY (Pure DuckDB Telemetry Analytics)
curl -X POST http://127.0.0.1:3978/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question": "Which customers have the highest CRITICAL mechanical failures?"}'

# RAG_ONLY (Pure Runbook & SLA Lookup)
curl -X POST http://127.0.0.1:3978/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question": "How do we troubleshoot ERR_THERMAL_RUNAWAY and what is the SLA?"}'
```

**Windows (PowerShell):**
```powershell
$res = Invoke-RestMethod -Uri http://127.0.0.1:3978/api/chat `
  -Method Post -ContentType "application/json" `
  -Body '{"question":"What anomalies are affecting CUST-101 and how do we resolve them?"}'

$res.intent
$res.severity
$res.generated_sql
$res.answer
```

### 3. Preview Microsoft Teams Adaptive Cards & Sideloading
- **Visual Card Preview (no Azure account needed):** Click **Copy Card JSON** in the Chat UI drawer and paste it into https://adaptivecards.io/designer/ (select **Microsoft Teams** as Host App).
- **Live Microsoft Teams Integration:**
  1. Expose port `3978` via a tunnel (e.g., `ngrok http 3978`) and configure your Azure Bot messaging endpoint as `https://<your-ngrok-domain>/api/messages`.
  2. Set `MICROSOFT_APP_ID`, `MICROSOFT_APP_PASSWORD`, and `MICROSOFT_APP_TENANT_ID` in `.env`.
  3. Update `bots[0].botId` in `teams_manifest/manifest.json` and zip it with `color.png` and `outline.png` to sideload via Microsoft Teams Developer Portal.

---

## Project Structure

```text
prod-bot-iot/
├── README.md                        # Cross-platform setup & usage guide
├── PROJECT_SPEC.md                  # Technical specification & milestones
├── PROJECT_FLOW_AND_CONCEPTS.md     # Sequence diagrams, concepts & changelog
├── .env.example                     # Configuration template (LOCAL & DATABRICKS)
├── requirements.txt                 # Python dependencies
├── data/
│   ├── prepare_iot_data.py          # Builds DuckDB raw table + governed view
│   └── runbooks/
│       └── iot_errors.md            # Mechanical & DQ anomaly remediation guide
├── backend/
│   ├── config.py                    # Mode switcher (LOCAL vs DATABRICKS)
│   ├── db_connector.py              # Read-only SQL guardrails + query executor
│   ├── rag_retriever.py             # Chunking + ChromaDB / NumPy / Databricks VS
│   ├── agent.py                     # 4-node LangGraph Hybrid RAG router & agent
│   ├── adaptive_cards.py            # Teams Adaptive Card v1.5 builder
│   ├── main.py                      # FastAPI server (/, /health, /api/chat, /api/messages)
│   └── static/
│       └── index.html               # Claude-style Web Chat UI
├── docs/
│   └── diagrams/                    # Pre-rendered SVG architecture & sequence flows
└── teams_manifest/
    └── manifest.json                # Teams App Manifest v1.16
```

---

## Troubleshooting Across Different Systems

| Issue | Cause & Resolution |
| :--- | :--- |
| **`deterministic-fallback` shown as model** | `.env` still has a placeholder `OLLAMA_API_KEY`, or Ollama is not running, or the configured cloud model ID returned 404. Verify your key in `.env` and check active Groq models via `GET https://api.groq.com/openai/v1/models`. |
| **`SentenceTransformer` or `ChromaDB` probe fallback message** | On older CPUs or Windows systems missing newer VC++/SIMD runtime support, `backend/rag_retriever.py` safely detects DLL/native crashes in a subprocess and switches to `OfflineHashEmbeddingFunction` + `LocalPersistentVectorStore` (`data/chroma_db/runbooks_vectors.json`) automatically—no manual action required. |
| **Port `3978` already in use** | Change `PORT` in `.env` or run `uvicorn backend.main:app --host 127.0.0.1 --port 8000`. |
| **Switching `.env` settings** | Restart the `uvicorn` process; `lifespan()` calls `reload_settings()` on startup so updated `.env` values are loaded fresh. |
