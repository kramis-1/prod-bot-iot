# Project Flow & Core Concepts: Microsoft Teams Production Data Analysis Bot (Hybrid RAG)

> **Living Document Notice:** This file summarizes the end-to-end architecture, execution flow, and GenAI/Data Engineering concepts demonstrated in this repository. **Keep the Modification Log and affected sections updated whenever changes are made.**

---

## 1. Executive Overview & Problem Statement

Manufacturing and industrial IoT teams monitor thousands of machine telemetry events across customer accounts (`CUST-101` through `CUST-110`) and plant regions (`NA-East`, `EMEA-Central`, `APAC-South`, `APAC-West`). When an incident occurs, engineers face two fragmented workflows:

1. **Structured Telemetry Analytics:** Writing safe SQL queries over live sensor metrics (`air_temp_k`, `process_temp_k`, `rotational_speed_rpm`, `torque_nm`, `tool_wear_min`) to isolate impacted machines and fault counts.
2. **Unstructured Operational Triage:** Searching troubleshooting runbooks (`data/runbooks/iot_errors.md`) for failure triggers, root causes, immediate actions, and customer SLA escalation paths.

This project unifies both into a **provider-agnostic Hybrid RAG assistant** accessible via **Microsoft Teams** (`/api/messages` with Adaptive Cards v1.5) and a local **Claude-style Web Chat UI** (`/` backed by `/api/chat`). By changing `.env` (`MODE=LOCAL` vs `MODE=DATABRICKS`), the exact same application code switches between a zero-cost local/free-tier stack and enterprise **Databricks** services.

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
    Entry -->|"GET /"| WebUI["backend/static/index.html (Interactive Chat UI)"]
    Entry -->|"POST /api/chat"| Agent["HybridRAGAgent (backend/agent.py)"]
    Entry -->|"POST /api/messages"| Bot["ProductionDataBot (botbuilder-core)"] --> Agent

    Agent --> Router["Node 1 - route_intent"]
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

### 2.2 Flow 1 — Startup, DuckDB Governance & Runbook Ingestion Sequence

![Startup, DuckDB Governance & Runbook Ingestion Sequence](docs/diagrams/flow_1_startup_ingestion.svg)

<details>
<summary>Mermaid Source (`sequenceDiagram`)</summary>

```mermaid
sequenceDiagram
    autonumber
    participant API as FastAPI Lifespan
    participant CFG as Settings (config.py)
    participant PREP as prepare_iot_data.py
    participant DUCK as DuckDB (prod_iot.duckdb)
    participant RAG as RunbookRetriever
    participant PROBE as Subprocess Probe
    participant VEC as Vector Store (chroma_db)

    API->>CFG: reload_settings() from .env
    CFG-->>API: MODE=LOCAL, active LLM and paths
    API->>PREP: prepare_database(force=False)
    PREP->>DUCK: Create raw_iot_telemetry (10000 rows + internal_device_secret)
    PREP->>DUCK: Create governed view v_customer_iot_health (masks secret)
    DUCK-->>API: Database ready (HEALTHY / CRITICAL / WARNING / DQ alerts)
    API->>RAG: ingest_runbooks(force=False)
    RAG->>RAG: chunk_markdown(iot_errors.md) into 13 chunks
    RAG->>PROBE: _probe_native_runtime() isolated check
    alt Native Torch & ChromaDB succeed
        PROBE-->>RAG: st_ok=True, chroma_ok=True
        RAG->>VEC: Upsert via SentenceTransformer + ChromaDB
    else Native DLL or Rust access violation detected
        PROBE-->>RAG: Fallback triggered safely
        RAG->>VEC: Upsert via OfflineHash + LocalPersistentVectorStore JSON
    end
    VEC-->>API: 13 runbook chunks indexed
```

</details>

### 2.3 Flow 2 — End-to-End `HYBRID` Query Execution Sequence

