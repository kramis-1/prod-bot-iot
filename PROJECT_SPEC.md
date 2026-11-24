# Project Specification: Microsoft Teams Production Data Analysis Bot (Open-Source Hybrid RAG)

## 1. Objective
Build a zero-cost, locally runnable prototype of an enterprise **Microsoft Teams Bot** for real-time production data analysis and anomaly detection using **open-source LLMs** and **Hybrid RAG (Text-to-SQL + Vector Search)**. 

The architecture must remain strictly **provider-agnostic** via environment variables (`MODE=LOCAL` vs `MODE=DATABRICKS`) so the local prototype (Ollama + DuckDB + ChromaDB) can be promoted to production (Databricks Mosaic AI Model Serving + Unity Catalog + AI Search) by updating `.env` without rewriting application logic.

---

## 2. Tech Stack & Runtime Models
- **Language & Backend:** Python 3.11+, FastAPI, Uvicorn, Pydantic
- **Bot Interface:** `botbuilder-core` (Microsoft Bot Framework SDK) with Rich Adaptive Cards + fallback plain text
- **Agent Orchestration:** `langgraph` + `openai` Python SDK (pointed at local Ollama `http://localhost:11434/v1` in `LOCAL` mode)
- **Runtime LLM (Ollama):** `qwen2.5-coder:14b` (fallback: `qwen2.5-coder:7b`)
- **Database (Local):** `duckdb` (exposing a read-only view `v_customer_iot_health` to mirror Databricks Unity Catalog governance)
- **Vector Store (Local):** `chromadb` with `sentence-transformers` (`BAAI/bge-small-en-v1.5`)
- **Dataset Source:** Hugging Face `datasets` library (`AI4I 2020 Predictive Maintenance` / `predictive-maintenance`)

---

## 3. Repository Structure
Create the following clean modular directory layout:

```text
teams-databricks-prod-bot/
├── README.md                    # Cross-platform setup, configuration & usage guide
├── PROJECT_SPEC.md
├── PROJECT_FLOW_AND_CONCEPTS.md # Living architecture flow, concepts & modification log
├── .env.example
├── requirements.txt
├── data/
│   ├── prepare_iot_data.py      # Downloads HF IoT dataset, enriches with customer_id & anomalies
│   ├── prod_iot.duckdb          # Generated local DuckDB database (gitignored)
│   └── runbooks/
│       └── iot_errors.md        # Troubleshooting guide for failure modes & data quality anomalies
├── backend/
│   ├── __init__.py
│   ├── config.py                # Loads .env and switches between LOCAL and DATABRICKS backends
│   ├── db_connector.py          # Read-only SQL validator + executor (blocks DML/DDL)
│   ├── rag_retriever.py         # ChromaDB ingestion & semantic search over data/runbooks/
│   ├── agent.py                 # LangGraph Hybrid Router (Text-to-SQL + Runbook RAG + Synthesis)
│   ├── adaptive_cards.py        # Builds Microsoft Teams Adaptive Card JSON for structured results
│   ├── main.py                  # FastAPI server with /, /api/messages (Teams) & /api/chat
│   └── static/
│       └── index.html           # Claude-style local Web Chat UI for testing & inspection
├── docs/
│   └── diagrams/                # Pre-rendered SVG sequence & architecture diagrams for MD preview
└── teams_manifest/
    └── manifest.json            # Teams App manifest for sideloading via Developer Portal
```

---

## 4. Implementation Milestones

- **Milestone 1:** Environment & Configuration (`config.py`, `.env.example`, `requirements.txt`), IoT Dataset Preparation (`data/prepare_iot_data.py` -> DuckDB `raw_iot_telemetry` + read-only governed view `v_customer_iot_health`), & Troubleshooting Runbooks (`data/runbooks/iot_errors.md`).
- **Milestone 2:** Read-Only SQL Guardrails (`backend/db_connector.py` blocking DML/DDL & raw table access) & Runbook RAG (`backend/rag_retriever.py` with ChromaDB + `BAAI/bge-small-en-v1.5` locally and Databricks Vector Search in production).
- **Milestone 3:** LangGraph Hybrid RAG Agent (`backend/agent.py` — Intent Router, Text-to-SQL with self-correction, Runbook RAG, & Synthesis).
- **Milestone 4:** Microsoft Teams Adaptive Cards (`backend/adaptive_cards.py`), FastAPI + Bot Framework Server (`backend/main.py`), Claude-style Web Chat UI (`backend/static/index.html`), & Teams App Manifest (`teams_manifest/manifest.json`).
- **Documentation:** Living flow, architecture diagrams, core concepts, and modification log maintained in [PROJECT_FLOW_AND_CONCEPTS.md](./PROJECT_FLOW_AND_CONCEPTS.md).
