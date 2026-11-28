# Live Demo & Viva Walkthrough Guide — Smart Home IoT Hybrid RAG Bot

Use this step-by-step script during your **IIT Bombay GenAI Capstone Demo / Viva** to showcase Hybrid RAG, OTA incident response, multi-turn conversation memory, read-only SQL governance, Microsoft Teams Adaptive Cards, and automated evaluation.

---

## Pre-Demo Checklist (2 Minutes Before Presenting)

1. Ensure `.env` has your active Groq API key (`OLLAMA_API_KEY=gsk_...`) and `MODE=LOCAL`.
2. Start the server:
   ```powershell
   .\.venv\Scripts\uvicorn.exe backend.main:app --host 127.0.0.1 --port 3978
   ```
3. Open **http://127.0.0.1:3978** in your browser and confirm the sidebar Runtime Status dot is **green** (`v_customer_iot_health`, `openai/gpt-oss-120b`, `13 chunks`).
4. Optional (Live Teams Bot Channel): Open **Bot Framework Emulator** $\rightarrow$ **Open Bot** $\rightarrow$ `http://127.0.0.1:3978/api/messages` (blank credentials) $\rightarrow$ **Connect** to demo rendered interactive Adaptive Cards directly via `/api/messages`.
5. Optional (Automated Grading Proof): Keep a terminal ready to run `pytest -v tests/test_evaluation.py` live to show all 31 tests passing.

---

## Slide-by-Slide Video Recording Script (<= 10 Minutes)

Use this timed talking script alongside [SmartHome_IoT_Hybrid_RAG_Presentation.pptx](./deliverables/SmartHome_IoT_Hybrid_RAG_Presentation.pptx) (14 slides) to keep your recorded presentation crisp, under 10 minutes, and backed by live proof.

