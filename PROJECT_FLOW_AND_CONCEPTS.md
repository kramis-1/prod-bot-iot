# Project Flow & Core Concepts: Microsoft Teams Smart Home IoT Fleet Analysis Bot (Hybrid RAG)

> **Living Document Notice:** This file summarizes the end-to-end architecture, execution flow, and GenAI/Data Engineering concepts demonstrated in this repository. **Keep the Modification Log and affected sections updated whenever changes are made.**

---

## 1. Executive Overview & Problem Statement

Smart Home IoT fleet operators manage thousands of residential devices (`SMART_THERMOSTAT`, `SMART_LOCK`, `SMART_PLUG`, `AIR_QUALITY_SENSOR`, `SECURITY_CAMERA`, `ZIGBEE_HUB`) deployed across managed communities (`CUST-101` *Skyline Smart Apartments* through `CUST-110` *Nordic Smart Living*) and 4 global regions (`NA-East`, `NA-West`, `EMEA-Central`, `APAC-South`). When incidents hit production—such as an **OTA firmware `v2.2.0-rc1` regression**, a `SMART_PLUG` breaker overload, or critical `SMART_LOCK` battery drain—engineers face two disconnected workflows:

1. **Structured Telemetry Analytics:** Writing safe, privacy-compliant SQL over live sensor metrics (`ambient_temp_c`, `battery_pct`, `power_watts`, `rssi_dbm`, `latency_ms`, `packet_loss_pct`, `reboot_count`, `firmware_version`) without exposing homeowner PII (`wifi_psk_hash`, `homeowner_email`).
2. **Unstructured Operational Triage:** Searching Smart Home operations runbooks (`data/runbooks/iot_errors.md`) for exact OTA rollback commands (`ota-ctl rollback`), remote relay cutoff commands, and community SLA tiers (including 10-minute safety escalation for `CUST-103` *Oakridge Senior Living*).

This project unifies both into a **provider-agnostic, multi-turn Hybrid RAG assistant** accessible via **Microsoft Teams** (`/api/messages` with Adaptive Cards v1.5) and a local **Claude-style Web Chat UI** (`/` backed by `/api/chat`). By changing `.env` (`MODE=LOCAL` vs `MODE=DATABRICKS`), the exact same application code switches between a zero-cost local/free-tier stack and enterprise **Databricks** services.

---

## 2. End-to-End System Flow

> **Note for Markdown Preview:** Each flow below embeds a pre-rendered `.svg` diagram (`docs/diagrams/*.svg`) so built-in Markdown previews display crisp vector diagrams out of the box, paired with the editable Mermaid source.

### 2.1 Flow 0 — High-Level Architecture & Routing Overview

![High-Level Architecture Overview](docs/diagrams/flow_0_architecture.svg)

<details>
<summary>Mermaid Source (`flowchart TD`)</summary>

```mermaid
flowchart TD
    User["User (Claude-style Web UI / Teams Client)"] --> Entry{"FastAPI Entrypoint (backend/main.py)"}
    Entry -->|"GET /"| WebUI["backend/static/index.html (Multi-Turn Chat UI)"]
    Entry -->|"POST /api/chat + history"| Agent["HybridRAGAgent (backend/agent.py)"]
    Entry -->|"POST /api/messages"| Bot["ProductionDataBot (botbuilder-core)"] --> Agent

    Agent --> Router["Node 1 - route_intent (history-aware)"]
    Router -->|"SQL_ONLY"| SQLNode["Node 2 - text_to_sql"]
    Router -->|"RAG_ONLY"| RAGNode["Node 3 - runbook_rag"]
    Router -->|"HYBRID"| SQLNode

    SQLNode -->|"Validate & Run (1 retry on error)"| DB["DatabaseConnector (backend/db_connector.py)"]
    DB -->|"MODE=LOCAL"| DuckDB[("DuckDB - v_customer_iot_health")]
    DB -->|"MODE=DATABRICKS"| DBSQL[("Databricks SQL Warehouse")]

    SQLNode -->|"HYBRID - append anomaly_code values"| RAGNode
    SQLNode -->|"SQL_ONLY"| Synth["Node 4 - synthesize"]

    RAGNode --> Vec["RunbookRetriever (backend/rag_retriever.py)"]
    Vec -->|"MODE=LOCAL"| LocalVec[("ChromaDB / LocalPersistentVectorStore")]
    Vec -->|"MODE=DATABRICKS"| DBVS[("Databricks AI Vector Search")]
    RAGNode --> Synth

    Synth --> Cards["Adaptive Card v1.5 & Fallback (backend/adaptive_cards.py)"]
    Cards --> User
```

