# Project Specification: Microsoft Teams Smart Home IoT Fleet Analysis Bot (Open-Source Hybrid RAG)

## 1. Objective
Build a zero-cost, locally runnable prototype of an enterprise **Microsoft Teams Bot** and **Claude-style Web Chat UI** for real-time **Smart Home IoT fleet telemetry analysis, OTA firmware incident detection, and anomaly remediation** using **open-source LLMs** and **Hybrid RAG (Text-to-SQL + Vector Search)**.

The architecture must remain strictly **provider-agnostic** via environment variables (`MODE=LOCAL` vs `MODE=DATABRICKS`) so the local prototype (OpenAI-compatible Groq/Ollama + DuckDB + Local Vector Store) can be promoted to production (Databricks Mosaic AI Model Serving + Unity Catalog + AI Vector Search) by updating `.env` without rewriting application logic.

---

## 2. Tech Stack & Runtime Models
- **Language & Backend:** Python 3.11+, FastAPI, Uvicorn, Pydantic
- **Bot & Web Interface:** `botbuilder-core` (Microsoft Bot Framework SDK) with Rich Adaptive Cards v1.5 + fallback plain text, plus Claude-style local Web Chat UI (`backend/static/index.html`) with multi-turn conversation memory
- **Agent Orchestration:** `langgraph` + `openai` Python SDK (Groq OpenAI-compatible open-source endpoint `openai/gpt-oss-120b` / `qwen/qwen3.8-27b` or local Ollama `qwen2.5-coder:3b`/`14b` in `LOCAL` mode)
- **Database (Local):** `duckdb` (exposing a read-only view `v_customer_iot_health` masking `wifi_psk_hash` and `homeowner_email` to mirror Databricks Unity Catalog governance)
- **Vector Store (Local):** `chromadb` with `sentence-transformers` (`BAAI/bge-small-en-v1.5`) + subprocess-probed `LocalPersistentVectorStore` NumPy fallback for older CPUs
- **Dataset Domain:** Hugging Face `hoangbang/smart-home-energy-prediction` (UCI Smart Home Appliances Energy / Zigbee Multi-Room Sensor Network, 10,000 rows, with automatic offline fallback) enriched with Smart Home fleet telemetry (`SMART_THERMOSTAT`, `SMART_LOCK`, `SMART_PLUG`, `AIR_QUALITY_SENSOR`, `SECURITY_CAMERA`, `ZIGBEE_HUB`), OTA firmware `v2.2.0-rc1` regression cohort, 5 `ERR_*` failure modes, and 3 `DQ_*` data quality anomalies

---

## 3. Repository Structure

```text
prod-bot-iot/
├── README.md                    # Cross-platform setup, configuration & usage guide
├── DEMO_GUIDE.md                # Live viva walkthrough & evaluation talking points
├── PROJECT_SPEC.md              # Project specification & implementation milestones
├── PROJECT_FLOW_AND_CONCEPTS.md # Living architecture flow, concepts & modification log
├── .env.example                 # Provider-agnostic environment template
├── requirements.txt             # Python dependencies
├── data/
│   ├── prepare_iot_data.py      # Generates 10k-row Smart Home IoT fleet DB & governed view
│   ├── prod_iot.duckdb          # Generated local DuckDB database (gitignored)
│   └── runbooks/
│       └── iot_errors.md        # Smart Home OTA, device failure & DQ anomaly runbook
├── backend/
│   ├── __init__.py
│   ├── config.py                # Loads .env and switches between LOCAL and DATABRICKS backends
│   ├── db_connector.py          # Read-only SQL validator + executor (blocks DML/DDL & raw PII)
│   ├── rag_retriever.py         # Runbook chunking, subprocess probing & semantic retrieval
│   ├── agent.py                 # LangGraph Hybrid Router + multi-turn memory + self-correction
│   ├── adaptive_cards.py        # Builds Microsoft Teams Adaptive Card v1.5 JSON
│   ├── main.py                  # FastAPI server with /, /health, /api/chat & /api/messages
│   └── static/
│       └── index.html           # Claude-style local Web Chat UI with multi-turn memory
├── tests/
│   └── test_evaluation.py       # Automated pytest & Hybrid RAG evaluation suite
├── docs/
│   └── diagrams/                # Pre-rendered SVG sequence & architecture diagrams for MD preview
└── teams_manifest/
    └── manifest.json            # Teams App manifest v1.16 for sideloading via Developer Portal
```

---

## 4. Implementation Milestones

- **Milestone 1:** Environment & Configuration (`config.py`, `.env.example`, `requirements.txt`), Smart Home IoT Fleet Dataset (`data/prepare_iot_data.py` $\rightarrow$ DuckDB `raw_iot_telemetry` + read-only governed view `v_customer_iot_health` masking PII/secrets), & Operations Runbook (`data/runbooks/iot_errors.md`).
- **Milestone 2:** Read-Only SQL Guardrails (`backend/db_connector.py` blocking DML/DDL & raw table access) & Runbook RAG (`backend/rag_retriever.py` with ChromaDB / subprocess-safe `LocalPersistentVectorStore` locally and Databricks Vector Search in production).
- **Milestone 3:** LangGraph Hybrid RAG Agent (`backend/agent.py` — Intent Router, Multi-Turn Conversation Memory, Text-to-SQL with self-correction, Runbook RAG, & Grounded Synthesis).
- **Milestone 4:** Microsoft Teams Adaptive Cards (`backend/adaptive_cards.py`), FastAPI + Bot Framework Server (`backend/main.py`), Claude-style Web Chat UI (`backend/static/index.html`), Teams App Manifest (`teams_manifest/manifest.json`), Automated Evaluation Suite (`tests/test_evaluation.py`), & Viva Guide (`DEMO_GUIDE.md`).
- **Documentation:** Living flow, sequence diagrams, core concepts, and modification log maintained in [PROJECT_FLOW_AND_CONCEPTS.md](./PROJECT_FLOW_AND_CONCEPTS.md).