| Slide | Target Time | Talking Points / Speaker Script |
| :--- | :--- | :--- |
| **Slide 1 — Title** | `0:00 – 0:30` | Hello everyone, I am **Kashyap Ramisetty**. Today I will present my IIT Bombay Generative AI Final Project: the **Smart Home IoT Fleet Production Analysis Bot** — an open-source, provider-agnostic Hybrid RAG assistant combining governed Text-to-SQL and semantic runbook search across Microsoft Teams and a local Claude-style web interface. Every claim in these slides will be demonstrated live. |
| **Slide 2 — Problem Statement** | `0:30 – 1:15` | Smart Home IoT operations engineers face a classic two-world problem. Pure vector RAG hallucinates aggregations across 10,000 rows, while pure Text-to-SQL returns numbers without telling engineers how to roll back a faulty OTA release or notify Oakridge Senior Living within its 10-minute safety SLA. On top of that, raw telemetry contains Wi-Fi password hashes and resident emails that must never leak to an LLM. |
| **Slide 3 — Approach & Architecture** | `1:15 – 2:00` | Here is our end-to-end architecture. Both the Claude-style Web UI and Microsoft Teams Bot Framework endpoint feed the same 4-node LangGraph `HybridRAGAgent`. Notice the key design principle: in `HYBRID` mode, the SQL node runs first against the governed view, extracts the exact anomaly codes found in live telemetry, and appends them to the runbook search query. Switching from our zero-cost local prototype to Databricks requires changing only `.env`. |
| **Slide 4 — Step 1: Data Engineering** | `2:00 – 2:50` | Rather than using purely fabricated numbers, `data/prepare_iot_data.py` ingests **15,882** real Zigbee multi-room temperature, humidity, and appliance power readings from Hugging Face (`hoangbang/smart-home-energy-prediction`) via a 3-tier loader. We enrich 10,000 rows with 10 smart-home communities, 6 device types, an active OTA `v2.2.0-rc1` canary regression, and 150 data quality anomalies. Homeowner emails and Wi-Fi password hashes live only in `raw_iot_telemetry` and are masked out of `v_customer_iot_health`. |
| **Slide 5 — Fleet Data Profile** | `2:50 – 3:20` | These charts are generated directly from our live DuckDB database. On the left is the distribution across our 8 failure and data quality codes. On the right, notice how starkly `v2.2.0-rc1` stands out: mean latency jumps from `116.2 ms` on stable `v2.1.5` to `872.9 ms` (`7.5×`), and average reboots jump `34×` from `0.04` to `1.37`. |
| **Slide 6 — Step 2: Runbook RAG** | `3:20 – 4:05` | Step 2 covers our unstructured runbook knowledge base and vector search. `chunk_markdown()` splits `iot_errors.md` cleanly along section headings into 13 self-contained chunks and tags each with its `ERR_*` or `DQ_*` codes. To keep the app reliable across any laptop, an automatic startup check tests local PyTorch and ChromaDB first and switches cleanly to a lightweight local Python/NumPy search backup if needed—still achieving **100% Hit@3 recall** across all 8 error codes. |
| **Slide 7 — Step 3: Model Selection** | `4:05 – 4:50` | For model selection, we profiled my laptop (2-core i5 CPU, ~4.3 GB free RAM, 2 GB 940M GPU). Running a 14B model locally would thrash swap memory. Because our backend uses the standard OpenAI SDK, we run DuckDB and vector search locally while serving open-weight `openai/gpt-oss-120b` on Groq's free tier, with automatic failover to `qwen/qwen3.8-27b`—which actually triggered live under Groq's 8,000 TPM limit and kept every request succeeding. |
| **Slide 8 — Step 4: LangGraph Workflow** | `4:50 – 5:35` | Step 4 is the 4-node LangGraph agent. For a `HYBRID` query about `v2.2.0-rc1`, Node 1 routes to `HYBRID`, Node 2 runs read-only SQL, Node 3 extracts `ERR_FIRMWARE_REGRESSION` from the SQL rows to retrieve the exact OTA rollback runbook, and Node 4 synthesizes a grounded report with severity `CRITICAL`. Sliding-window memory (10 messages) lets follow-up filters inherit the customer automatically. |
| **Slide 9 — Step 5: SQL Guardrails** | `5:35 – 6:10` | Giving an LLM database access requires strict guardrails. Our 3-layer defense combines PII column masking in `v_customer_iot_health`, static SQL validation blocking 22 write/DDL keywords, `;` injection, and `raw_iot_telemetry`, plus DuckDB `read_only=True`. If a query hits a syntax error, the agent performs one bounded self-correction pass. |
| **Slide 10 — Step 6: Multi-Channel UX** | `6:10 – 6:45` | FastAPI serves two channels from one backend: a Claude-style web chat UI at `/` with collapsible SQL, runbook, and Adaptive Card drawers, and an official Microsoft Bot Framework endpoint at `/api/messages` returning rich Adaptive Cards v1.5—verified locally at \$0 cost using Microsoft Bot Framework Emulator 4.15.1. |
| **Slide 11 — Live Demo Walkthrough** | `6:45 – 9:05` | **[SWITCH TO LIVE SCREEN DEMO (~2 min 20 sec)]** Run the 5 live demos below: (1) OTA `v2.2.0-rc1` Hybrid query in Web UI + expand SQL & Runbook drawers, (2) 2-turn follow-up on `CUST-101` filtering `SMART_LOCK`, (3) `SQL_ONLY` DQ audit + `RAG_ONLY` Oakridge Senior Living SLA, (4) live Adaptive Card with **Toggle Executed SQL** in Bot Framework Emulator, and (5) `pytest -v tests/test_evaluation.py` in terminal showing `31 passed`. |
| **Slide 12 — Results Achieved** | `9:05 – 9:30` | Summarizing our verified results: **31/31** automated `pytest` tests passed (100% PII masking, 8/8 SQL injection blocks, 9/9 intent routing accuracy, 8/8 RAG Hit@3 recall), and all 5 live Groq benchmarks succeeded (`6.40s` on Q1, `7.33s` on Q5) including live automatic HTTP 429 failover to `qwen/qwen3.8-27b`. |
| **Slide 13 — Limitations & Roadmap** | `9:30 – 9:50` | We stay transparent about local constraints—Groq's free-tier rate limit, lightweight local vector fallback on laptops where PyTorch/ChromaDB cannot load, and M365 org requirements for Teams sideloading. Promoting to enterprise Databricks requires only updating `.env`, and future work includes streaming MQTT into Delta Live Tables and Human-in-the-Loop rollback buttons inside Teams cards. |
| **Slide 14 — Thank You** | `9:50 – 10:00` | Thank you for watching! All code, documentation, and evaluation tests are available at `github.com/kramis-1/prod-bot-iot`. |