</details>

### 2.2 Flow 1 — Startup, Privacy Governance & Runbook Ingestion Sequence

![Startup, Privacy Governance & Runbook Ingestion Sequence](docs/diagrams/flow_1_startup_ingestion.svg)

<details>
<summary>Mermaid Source (`sequenceDiagram`)</summary>

```mermaid
sequenceDiagram
    autonumber
    participant API as FastAPI Lifespan
    participant CFG as Settings (config.py)
    participant PREP as prepare_iot_data.py
    participant HF as Hugging Face Hub
    participant DUCK as DuckDB (prod_iot.duckdb)
    participant RAG as RunbookRetriever
    participant PROBE as Subprocess Probe
    participant VEC as Vector Store (chroma_db)

    API->>CFG: reload_settings() from .env
    CFG-->>API: MODE=LOCAL, active LLM and paths
    API->>PREP: prepare_database(force=False)
    PREP->>HF: Fetch hoangbang/smart-home-energy-prediction (datasets / Parquet API)
    HF-->>PREP: 15882 real Zigbee multi-room & appliance rows (or offline fallback)
    PREP->>DUCK: Create raw_iot_telemetry (10k Smart Home rows + PII/wifi_psk_hash)
    PREP->>DUCK: Create v_customer_iot_health (masks PII + data_source + kWh + connectivity_score)
    DUCK-->>API: Smart Home Fleet DB ready (OTA v2.2.0-rc1 + ERR + DQ alerts)
    API->>RAG: ingest_runbooks(force=False)
    RAG->>RAG: chunk_markdown(iot_errors.md) by headings & extract ERR/DQ codes
    RAG->>PROBE: _probe_native_runtime() isolated check
    alt Native Torch & ChromaDB succeed
        PROBE-->>RAG: st_ok=True, chroma_ok=True
        RAG->>VEC: Upsert via SentenceTransformer + ChromaDB
    else Native DLL or Rust access violation detected
        PROBE-->>RAG: Fallback triggered safely
        RAG->>VEC: Upsert via OfflineHash + LocalPersistentVectorStore JSON
    end
    VEC-->>API: Runbook chunks indexed & ready
```

</details>

### 2.3 Flow 2 — End-to-End `HYBRID` OTA Incident & Multi-Turn Query Sequence

![End-to-End HYBRID OTA Incident & Multi-Turn Query Sequence](docs/diagrams/flow_2_hybrid_query.svg)

<details>
<summary>Mermaid Source (`sequenceDiagram`)</summary>

```mermaid
sequenceDiagram
    autonumber
    participant U as User (Web UI / Teams)
    participant API as FastAPI (main.py)
    participant AG as HybridRAGAgent (LangGraph)
    participant LLM as OpenAI SDK (Groq / Ollama / Mosaic AI)
    participant DB as DatabaseConnector
    participant RAG as RunbookRetriever

    U->>API: POST /api/chat (Is v2.2.0-rc1 causing anomalies & how to roll back? + history)
    API->>AG: arun(question, history)
    AG->>LLM: Node 1 route_intent (SQL_ONLY / RAG_ONLY / HYBRID)
    LLM-->>AG: HYBRID
    AG->>LLM: Node 2 text_to_sql (SELECT on v_customer_iot_health using history)
    LLM-->>AG: SELECT customer_id, device_type, anomaly_code, AVG(latency_ms)...
    AG->>DB: validate_sql() + execute_query()
    DB-->>AG: Affected v2.2.0-rc1 devices (ERR_FIRMWARE_REGRESSION)
    Note over AG,RAG: HYBRID mode appends discovered anomaly_code values
    AG->>RAG: Node 3 runbook_rag retrieve(question + ERR_FIRMWARE_REGRESSION, top_k=3)
    RAG-->>AG: OTA Rollback Runbook (ota-ctl rollback to v2.1.5 + 15-min SLA)
    AG->>LLM: Node 4 synthesize (ground answer in SQL rows + rollback steps)
    LLM-->>AG: Actionable Markdown incident report
    AG-->>API: AgentState (answer, severity=CRITICAL, sql_result, rag_docs)
    API-->>U: JSON + Adaptive Card v1.5 payload (UI appends turn to history)
```