![End-to-End HYBRID Query Execution Sequence](docs/diagrams/flow_2_hybrid_query.svg)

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

    U->>API: POST /api/chat (Anomalies for CUST-101 & how to fix?)
    API->>AG: arun(question)
    AG->>LLM: Node 1 route_intent (SQL_ONLY / RAG_ONLY / HYBRID)
    LLM-->>AG: HYBRID
    AG->>LLM: Node 2 text_to_sql (SELECT on v_customer_iot_health)
    LLM-->>AG: SELECT anomaly_code, health_status, COUNT(*) ...
    AG->>DB: validate_sql() + execute_query()
    DB-->>AG: 8 rows (ERR_POWER_SURGE, ERR_TOOL_DEGRADATION, DQ_*)
    Note over AG,RAG: HYBRID mode appends discovered anomaly_code values
    AG->>RAG: Node 3 runbook_rag retrieve(question + anomaly_codes, top_k=3)
    RAG-->>AG: Top 3 matching runbook sections from iot_errors.md
    AG->>LLM: Node 4 synthesize (ground answer in SQL rows + runbook steps)
    LLM-->>AG: Actionable Markdown analysis
    AG-->>API: AgentState (answer, severity=CRITICAL, sql_result, rag_docs)
    API-->>U: JSON + Adaptive Card v1.5 payload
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

    NODE->>LLM: Generate read-only SELECT for user question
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
        WEB->>AG: POST /api/chat (question)
        AG->>CFG: Check MODE (LOCAL vs DATABRICKS)
        CFG-->>AG: Route to DuckDB/LocalVec OR Databricks SQL/Vector Search
        AG-->>CARDS: build_adaptive_card(state)
        CARDS-->>WEB: Answer + SQL/RAG/Card drawers rendered in browser
    else Microsoft Teams Channel
        TEAMS->>BOT: POST /api/messages (Bot Framework Activity)
        BOT->>BOT: Strip mention tags from activity.text
        BOT->>AG: arun(cleaned_question)
        AG-->>BOT: AgentState
        BOT->>CARDS: build_adaptive_card() + build_plain_text_fallback()
        CARDS-->>TEAMS: Adaptive Card v1.5 attachment + fallback text
    end