---

## 5-Minute Structured Demo Flow

### Demo 1 — Flagship `HYBRID` Query: OTA Firmware `v2.2.0-rc1` Incident + Rollback
**Prompt to click or type:**
> `Is firmware v2.2.0-rc1 causing latency or reboot anomalies, and how do we roll it back?`

**What to point out to evaluators:**
1. **Intent Badge = `HYBRID`** & **Severity Badge = `CRITICAL`**.
2. Expand **Executed Read-Only SQL & Telemetry** $\rightarrow$ shows live DuckDB query against `v_customer_iot_health` isolating the exact `v2.2.0-rc1` devices (heavily concentrated in `CUST-101` Skyline Smart Apartments and `CUST-102` GreenValley Solar Homes) with elevated `latency_ms > 1500` and `reboot_count >= 3`.
3. Expand **Runbook Citations** $\rightarrow$ shows how SQL-discovered `ERR_FIRMWARE_REGRESSION` steered vector retrieval directly to the OTA rollback procedure (`ota-ctl pause --release v2.2.0-rc1` and `ota-ctl rollback --from v2.2.0-rc1 --to v2.1.5`).
4. Expand **Microsoft Teams Adaptive Card v1.5 JSON** $\rightarrow$ click **Copy Card JSON** and (optionally) paste into https://adaptivecards.io/designer/ (Host App: Microsoft Teams) to show the live Teams card.

---

### Demo 2 — Multi-Turn Conversation Memory (Follow-Up Filtering)
**Turn 1 prompt:**
> `What anomalies are affecting CUST-101 and how do we resolve them?`

**Turn 2 follow-up prompt (watch `Memory: 1 turn` in the top bar!):**
> `Now filter only SMART_LOCK devices for that customer`

**What to point out to evaluators:**
- Notice the follow-up never mentions `CUST-101` explicitly, yet the agent resolves `"that customer"` from conversation memory (`history`) and generates SQL filtering `customer_id = 'CUST-101' AND device_type = 'SMART_LOCK'`.
- Notice that `ERR_BATTERY_CRITICAL` on `SMART_LOCK` is automatically classified as **`CRITICAL`** (resident lockout / physical security risk with a 2-hour SLA), whereas on non-lock sensors it is `WARNING`.

---

### Demo 3 — `SQL_ONLY` Data Quality Audit (`DQ_*` vs `ERR_*`)
**Prompt:**
> `Show active smart home data quality alerts across all regions`

**What to point out to evaluators:**
- **Intent Badge = `SQL_ONLY`** (the LangGraph router intentionally skips vector search to save latency and tokens).
- Highlights the difference between physical device failures (`ERR_*`) and corrupted telemetry payloads (`DQ_IMPOSSIBLE_BATTERY` like `255%` or `-12%`, `DQ_SENSOR_SPIKE_TEMP` like `98.6 C` from Fahrenheit unit bugs, and `DQ_MISSING_POWER` null readings on mains plugs).

---