</details>

### 2.4 Flow 3 — Read-Only SQL Guardrails & Self-Correction Sequence

![Read-Only SQL Guardrails & Self-Correction Sequence](docs/diagrams/flow_3_sql_guardrails_retry.svg)

<details>
<summary>Mermaid Source (`sequenceDiagram`)</summary>

```mermaid
sequenceDiagram
    autonumber
    participant NODE as _text_to_sql_node
    participant LLM as LLM (OpenAI SDK)
    participant VAL as DatabaseConnector.validate_sql()
    participant EXEC as DuckDB / Databricks SQL

    NODE->>LLM: Generate read-only SELECT using schema + conversation history
    LLM-->>NODE: Candidate SQL query
    NODE->>VAL: Strip fences/comments & inspect syntax
    alt Contains DML/DDL or raw_iot_telemetry or multiple statements
        VAL-->>NODE: Raise SQLValidationError (blocked)
        NODE->>LLM: Self-correction prompt with validation error
        LLM-->>NODE: Corrected SELECT on v_customer_iot_health
        NODE->>VAL: Re-validate corrected SQL
        VAL-->>NODE: Clean SQL with LIMIT 100 appended
    else Valid read-only SELECT or WITH query
        VAL-->>NODE: Clean SQL with LIMIT 100 appended
    end
    NODE->>EXEC: execute_query(clean_sql) in read-only mode
    alt Runtime SQL syntax error on first attempt
        EXEC-->>NODE: Database error message
        NODE->>LLM: Self-correction pass (1 retry max)
        LLM-->>NODE: Repaired SQL query
        NODE->>EXEC: Re-execute repaired SQL
    end
    EXEC-->>NODE: JSON-serializable rows + columns + row_count
```

</details>

### 2.5 Flow 4 — Multi-Channel (`/` vs `/api/messages`) & Dual-Mode (`LOCAL` vs `DATABRICKS`) Sequence

![Multi-Channel & Dual-Mode Sequence](docs/diagrams/flow_4_multichannel_dualmode.svg)

<details>
<summary>Mermaid Source (`sequenceDiagram`)</summary>

```mermaid
sequenceDiagram
    autonumber
    participant WEB as Browser UI (GET /)
    participant TEAMS as Microsoft Teams (/api/messages)
    participant BOT as ProductionDataBot (botbuilder-core)
    participant AG as HybridRAGAgent
    participant CARDS as adaptive_cards.py
    participant CFG as Settings (MODE switch)

    alt Local Claude-style Web UI Channel
        WEB->>AG: POST /api/chat (question + conversationHistory)
        AG->>CFG: Check MODE (LOCAL vs DATABRICKS)
        CFG-->>AG: Route to DuckDB/LocalVec OR Databricks SQL/Vector Search
        AG-->>CARDS: build_adaptive_card(state)
        CARDS-->>WEB: Answer + SQL/RAG/Card drawers + updated turn memory
    else Microsoft Teams Channel
        TEAMS->>BOT: POST /api/messages (Bot Framework Activity)
        BOT->>BOT: Strip mention tags & load thread history
        BOT->>AG: arun(cleaned_question, history)
        AG-->>BOT: AgentState (update thread memory)
        BOT->>CARDS: build_adaptive_card() + build_plain_text_fallback()
        CARDS-->>TEAMS: Adaptive Card v1.5 attachment + fallback text
    end
```

</details>

### 2.6 Step-by-Step Execution Lifecycle

1. **Startup Initialization (`lifespan` in `backend/main.py`):**
   - Calls `reload_settings()` so edits to `.env` take effect cleanly on startup.
   - In `MODE=LOCAL`, ensures `data/prod_iot.duckdb` exists with the Smart Home schema (invoking `prepare_database()` if absent or stale) and indexes `data/runbooks/*.md` via `RunbookRetriever.ingest_runbooks()`.
2. **History-Aware Intent Classification (`_route_intent_node` in `backend/agent.py`):**
   - Incorporates prior turns from `state["history"]` and classifies questions into `SQL_ONLY`, `RAG_ONLY`, or `HYBRID`.
