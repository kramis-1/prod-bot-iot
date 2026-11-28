# Smart Home IoT Fleet Analysis Bot (Open-Source Hybrid RAG)

An enterprise **Microsoft Teams Bot** and **Claude-style Web Chat UI** for real-time **Smart Home IoT fleet telemetry analysis, OTA firmware incident triage, and automated runbook remediation** using **LangGraph Hybrid RAG (Text-to-SQL + Semantic Vector Search)**.

The codebase is strictly **provider-agnostic** via `.env` (`MODE=LOCAL` vs `MODE=DATABRICKS`), allowing you to run it locally on any Windows, macOS, or Linux machine and promote the exact same code to **Databricks Mosaic AI + Unity Catalog + AI Vector Search** without rewriting application logic.

![High-Level Architecture Overview](docs/diagrams/flow_0_architecture.svg)

> - **Architecture, Sequence Diagrams & Core Concepts:** [PROJECT_FLOW_AND_CONCEPTS.md](./PROJECT_FLOW_AND_CONCEPTS.md)
> - **Live Demo & Viva Walkthrough Script:** [DEMO_GUIDE.md](./DEMO_GUIDE.md)
> - **Technical Specification:** [PROJECT_SPEC.md](./PROJECT_SPEC.md)
> - **Submission Deliverables:** [Presentation Slides (`.pptx`)](./deliverables/SmartHome_IoT_Hybrid_RAG_Presentation.pptx) · [Project Report (`.pdf`)](./deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.pdf) · [Project Report (`.docx`)](./deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.docx)

---

## Features

