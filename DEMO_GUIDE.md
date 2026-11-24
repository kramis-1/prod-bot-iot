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