3. **Governed Text-to-SQL & Self-Correction (`_text_to_sql_node` + `DatabaseConnector`):**
   - Injects the Smart Home `v_customer_iot_health` schema and recent conversation turns (resolving follow-ups like *"only smart locks for that customer"*).
   - Validates SQL through `DatabaseConnector.validate_sql()` (blocking DML/DDL, multi-statement `;`, and `raw_iot_telemetry`, enforcing `LIMIT 100`) with **1 self-correction pass** on error.
4. **Query-Augmented Semantic Retrieval (`_runbook_rag_node` + `RunbookRetriever`):**
   - Appends distinct non-`NONE` `anomaly_code` values returned by SQL (e.g., `ERR_FIRMWARE_REGRESSION`, `ERR_POWER_OVERLOAD`, `ERR_BATTERY_CRITICAL`, `DQ_SENSOR_SPIKE_TEMP`) to retrieve the top-3 matching runbook remediation sections.
5. **Grounded Synthesis & Multi-Channel Formatting (`_synthesize_node` + `adaptive_cards.py`):**
   - Computes `status_severity` deterministically (`CRITICAL` for `ERR_FIRMWARE_REGRESSION`, `ERR_POWER_OVERLOAD`, `ERR_THERMAL_HVAC_FAULT`, and `SMART_LOCK` `ERR_BATTERY_CRITICAL`; `WARNING` for non-lock battery warnings, mesh drops, and `DQ_*` alerts; else `HEALTHY`/`INFO`).
   - Synthesizes a grounded Markdown response and generates a **Microsoft Teams Adaptive Card v1.5** plus plain-text fallback.

---

## 3. Core Concepts Demonstrated

### 3.1 Hybrid RAG (Structured Text-to-SQL + Unstructured Vector Search)
Pure vector RAG cannot count affected devices across 10,000 rows or compare average latency across firmware cohorts (`v2.1.5` vs `v2.2.0-rc1`); pure Text-to-SQL cannot prescribe `ota-ctl rollback` commands or 10-minute Senior Living safety escalation tiers. Combining them in a directed graph lets **SQL findings dynamically steer vector retrieval**.

### 3.2 Agentic State Machines, Multi-Turn Memory & Self-Correcting SQL (`LangGraph`)
`backend/agent.py` uses `langgraph.graph.StateGraph(AgentState)` with conditional edges, bounded 1-pass SQL self-correction, and sliding-window conversation memory (`history`, capped at 10 messages) across both the Claude-style Web UI and Microsoft Teams threads.

### 3.3 Privacy Governance, Column Masking, & Defense-in-Depth SQL Guardrails
`raw_iot_telemetry` stores homeowner PII and security secrets (`wifi_psk_hash`, `homeowner_email`). Three layers protect that data:
1. **Governed View (`v_customer_iot_health`):** Masks `wifi_psk_hash` and `homeowner_email`, computes derived metrics (`estimated_daily_kwh`, `connectivity_score`), and classifies rows into `anomaly_code`, `anomaly_category` (`FIRMWARE_INCIDENT`, `DEVICE_FAILURE`, `DATA_QUALITY_ANOMALY`, `NORMAL`), and `health_status`—mirroring **Databricks Unity Catalog**.
2. **Read-Only SQL Validator (`DatabaseConnector.validate_sql()`):** Blocks DML/DDL, multi-statement injection (`;`), and direct `raw_iot_telemetry` queries, and appends `LIMIT 100`.
3. **Read-Only Engine Mode:** DuckDB connections open with `read_only=True`.

### 3.4 Realistic Smart Home Failure Modes vs Data Quality Anomalies
Separates **OTA firmware regressions** (`ERR_FIRMWARE_REGRESSION` on `v2.2.0-rc1`) and **physical device failures** (`ERR_POWER_OVERLOAD`, `ERR_THERMAL_HVAC_FAULT`, `ERR_BATTERY_CRITICAL`, `ERR_MESH_SIGNAL_DROP`) from **sensor/pipeline data quality anomalies** (`DQ_IMPOSSIBLE_BATTERY`, `DQ_SENSOR_SPIKE_TEMP`, `DQ_MISSING_POWER`) so corrupted payloads can be quarantined before distorting energy billing or safety dispatches.

### 3.5 Structure-Aware Markdown Chunking & Metadata Extraction
`RunbookRetriever.chunk_markdown()` splits Markdown runbooks semantically along `##` and `###` boundaries and extracts `ERR_*` / `DQ_*` codes into chunk metadata, achieving **100% Hit@3 recall** across all 8 anomaly codes in automated tests.