- **Real Hugging Face Smart Home IoT Telemetry (`data/prepare_iot_data.py`):** Loads real multi-room Zigbee temperatures (`T1`–`T9`), humidities (`RH_1`–`RH_9`), and appliance/lighting power readings from [`hoangbang/smart-home-energy-prediction`](https://huggingface.co/datasets/hoangbang/smart-home-energy-prediction) (UCI Smart Home Appliances Energy dataset, with automatic offline fallback), enriched across 10 managed smart-home communities (`CUST-101`–`CUST-110`), 6 device categories, an active **OTA Firmware `v2.2.0-rc1` regression incident**, 5 `ERR_*` failure modes, and 3 `DQ_*` anomalies.
- **4-Node LangGraph Hybrid RAG Agent + Multi-Turn Memory (`backend/agent.py`):** Routes questions across `SQL_ONLY`, `RAG_ONLY`, and `HYBRID` modes, preserves conversation history for follow-ups (e.g., *"Now filter only SMART_LOCK devices for that customer"*), and uses SQL-discovered `anomaly_code` values to pull exact remediation steps.
- **Privacy Governance & Read-Only SQL Guardrails (`backend/db_connector.py`):** Masks sensitive columns (`wifi_psk_hash` and `homeowner_email`) via `v_customer_iot_health`, blocks DML/DDL (`DROP`, `UPDATE`, `DELETE`, etc.) and raw table access, appends `LIMIT 100`, and performs 1-pass LLM SQL self-correction.
- **Multi-Channel Interfaces:**
  - **Claude-style Web Chat UI (`GET /`):** Rendered Markdown/tables, live memory turn counter, starter prompts, live `/health` status, and collapsible drawers for executed SQL, telemetry rows, runbook citations, and Adaptive Card JSON.
  - **Microsoft Teams Bot (`POST /api/messages`):** Microsoft Bot Framework (`botbuilder-core`) handler with per-thread conversation memory returning rich **Adaptive Cards v1.5** + plain-text fallback.
- **Automated Evaluation Suite (`tests/test_evaluation.py`):** Verifies PII masking, SQL injection blocking, 100% Intent Routing accuracy, 100% Runbook Retrieval `Hit@3` recall, multi-turn memory inheritance, Adaptive Card v1.5 schema, and FastAPI endpoints.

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

Configure **one** of the 3 modes in `.env`:

#### Option B — Fast Cloud Open-Source LLM + Local DuckDB/Vector Store (Recommended for Laptops)
```env
MODE=LOCAL
OLLAMA_BASE_URL=https://api.groq.com/openai/v1
OLLAMA_MODEL=openai/gpt-oss-120b
OLLAMA_FALLBACK_MODEL=qwen/qwen3.8-27b
OLLAMA_API_KEY=gsk_your_actual_groq_api_key
```

#### Option A — 100% Offline Local Ollama
Pull a model sized for your hardware (`qwen2.5-coder:3b` for 8–16 GB RAM laptops, or `qwen2.5-coder:14b` for 32 GB+ RAM / GPU workstations), then set:
```env
MODE=LOCAL
OLLAMA_BASE_URL=http://localhost:11434/v1
OLLAMA_MODEL=qwen2.5-coder:3b
OLLAMA_FALLBACK_MODEL=qwen2.5-coder:1.5b
OLLAMA_API_KEY=ollama
```

#### Production — Databricks Mode (`MODE=DATABRICKS`)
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

### 5. Build the Smart Home IoT DuckDB Database

```bash
python data/prepare_iot_data.py --force
```

### 6. Run the Automated Evaluation Suite (`pytest`)

```bash
pytest -v tests/test_evaluation.py
```

### 7. Start the Server

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 3978
```

---

## How to Use & Test

### 1. Claude-Style Web Chat UI
Open your browser to:
- **Chat Interface:** http://127.0.0.1:3978
- **Health Check:** http://127.0.0.1:3978/health
- **Swagger API Docs:** http://127.0.0.1:3978/docs

### 2. CLI / API Testing (macOS, Linux, & Windows)

**macOS / Linux (`curl`):**
```bash
# HYBRID — OTA Firmware v2.2.0-rc1 Incident + Rollback Runbook
curl -X POST http://127.0.0.1:3978/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question": "Is firmware v2.2.0-rc1 causing latency or reboot anomalies, and how do we roll it back?"}'

# SQL_ONLY — Critical Battery Smart Locks
curl -X POST http://127.0.0.1:3978/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question": "Find SMART_LOCK devices with critical battery across all communities"}'

# RAG_ONLY — Safety Runbook & Senior Living SLA
curl -X POST http://127.0.0.1:3978/api/chat \
  -H "Content-Type: application/json" \
  -d '{"question": "How do we remediate ERR_POWER_OVERLOAD and what is the SLA for Oakridge Senior Living?"}'
```

**Windows (PowerShell):**
```powershell
$res = Invoke-RestMethod -Uri http://127.0.0.1:3978/api/chat `
  -Method Post -ContentType "application/json" `
  -Body '{"question":"Is firmware v2.2.0-rc1 causing latency or reboot anomalies, and how do we roll it back?"}'

$res.intent
$res.severity
$res.generated_sql
$res.answer
```

### 3. Microsoft Teams Adaptive Cards & Bot Framework Testing
- **Option A — Free Local Bot Framework Emulator (Zero Azure / Zero M365 Account Needed):**
  1. Install Microsoft **Bot Framework Emulator** (`winget install -e --id Microsoft.BotFrameworkEmulator` on Windows, or download from https://github.com/microsoft/BotFramework-Emulator/releases).
  2. Keep `MICROSOFT_APP_ID`, `MICROSOFT_APP_PASSWORD`, and `MICROSOFT_APP_TENANT_ID` blank in `.env` and start `uvicorn`.
  3. Open Bot Framework Emulator $\rightarrow$ **Open Bot** $\rightarrow$ enter `http://127.0.0.1:3978/api/messages` (leave credentials blank) $\rightarrow$ **Connect**.
  4. Send any Smart Home IoT question to view interactive Adaptive Cards v1.5 (including the clickable **Toggle Executed SQL** action) live through `/api/messages`.
- **Option B — Real Microsoft Teams Sideloading (`Azure Bot F0` Free Tier + Tunnel):**
  1. Create a Single-Tenant **Azure Bot** (`F0` Free tier) in Azure Portal, enable the **Microsoft Teams** channel, and paste `MICROSOFT_APP_ID`, `MICROSOFT_APP_PASSWORD`, and `MICROSOFT_APP_TENANT_ID` into `.env`.
  2. Expose port `3978` via `ngrok http 3978` (or Microsoft Dev Tunnels) and set your Azure Bot Messaging Endpoint to `https://<your-tunnel-host>/api/messages`.
  3. Set `bots[0].botId` in `teams_manifest/manifest.json` to your App ID, zip it with `color.png` (`192×192`) and `outline.png` (`32×32`), and upload into an M365 Teams org/dev tenant.
- **Visual Card Preview (Browser):** Click **Copy Card JSON** in the Web Chat UI drawer and paste into https://adaptivecards.io/designer/ (Host App: **Microsoft Teams**).

---

## Project Structure

```text
prod-bot-iot/
├── README.md                        # Cross-platform setup & usage guide
├── DEMO_GUIDE.md                    # Viva walkthrough script & Q&A talking points
├── PROJECT_SPEC.md                  # Technical specification & milestones
├── PROJECT_FLOW_AND_CONCEPTS.md     # Sequence diagrams, concepts & changelog
├── .env.example                     # Configuration template (LOCAL & DATABRICKS)
├── requirements.txt                 # Python dependencies
├── data/
│   ├── prepare_iot_data.py          # Generates 10k-row Smart Home IoT DuckDB & view
│   └── runbooks/
│       └── iot_errors.md            # Smart Home OTA, device failure & DQ runbook
├── backend/
│   ├── config.py                    # Mode switcher (LOCAL vs DATABRICKS)
│   ├── db_connector.py              # Read-only SQL guardrails + query executor
│   ├── rag_retriever.py             # Chunking + ChromaDB / NumPy / Databricks VS
│   ├── agent.py                     # 4-node LangGraph Hybrid RAG + multi-turn memory
│   ├── adaptive_cards.py            # Teams Adaptive Card v1.5 builder
│   ├── main.py                      # FastAPI server (/, /health, /api/chat, /api/messages)
│   └── static/
│       └── index.html               # Claude-style Web Chat UI with multi-turn memory
├── tests/
│   └── test_evaluation.py           # Automated pytest & Hybrid RAG evaluation suite
├── docs/
│   └── diagrams/                    # Pre-rendered SVG architecture & sequence flows
└── teams_manifest/
    └── manifest.json                # Teams App Manifest v1.16
```

---

## Troubleshooting Across Different Systems

| Issue | Cause & Resolution |
| :--- | :--- |
| **`deterministic-fallback` shown as model** | `.env` still has a placeholder `OLLAMA_API_KEY`, Ollama is not running, or the configured cloud model ID returned 404. Verify your key in `.env` and check active Groq models via `GET https://api.groq.com/openai/v1/models`. |
| **`SentenceTransformer` or `ChromaDB` probe fallback message** | On older CPUs or Windows systems missing newer VC++/SIMD runtime support, `backend/rag_retriever.py` detects native DLL/Rust crashes in an isolated subprocess and switches automatically to `OfflineHashEmbeddingFunction` + `LocalPersistentVectorStore` (`data/chroma_db/runbooks_vectors.json`). |
| **Port `3978` already in use** | Change `PORT` in `.env` or run `uvicorn backend.main:app --host 127.0.0.1 --port 8000`. |
| **Switching `.env` settings** | Restart `uvicorn`; `lifespan()` calls `reload_settings()` on startup. |