```

</details>

### 2.6 Step-by-Step Execution Lifecycle

1. **Startup Initialization (`lifespan` in `backend/main.py`):**
   - Calls `reload_settings()` so edits to `.env` take effect cleanly on startup.
   - In `MODE=LOCAL`, ensures `data/prod_iot.duckdb` exists (invoking `prepare_database()` if absent) and indexes `data/runbooks/*.md` into the local vector store via `RunbookRetriever.ingest_runbooks()`.
2. **Intent Classification (`_route_intent_node` in `backend/agent.py`):**
   - Uses the configured LLM (`openai/gpt-oss-120b` on Groq in Option B, or deterministic heuristics if offline) to classify every incoming question into one of three branches:
     - `SQL_ONLY`: Pure telemetry aggregations, counts, rankings, or data quality audits.
     - `RAG_ONLY`: Pure runbook/SLA/remediation lookups (e.g., *"How do we troubleshoot `ERR_THERMAL_RUNAWAY`?"*).
     - `HYBRID`: Queries needing live database evidence **plus** operational remediation steps (e.g., *"What anomalies are affecting `CUST-101` and how do we resolve them?"*).
3. **Governed Text-to-SQL & Self-Correction (`_text_to_sql_node` + `DatabaseConnector`):**
   - Injects the schema of `v_customer_iot_health` via `get_schema_prompt()`.
   - Validates generated SQL through `DatabaseConnector.validate_sql()` (blocking DML/DDL and `raw_iot_telemetry`, enforcing `LIMIT 100`).
   - If validation or DuckDB/Databricks SQL execution raises an error, performs **1 self-correction pass** feeding the error message back to the LLM.
4. **Query-Augmented Semantic Retrieval (`_runbook_rag_node` + `RunbookRetriever`):**
   - Extracts distinct non-`NONE` `anomaly_code` values returned by the SQL step (in `HYBRID` mode) and appends them to the user's question before querying `RunbookRetriever.retrieve(..., top_k=3)`.
   - This bridges structured telemetry facts (`ERR_POWER_SURGE`, `ERR_THERMAL_RUNAWAY`, `DQ_NEGATIVE_RPM`) directly to their matching runbook remediation sections.
5. **Grounded Synthesis & Multi-Channel Formatting (`_synthesize_node` + `adaptive_cards.py`):**
   - Computes `status_severity` (`CRITICAL`, `WARNING`, `HEALTHY`, or `INFO`) deterministically from the returned telemetry rows (`health_status` and `anomaly_code`).
   - Synthesizes a concise, grounded Markdown report citing only observed metrics and retrieved runbook procedures.
   - Packages the output into a **Microsoft Teams Adaptive Card v1.5** (`build_adaptive_card()`) with a severity banner, `FactSet`, 5-row `Table` preview, runbook citations, and a collapsible SQL toggle (`Action.ToggleVisibility`), plus a plain-text Markdown fallback (`build_plain_text_fallback()`).

---

## 3. Core Concepts Demonstrated

### 3.1 Hybrid RAG (Structured Text-to-SQL + Unstructured Vector Search)
Pure vector RAG cannot count rows, compute customer failure rankings, or inspect live telemetry averages; pure Text-to-SQL cannot explain why a VFD tripped or what the 15-minute SLA escalation path is. Combining them in a directed graph lets **SQL findings dynamically steer vector retrieval**, ensuring runbook answers match the exact failure codes currently occurring in production.

### 3.2 Agentic State Machines & Self-Correcting SQL (`LangGraph`)
`backend/agent.py` models the workflow explicitly via `langgraph.graph.StateGraph(AgentState)` with conditional routing edges and bounded self-correction:
- Conditional routing avoids unnecessary database calls on `RAG_ONLY` questions and avoids unnecessary vector lookups on `SQL_ONLY` queries.
- A single self-correction retry on `SQLValidationError` or SQL syntax errors demonstrates resilient tool use without infinite loops.

### 3.3 Data Governance, Column Masking, & Defense-in-Depth SQL Guardrails
In `data/prepare_iot_data.py`, raw telemetry is stored in `raw_iot_telemetry`, which includes a sensitive `internal_device_secret` column. Analysts and LLMs never query that table directly:
- **Governed View (`v_customer_iot_health`):** Excludes `internal_device_secret`, computes derived engineering metrics (`temp_delta_k`, `estimated_power_w`, `strain_index`), and classifies rows into `anomaly_code`, `anomaly_category` (`NORMAL`, `MECHANICAL_FAILURE`, `DATA_QUALITY_ANOMALY`), and `health_status` (`HEALTHY`, `WARNING`, `CRITICAL`, `DATA_QUALITY_ALERT`)—mirroring **Databricks Unity Catalog** view governance.
- **Read-Only Validator (`DatabaseConnector.validate_sql()`):** Strips code fences and comments, blocks multiple statements (`;`), enforces leading `SELECT`/`WITH`, blocks DML/DDL keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `ATTACH`, `PRAGMA`, etc.), explicitly blocks `raw_iot_telemetry`, and appends `LIMIT 100` when omitted. Plus, local DuckDB connections open with `read_only=True`.

### 3.4 Data Quality Anomaly Detection Alongside Physical Failures
Rather than treating all anomalous telemetry identically, `enrich_telemetry()` and `v_customer_iot_health` distinguish **physical machine failures** (from the AI4I 2020 Predictive Maintenance standard: `ERR_THERMAL_RUNAWAY`, `ERR_POWER_SURGE`, `ERR_TOOL_DEGRADATION`, `ERR_OVERSTRAIN_LIMIT`, `ERR_RANDOM_FAULT`) from **sensor/pipeline data quality anomalies** (`DQ_NEGATIVE_RPM`, `DQ_SENSOR_DRIFT_TEMP`, `DQ_MISSING_TORQUE`). This teaches reliable KPI filtering (e.g., quarantining `DQ_*` payloads before computing OEE).

### 3.5 Structure-Aware Markdown Chunking & Metadata Extraction
`RunbookRetriever.chunk_markdown()` splits Markdown runbooks semantically along `##` and `###` boundaries rather than arbitrary fixed character windows, preserving complete trigger/root-cause/remediation procedures per chunk and automatically extracting `ERR_*` / `DQ_*` codes into chunk metadata.

### 3.6 Provider-Agnostic Dual-Mode Architecture (`MODE=LOCAL` vs `MODE=DATABRICKS`)
`backend/config.py` encapsulates environment switching behind clean properties (`is_local`, `llm_base_url`, `llm_api_key`, `llm_model`, `governed_view_name`):

| Layer | `MODE=LOCAL` (Prototype / Option B) | `MODE=DATABRICKS` (Enterprise Production) |
| :--- | :--- | :--- |
| **LLM Serving (`openai` SDK)** | Groq OpenAI-compatible API (`openai/gpt-oss-120b` / `qwen/qwen3.8-27b`) or local Ollama | Databricks Mosaic AI Model Serving (`/serving-endpoints`) |
| **Governed Analytics DB** | Local DuckDB (`data/prod_iot.duckdb` $\rightarrow$ `v_customer_iot_health`) | Databricks SQL Warehouse REST API (`/api/2.0/sql/statements` $\rightarrow$ Unity Catalog view) |
| **Vector Store** | Local ChromaDB / `LocalPersistentVectorStore` (`data/chroma_db/`) | Databricks Mosaic AI Vector Search REST API (`/api/2.0/vector-search/indexes/.../query`) |

### 3.7 Graceful Degradation & Hardware-Resilient Engineering
- **Multi-Model & Offline Fallbacks:** `_call_llm()` automatically falls back from `OLLAMA_MODEL` to `OLLAMA_FALLBACK_MODEL` on `404`/`429`/rate-limit/model errors, strips `<think>...</think>` tags from reasoning models, detects placeholder API keys via `_has_usable_llm_credentials()`, and falls back to deterministic SQL generation/synthesis when no LLM endpoint is reachable.
- **Native Binary Safety Probing (`_probe_native_runtime()`):** On older x86_64 Windows CPUs (such as Intel Core i5-5200U Broadwell) where `torch` DLLs or `chromadb` Rust/hnswlib native bindings can raise access violations (`0xC0000005`), `RunbookRetriever` probes both libraries in isolated subprocesses first and transparently degrades to `OfflineHashEmbeddingFunction` + `LocalPersistentVectorStore` (`data/chroma_db/runbooks_vectors.json` with NumPy cosine search) without crashing the FastAPI process.

### 3.8 Multi-Channel Presentation (Teams Adaptive Cards v1.5 & Claude-Style Web UI)
- **Microsoft Teams Channel (`backend/adaptive_cards.py` & `POST /api/messages`):** Formats replies as rich Adaptive Card v1.5 JSON (severity-colored header, `FactSet`, top-5-row `Table`, runbook citations, and `Action.ToggleVisibility` SQL inspector) wrapped inside `botbuilder-core` `ActivityHandler`.
- **Browser Test Channel (`backend/static/index.html` & `GET /`):** Provides a Claude-inspired chat UI with starter prompt chips, Markdown table/code rendering, live `/health` status, and collapsible drawers for inspecting the executed SQL, raw telemetry table, runbook citations, and Teams Adaptive Card JSON.

---

## 4. Module-by-Module Architecture Map

| File | Key Symbols & Responsibilities |
| :--- | :--- |
| [backend/config.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/config.py) | `Settings`, `get_settings()`, `reload_settings()` — `.env` loader switching LLM endpoints, credentials, and governed view names by `MODE`. |
| [data/prepare_iot_data.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/data/prepare_iot_data.py) | `prepare_database()`, `enrich_telemetry()`, `GOVERNED_VIEW_SQL` — Loads AI4I 2020 (HF `datasets` with deterministic 10,000-row fallback), enriches customers/DQ faults, creates `raw_iot_telemetry` and `v_customer_iot_health`. |
| [data/runbooks/iot_errors.md](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/data/runbooks/iot_errors.md) | Operational troubleshooting guide covering 5 `ERR_*` failure modes, 3 `DQ_*` telemetry anomalies, and SLA escalation tiers. |
| [backend/db_connector.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/db_connector.py) | `SQLValidationError`, `DatabaseConnector` (`validate_sql()`, `execute_query()`, `get_schema_prompt()`) — Read-only SQL guardrails + DuckDB / Databricks SQL Warehouse executor. |
| [backend/rag_retriever.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/rag_retriever.py) | `RunbookRetriever`, `OfflineHashEmbeddingFunction`, `LocalPersistentVectorStore`, `_probe_native_runtime()` — Markdown chunking, safe native probing, ChromaDB / NumPy JSON / Databricks Vector Search retrieval. |
| [backend/agent.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/agent.py) | `AgentState`, `HybridRAGAgent`, `_has_usable_llm_credentials()` — 4-node LangGraph router, Text-to-SQL with self-correction, Hybrid RAG augmentation, and grounded synthesis. |
| [backend/adaptive_cards.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/adaptive_cards.py) | `build_adaptive_card()`, `build_plain_text_fallback()` — Adaptive Card v1.5 generator and plain-text Markdown formatter. |
| [backend/main.py](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/main.py) | `app`, `ProductionDataBot`, `lifespan()`, `GET /`, `GET /health`, `POST /api/chat`, `POST /api/messages` — FastAPI server & Bot Framework adapter. |
| [backend/static/index.html](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/backend/static/index.html) | Self-contained Claude-style chat frontend with Markdown/table rendering and SQL/RAG/Card inspection drawers. |
| [teams_manifest/manifest.json](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/teams_manifest/manifest.json) | Microsoft Teams App Manifest v1.16 with `personal`, `team`, and `groupChat` bot scopes and starter command prompts. |
| [.env.example](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/.env.example) / [.env](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/.env) | Environment configuration (Option B primary Groq OpenAI-compatible endpoint + Option A offline Ollama backup + Databricks production template). |
| [README.md](file:///g:/Work/GenAI_IIT_Bombay/Final%20Project/README.md) | Cross-platform (Windows, macOS, Linux) installation, `.env` configuration, usage, and troubleshooting guide. |

---

## 5. Living Modification Log

| Date | Modification | Files Affected | Summary & Concepts Updated |
| :--- | :--- | :--- | :--- |
| **2026-11-21** | **Milestones 1–4 Initial Scaffold** | `PROJECT_SPEC.md`, `.gitignore`, `.env.example`, `requirements.txt`, `data/prepare_iot_data.py`, `data/runbooks/iot_errors.md`, `backend/{__init__,config,db_connector,rag_retriever,agent,adaptive_cards,main}.py`, `teams_manifest/manifest.json` | Built full dual-mode Hybrid RAG architecture: DuckDB `v_customer_iot_health` governance, read-only SQL validator, ChromaDB Markdown chunking, 4-node LangGraph workflow, Teams Adaptive Cards v1.5, FastAPI + Bot Framework endpoints, and Teams manifest. |
| **2026-11-21** | **Option B Laptop Tuning & Runtime Hardening** | `.env`, `.env.example`, `requirements.txt`, `backend/config.py`, `backend/agent.py`, `backend/rag_retriever.py` | Installed Python 3.11.9 + `.venv` (CPU PyTorch), switched primary `MODE=LOCAL` LLM to cloud OpenAI-compatible Groq endpoint to match i5-5200U hardware, added placeholder API key guard + `429`/`400`/`404` fallback, pinned `chromadb<1.0.0`, and added `_probe_native_runtime()` + `LocalPersistentVectorStore` fallback to prevent native Windows/CPU crashes. Built `data/prod_iot.duckdb` (10,000 rows) and indexed 13 runbook chunks. |
| **2026-11-22** | **Claude-Style Chat UI & Active Groq Model Alignment** | `backend/static/index.html`, `backend/main.py`, `.env`, `.env.example`, `backend/config.py`, `backend/agent.py` | Created interactive Claude-style chat frontend (`GET /`) with Markdown/table rendering and collapsible SQL, RAG, and Adaptive Card drawers; added `reload_settings()` in FastAPI `lifespan`; updated Groq defaults to active models (`openai/gpt-oss-120b` primary, `qwen/qwen3.8-27b` fallback) and added `<think>` block stripping in `_call_llm()`. |
| **2026-11-22** | **Living Flow & Concepts Documentation** | `PROJECT_FLOW_AND_CONCEPTS.md`, `PROJECT_SPEC.md` | Documented end-to-end architecture diagrams, core GenAI/data engineering concepts, module map, and modification log. |
| **2026-11-22** | **Mermaid Sequence Diagrams & Rendered SVG Previews** | `PROJECT_FLOW_AND_CONCEPTS.md`, `PROJECT_SPEC.md`, `docs/diagrams/*.svg` | Added 4 parser-safe Mermaid `sequenceDiagram` flows (Startup/Ingestion, Hybrid Query, SQL Guardrails/Self-Correction, Multi-Channel/Dual-Mode) plus the architecture flowchart, and pre-rendered crisp SVG images locally in `docs/diagrams/` for instant Markdown preview rendering. |
| **2026-11-24** | **Cross-Platform `README.md` & GitHub Push** | `README.md`, `PROJECT_FLOW_AND_CONCEPTS.md`, `PROJECT_SPEC.md` | Added full Windows/macOS/Linux setup, `.env` mode templates (Groq Option B, Ollama Option A, Databricks), CLI/Web UI testing instructions, Teams sideloading steps, and troubleshooting guide; pushed repository to `https://github.com/kramis-1/prod-bot-iot`. |