### 3.6 Provider-Agnostic Dual-Mode Architecture (`MODE=LOCAL` vs `MODE=DATABRICKS`)

| Layer | `MODE=LOCAL` (Prototype / Option B) | `MODE=DATABRICKS` (Enterprise Production) |
| :--- | :--- | :--- |
| **LLM Serving (`openai` SDK)** | Groq OpenAI-compatible API (`openai/gpt-oss-120b` / `qwen/qwen3.8-27b`) or local Ollama | Databricks Mosaic AI Model Serving (`/serving-endpoints`) |
| **Governed Analytics DB** | Local DuckDB (`data/prod_iot.duckdb` $\rightarrow$ `v_customer_iot_health`) | Databricks SQL Warehouse REST API (`/api/2.0/sql/statements` $\rightarrow$ Unity Catalog view) |
| **Vector Store** | Local ChromaDB / `LocalPersistentVectorStore` (`data/chroma_db/`) | Databricks Mosaic AI Vector Search REST API (`/api/2.0/vector-search/indexes/.../query`) |

### 3.7 Graceful Degradation, Hardware Resilience & Automated Evaluation
- **Multi-Model & Offline Fallbacks:** Automatic `404`/`429` fallback (`openai/gpt-oss-120b` $\rightarrow$ `qwen/qwen3.8-27b` $\rightarrow$ deterministic fallback), `<think>` tag stripping, placeholder key detection, and subprocess native probing (`_probe_native_runtime()` $\rightarrow$ `LocalPersistentVectorStore`).
- **Automated Evaluation Suite (`tests/test_evaluation.py`):** `pytest` benchmark validating PII masking, SQL injection blocking, 9/9 Intent Routing accuracy, 8/8 RAG `Hit@3` recall, multi-turn memory inheritance, Adaptive Card v1.5 structure, and FastAPI endpoint contracts.

---

## 4. Module-by-Module Architecture Map

| File | Key Symbols & Responsibilities |
| :--- | :--- |
| [backend/config.py](./backend/config.py) | `Settings`, `get_settings()`, `reload_settings()` — `.env` loader switching LLM endpoints, credentials, and governed view names by `MODE`. |
| [data/prepare_iot_data.py](./data/prepare_iot_data.py) | `generate_smart_home_telemetry()`, `prepare_database()`, `GOVERNED_VIEW_SQL` — Loads Hugging Face `hoangbang/smart-home-energy-prediction` (with offline fallback), builds 10,000-row Smart Home IoT fleet DB, OTA `v2.2.0-rc1` regression cohort, masked PII columns, and `v_customer_iot_health`. |
| [data/runbooks/iot_errors.md](./data/runbooks/iot_errors.md) | Smart Home operations guide covering OTA rollback (`ERR_FIRMWARE_REGRESSION`), 4 device failures, 3 DQ anomalies, and Tier-1 / Senior Living SLAs. |
| [backend/db_connector.py](./backend/db_connector.py) | `SQLValidationError`, `DatabaseConnector` (`validate_sql()`, `execute_query()`, `get_schema_prompt()`) — Read-only SQL guardrails + DuckDB / Databricks SQL Warehouse executor. |
| [backend/rag_retriever.py](./backend/rag_retriever.py) | `RunbookRetriever`, `OfflineHashEmbeddingFunction`, `LocalPersistentVectorStore`, `_probe_native_runtime()` — Markdown chunking, safe native probing, ChromaDB / NumPy JSON / Databricks Vector Search retrieval. |
| [backend/agent.py](./backend/agent.py) | `AgentState`, `HybridRAGAgent`, `_format_history()`, `_has_usable_llm_credentials()` — 4-node LangGraph router, multi-turn conversation memory, Text-to-SQL with self-correction, Hybrid RAG augmentation, and grounded synthesis. |
| [backend/adaptive_cards.py](./backend/adaptive_cards.py) | `build_adaptive_card()`, `build_plain_text_fallback()` — Adaptive Card v1.5 generator and plain-text Markdown formatter. |
| [backend/main.py](./backend/main.py) | `app`, `ProductionDataBot`, `lifespan()`, `GET /`, `GET /health`, `POST /api/chat`, `POST /api/messages` — FastAPI server & multi-turn Bot Framework adapter. |
| [backend/static/index.html](./backend/static/index.html) | Self-contained Claude-style chat frontend with multi-turn memory, Markdown/table rendering, and SQL/RAG/Card inspection drawers. |
| [tests/test_evaluation.py](./tests/test_evaluation.py) | Automated `pytest` suite covering privacy governance, SQL guardrails, intent routing, RAG Hit@3 recall, multi-turn memory, Adaptive Cards, and FastAPI endpoints. |
| [DEMO_GUIDE.md](./DEMO_GUIDE.md) | 5-minute live demo script and viva Q&A guide. |
| [README.md](./README.md) | Cross-platform (Windows, macOS, Linux) installation, `.env` configuration, usage, and troubleshooting guide. |
| [teams_manifest/manifest.json](./teams_manifest/manifest.json) | Microsoft Teams App Manifest v1.16 with `personal`, `team`, and `groupChat` scopes and Smart Home starter prompts. |