### Demo 4 — `RAG_ONLY` Safety Escalation & Senior Living SLA
**Prompt:**
> `How do we remediate ERR_POWER_OVERLOAD and what is the SLA for Oakridge Senior Living?`

**What to point out to evaluators:**
- **Intent Badge = `RAG_ONLY`** (skips DuckDB entirely).
- Retrieves both the remote safety relay cutoff command (`mqtt-cmd set relay_state=OFF`) and the **10-minute Senior Living safety escalation tier** for `CUST-103` *Oakridge Senior Living*.

---

### Demo 5 — Data Governance, Privacy Masking & Automated Evaluation
Run in terminal during viva:
```powershell
.\.venv\Scripts\pytest.exe -v tests/test_evaluation.py
```
**What to point out to evaluators:**
- Proves `raw_iot_telemetry` stores `wifi_psk_hash` and `homeowner_email`, while `v_customer_iot_health` masks both (mirroring **Databricks Unity Catalog** column governance).
- Proves `DatabaseConnector.validate_sql()` blocks `DROP`, `DELETE`, `UPDATE`, multi-statement SQL injection (`;`), and direct `raw_iot_telemetry` reads.
- Proves **100% Intent Routing accuracy** (9/9 benchmark queries) and **100% RAG Hit@3 recall** across all 8 Smart Home anomaly codes.

---

## High-Probability Viva Questions & Concise Answers

1. **Where does the Smart Home IoT dataset come from?**
   - Baseline room-by-room Zigbee temperatures (`T1`–`T9`), relative humidities (`RH_1`–`RH_9`), and appliance/lighting power consumption come directly from the public Hugging Face dataset [`hoangbang/smart-home-energy-prediction`](https://huggingface.co/datasets/hoangbang/smart-home-energy-prediction) (UCI Smart Home Appliances Energy Prediction, Candanedo et al.), tagged with `data_source = 'hf:hoangbang/smart-home-energy-prediction'` inside `v_customer_iot_health`, and enriched with multi-community fleet metadata, an OTA `v2.2.0-rc1` regression incident, and `DQ_*` data quality faults (with an `--offline` fallback).
2. **Why Hybrid RAG instead of pure RAG or pure Text-to-SQL?**
   - *Pure RAG* hallucinates counts and cannot aggregate 10,000 live rows; *pure Text-to-SQL* returns numbers but cannot prescribe `ota-ctl rollback` commands or 10-minute Senior Living SLAs. In our LangGraph `HYBRID` path, SQL results dynamically extract `anomaly_code` values to augment the vector query, grounding remediation in live evidence.
3. **How do you prevent LLM prompt injection from dropping tables or leaking homeowner emails?**
   - Three layers of defense-in-depth: (a) DuckDB view `v_customer_iot_health` masks `wifi_psk_hash` and `homeowner_email`, (b) `DatabaseConnector.validate_sql()` strips comments/fences and rejects DML/DDL, multi-statement `;`, and any mention of `raw_iot_telemetry`, and (c) DuckDB connections open with `read_only=True`.
4. **How does this promote from a laptop prototype to enterprise Databricks?**
   - Flip `MODE=DATABRICKS` in `.env`. `backend/config.py` switches the OpenAI SDK to Databricks Mosaic AI Model Serving, `backend/db_connector.py` switches to the Databricks SQL Statement Execution REST API over Unity Catalog, and `backend/rag_retriever.py` switches to Databricks AI Vector Search—with zero changes to `agent.py`, `adaptive_cards.py`, or `main.py`.
5. **How do you handle LLM failures or hardware limitations?**
   - Multi-model fallback (`openai/gpt-oss-120b` $\rightarrow$ `qwen/qwen3.8-27b` $\rightarrow$ deterministic fallback), 1-pass SQL self-correction on syntax/validation errors, `<think>` tag stripping for reasoning models, and subprocess probing (`_probe_native_runtime()`) that prevents native PyTorch/ChromaDB crashes on older CPUs.