---

## 5. Living Modification Log

| Date | Modification | Files Affected | Summary & Concepts Updated |
| :--- | :--- | :--- | :--- |
| **2026-11-21** | **Milestones 1–4 Initial Scaffold** | `PROJECT_SPEC.md`, `.gitignore`, `.env.example`, `requirements.txt`, `data/prepare_iot_data.py`, `data/runbooks/iot_errors.md`, `backend/{__init__,config,db_connector,rag_retriever,agent,adaptive_cards,main}.py`, `teams_manifest/manifest.json` | Built full dual-mode Hybrid RAG architecture: DuckDB `v_customer_iot_health` governance, read-only SQL validator, ChromaDB Markdown chunking, 4-node LangGraph workflow, Teams Adaptive Cards v1.5, FastAPI + Bot Framework endpoints, and Teams manifest. |
| **2026-11-21** | **Option B Laptop Tuning & Runtime Hardening** | `.env`, `.env.example`, `requirements.txt`, `backend/config.py`, `backend/agent.py`, `backend/rag_retriever.py` | Installed Python 3.11.9 + `.venv` (CPU PyTorch), switched primary `MODE=LOCAL` LLM to cloud OpenAI-compatible Groq endpoint, added placeholder API key guard + `429`/`400`/`404` fallback, pinned `chromadb<1.0.0`, and added `_probe_native_runtime()` + `LocalPersistentVectorStore` fallback. |
| **2026-11-22** | **Claude-Style Chat UI & Active Groq Model Alignment** | `backend/static/index.html`, `backend/main.py`, `.env`, `.env.example`, `backend/config.py`, `backend/agent.py` | Created interactive Claude-style chat frontend (`GET /`) with Markdown/table rendering and collapsible SQL, RAG, and Adaptive Card drawers; added `reload_settings()` in FastAPI `lifespan`; updated Groq defaults to `openai/gpt-oss-120b` / `qwen/qwen3.8-27b` and added `<think>` block stripping. |
| **2026-11-22** | **Living Flow Documentation & Pre-Rendered Mermaid SVGs** | `PROJECT_FLOW_AND_CONCEPTS.md`, `PROJECT_SPEC.md`, `docs/diagrams/*.svg` | Documented end-to-end architecture, core concepts, 4 Mermaid `sequenceDiagram` flows, and rendered local SVG previews. |
| **2026-11-24** | **Cross-Platform `README.md` & GitHub Push** | `README.md`, `PROJECT_FLOW_AND_CONCEPTS.md`, `PROJECT_SPEC.md` | Added full Windows/macOS/Linux setup and usage guide; pushed repository to `https://github.com/kramis-1/prod-bot-iot`. |
| **2026-11-24** | **Smart Home IoT Fleet Overhaul & Submission Polish** | `data/prepare_iot_data.py`, `data/runbooks/iot_errors.md`, `backend/{db_connector,agent,main,adaptive_cards}.py`, `backend/static/index.html`, `teams_manifest/manifest.json`, `tests/test_evaluation.py`, `DEMO_GUIDE.md`, `README.md`, `PROJECT_SPEC.md`, `PROJECT_FLOW_AND_CONCEPTS.md`, `docs/diagrams/*.svg` | Overhauled domain to 10,000-row Smart Home IoT Fleet Telemetry (`SMART_THERMOSTAT`, `SMART_LOCK`, `SMART_PLUG`, `AIR_QUALITY_SENSOR`, `SECURITY_CAMERA`, `ZIGBEE_HUB`), added OTA `v2.2.0-rc1` firmware regression scenario & rollback runbook, masked homeowner PII (`wifi_psk_hash`, `homeowner_email`), added multi-turn conversation memory across Web UI & Teams, built automated `pytest` Hybrid RAG evaluation suite, created `DEMO_GUIDE.md`, and re-rendered SVG diagrams. |
| **2026-11-24** | **Hugging Face Smart Home Dataset Integration** | `data/prepare_iot_data.py`, `backend/db_connector.py`, `tests/test_evaluation.py`, `PROJECT_SPEC.md`, `README.md`, `DEMO_GUIDE.md`, `PROJECT_FLOW_AND_CONCEPTS.md` | Wired live public Hugging Face dataset `hoangbang/smart-home-energy-prediction` (UCI Smart Home Zigbee multi-room sensors & appliance energy) with 3-tier loading (`datasets` -> HF Parquet API -> offline fallback) and added `data_source` provenance column to `v_customer_iot_health`. |
| **2026-11-24** | **Relative Path Portability Cleanup** | `PROJECT_FLOW_AND_CONCEPTS.md` | Replaced all absolute local file links in the Module Map with repository-relative links (`./...`) so the entire project has zero hardcoded local paths across operating systems. |
| **2026-11-24** | **Bot Framework Emulator Polish & Teams Connection Docs** | `backend/main.py`, `README.md`, `DEMO_GUIDE.md`, `PROJECT_FLOW_AND_CONCEPTS.md` | Moved Bot Framework plain-text fallback to `reply.summary` so Emulator/Teams renders a clean single Adaptive Card without duplicating text above the card; documented zero-cost Bot Framework Emulator and Azure Bot F0 Single-Tenant Teams setup steps. |
| **2026-11-28** | **Final Capstone Deliverables (Slides + Multi-Chapter Report)** | `deliverables/SmartHome_IoT_Hybrid_RAG_Presentation.pptx`, `deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.docx`, `deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.pdf`, `README.md`, `PROJECT_FLOW_AND_CONCEPTS.md` | Generated the 13-slide executive PowerPoint deck (with 10-minute speaker notes & embedded figures) and the 24-page, 9-chapter + 3-appendix Project Report (`.docx` & `.pdf`) grounded in live observed DuckDB metrics, 31/31 `pytest` results, and live Groq `openai/gpt-oss-120b` -> `qwen/qwen3.8-27b` failover benchmarks. |
| **2026-11-28** | **Widescreen Diagrams, Thank You Slide & Demo Script Separation** | `deliverables/SmartHome_IoT_Hybrid_RAG_Presentation.pptx`, `deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.{docx,pdf}`, `DEMO_GUIDE.md`, `PROJECT_FLOW_AND_CONCEPTS.md` | Upgraded Slide 3 and all 4 sequence slides (Slides 6, 8, 9, 10) + report figures to full-width 260-DPI diagrams, simplified local vector fallback wording, added Slide 14 Thank You slide, removed PowerPoint speaker notes from all slides, and consolidated the timed 14-slide video script into `DEMO_GUIDE.md`. |
| **2026-11-28** | **IP-Safe Deliverable Trimming (Report & Slides)** | `deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.{docx,pdf}`, `deliverables/SmartHome_IoT_Hybrid_RAG_Presentation.pptx`, `DEMO_GUIDE.md`, `PROJECT_FLOW_AND_CONCEPTS.md` | Replaced full SQL view code, raw setup scripts, `.env.example` dump, and internal function/file names in the Project Report with structured architectural & replication tables (keeping only the brief illustrative Q1/Q3 generated SQL sample and all flow diagrams), and removed the private GitHub repository URL from the Report, Slides, and Slide 14 speaking script. |
| **2026-11-28** | **Focused Technical Code Excerpts Restored to Project Report Only** | `deliverables/SmartHome_IoT_Hybrid_RAG_Project_Report.{docx,pdf}`, `PROJECT_FLOW_AND_CONCEPTS.md` | Added 4 concise, high-signal technical code excerpts back to the Project Report only (governed view SQL pattern, LangGraph 4-node conditional routing + SQL-steered RAG node, read-only SQL guardrail logic, and local launch commands) while keeping the private GitHub repo URL removed and leaving the PowerPoint deck untouched. |
