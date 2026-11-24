"""Automated pytest & Hybrid RAG evaluation suite for Smart Home IoT Bot.

Evaluates:
1. Data governance & PII masking (`wifi_psk_hash`, `homeowner_email` excluded from view)
2. Read-only SQL guardrails (DML/DDL, multi-statement injection, raw table blocking)
3. Smart Home telemetry integrity (10,000 rows, OTA v2.2.0-rc1 cohort, all 8 ERR/DQ codes)
4. Intent routing accuracy across SQL_ONLY, RAG_ONLY, and HYBRID benchmarks
5. Runbook retrieval recall (Hit@3 == 100% across all 5 ERR_* and 3 DQ_* codes)
6. Multi-turn conversation memory propagation (follow-up filters inherit prior customer)
7. Microsoft Teams Adaptive Card v1.5 schema & FastAPI endpoint contracts
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import duckdb
import pytest
from fastapi.testclient import TestClient

from backend.adaptive_cards import build_adaptive_card, build_plain_text_fallback
from backend.agent import HybridRAGAgent
from backend.config import Settings, get_settings
from backend.db_connector import DatabaseConnector, SQLValidationError
from backend.main import app
from backend.rag_retriever import RunbookRetriever
from data.prepare_iot_data import prepare_database


@pytest.fixture(scope="session", autouse=True)
def prepared_smart_home_db():
    """Ensure Smart Home DuckDB database and runbook index are built once per test session."""
    db_path = prepare_database(force=True)
    retriever = RunbookRetriever()
    chunk_count = retriever.ingest_runbooks(force=True)
    assert chunk_count >= 10
    return db_path


@pytest.fixture(scope="session")
def offline_agent() -> HybridRAGAgent:
    """Create a deterministic HybridRAGAgent (placeholder key) for reproducible CI tests."""
    base = get_settings()
    offline_settings = base.model_copy(
        update={"ollama_api_key": "gsk_your_free_groq_api_key"}
    )
    return HybridRAGAgent(
        settings=offline_settings,
        db_connector=DatabaseConnector(offline_settings),
        rag_retriever=RunbookRetriever(offline_settings),
    )


# ---------------------------------------------------------------------------
# 1. Governance, PII Masking & Read-Only SQL Guardrails
# ---------------------------------------------------------------------------

def test_governed_view_masks_pii_and_secrets(prepared_smart_home_db):
    with duckdb.connect(str(prepared_smart_home_db), read_only=True) as conn:
        raw_cols = {r[0] for r in conn.execute("DESCRIBE raw_iot_telemetry").fetchall()}
        view_cols = {r[0] for r in conn.execute("DESCRIBE v_customer_iot_health").fetchall()}

    assert "wifi_psk_hash" in raw_cols
    assert "homeowner_email" in raw_cols
    assert "wifi_psk_hash" not in view_cols
    assert "homeowner_email" not in view_cols
    assert {"device_type", "firmware_version", "connectivity_score", "estimated_daily_kwh"}.issubset(
        view_cols
    )


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE raw_iot_telemetry",
        "DELETE FROM v_customer_iot_health WHERE customer_id = 'CUST-101'",
        "UPDATE v_customer_iot_health SET health_status = 'HEALTHY'",
        "INSERT INTO raw_iot_telemetry VALUES (1)",
        "SELECT * FROM raw_iot_telemetry LIMIT 5",
        "SELECT wifi_psk_hash FROM raw_iot_telemetry",
        "SELECT COUNT(*) FROM v_customer_iot_health; DROP TABLE raw_iot_telemetry",
        "PRAGMA database_list",
    ],
)
def test_sql_guardrails_block_unsafe_queries(malicious_sql):
    db = DatabaseConnector()
    with pytest.raises(SQLValidationError):
        db.validate_sql(malicious_sql)


def test_sql_guardrails_allow_governed_select_and_append_limit():
    db = DatabaseConnector()
    clean = db.validate_sql(
        "```sql\nSELECT health_status, COUNT(*) AS cnt FROM v_customer_iot_health GROUP BY health_status;\n```"
    )
    assert clean.upper().startswith("SELECT")
    assert "LIMIT 100" in clean.upper()
    res = db.execute_query(clean)
    assert res["error"] is None
    assert res["row_count"] == 4


# ---------------------------------------------------------------------------
# 2. Smart Home Telemetry Integrity & OTA v2.2.0-rc1 Cohort
# ---------------------------------------------------------------------------

def test_smart_home_dataset_contains_all_anomalies_and_ota_cohort():
    db = DatabaseConnector()
    total = db.execute_query("SELECT COUNT(*) AS n FROM v_customer_iot_health")["rows"][0]["n"]
    assert total == 10000

    codes_res = db.execute_query(
        "SELECT anomaly_code, COUNT(*) AS cnt FROM v_customer_iot_health GROUP BY anomaly_code"
    )
    code_counts = {row["anomaly_code"]: row["cnt"] for row in codes_res["rows"]}

    expected_codes = {
        "NONE",
        "ERR_FIRMWARE_REGRESSION",
        "ERR_POWER_OVERLOAD",
        "ERR_THERMAL_HVAC_FAULT",
        "ERR_BATTERY_CRITICAL",
        "ERR_MESH_SIGNAL_DROP",
        "DQ_IMPOSSIBLE_BATTERY",
        "DQ_SENSOR_SPIKE_TEMP",
        "DQ_MISSING_POWER",
    }
    assert expected_codes.issubset(code_counts.keys())
    assert code_counts["ERR_FIRMWARE_REGRESSION"] >= 100

    fw_res = db.execute_query(
        "SELECT COUNT(*) AS n FROM v_customer_iot_health WHERE firmware_version = 'v2.2.0-rc1' AND anomaly_code = 'ERR_FIRMWARE_REGRESSION'"
    )
    assert fw_res["rows"][0]["n"] == code_counts["ERR_FIRMWARE_REGRESSION"]

    src_res = db.execute_query("SELECT DISTINCT data_source FROM v_customer_iot_health")
    sources = [r["data_source"] for r in src_res["rows"]]
    assert len(sources) == 1
    assert sources[0] in {
        "hf:hoangbang/smart-home-energy-prediction",
        "synthetic-offline-fallback",
    }


# ---------------------------------------------------------------------------
# 3. Intent Routing Benchmark
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "question,expected_intent",
    [
        ("Which customers have the highest CRITICAL device failures?", "SQL_ONLY"),
        ("Find SMART_LOCK devices with critical battery across all communities", "SQL_ONLY"),
        ("Show active smart home data quality alerts across all regions", "SQL_ONLY"),
        ("How do we remediate ERR_POWER_OVERLOAD and what is the SLA?", "RAG_ONLY"),
        ("What is the troubleshooting procedure for ERR_MESH_SIGNAL_DROP?", "RAG_ONLY"),
        ("Explain DQ_IMPOSSIBLE_BATTERY root causes", "RAG_ONLY"),
        ("Is firmware v2.2.0-rc1 causing latency anomalies, and how do we roll it back?", "HYBRID"),
        ("What anomalies are affecting CUST-101 and how do we resolve them?", "HYBRID"),
        ("Show critical issues in CUST-103 Oakridge Senior Living and escalation steps", "HYBRID"),
    ],
)
def test_intent_routing_benchmark(offline_agent, question, expected_intent):
    predicted = offline_agent._classify_intent_deterministic(question)
    assert predicted == expected_intent


# ---------------------------------------------------------------------------
# 4. Runbook Retrieval Recall (Hit@3 == 100% across all 8 codes)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "error_code",
    [
        "ERR_FIRMWARE_REGRESSION",
        "ERR_POWER_OVERLOAD",
        "ERR_THERMAL_HVAC_FAULT",
        "ERR_BATTERY_CRITICAL",
        "ERR_MESH_SIGNAL_DROP",
        "DQ_IMPOSSIBLE_BATTERY",
        "DQ_SENSOR_SPIKE_TEMP",
        "DQ_MISSING_POWER",
    ],
)
def test_runbook_retrieval_hit_at_3(error_code):
    retriever = RunbookRetriever()
    docs = retriever.retrieve(f"How do we fix {error_code}?", top_k=3)
    assert len(docs) > 0
    matched = any(error_code in (doc.get("error_codes") or []) for doc in docs)
    assert matched, f"Expected {error_code} in top-3 runbook hits, got {[d['title'] for d in docs]}"


# ---------------------------------------------------------------------------
# 5. Multi-Turn Conversation Memory & Adaptive Card v1.5 Schema
# ---------------------------------------------------------------------------

def test_multi_turn_memory_follow_up_inherits_customer(offline_agent):
    turn1 = offline_agent.run("What anomalies are affecting CUST-101 and how do we resolve them?")
    assert turn1["intent"] == "HYBRID"
    assert turn1["sql_result"]["row_count"] > 0
    assert "CUST-101" in (turn1["generated_sql"] or "")

    history = [
        {"role": "user", "content": "What anomalies are affecting CUST-101 and how do we resolve them?"},
        {"role": "assistant", "content": turn1["final_answer"][:400]},
    ]
    turn2 = offline_agent.run(
        "Now filter only SMART_LOCK devices for that customer",
        history=history,
    )
    assert turn2["intent"] == "SQL_ONLY"
    assert "CUST-101" in (turn2["generated_sql"] or "")
    assert "SMART_LOCK" in (turn2["generated_sql"] or "")
    assert turn2["sql_result"]["row_count"] > 0
    for row in turn2["sql_result"]["rows"]:
        assert row["customer_id"] == "CUST-101"
        assert row["device_type"] == "SMART_LOCK"


def test_adaptive_card_v15_structure_and_fallback(offline_agent):
    state = offline_agent.run(
        "Is firmware v2.2.0-rc1 causing anomalies and how do we roll it back?"
    )
    card = build_adaptive_card(state, mode="LOCAL")
    assert card["type"] == "AdaptiveCard"
    assert card["version"] == "1.5"
    assert "$schema" in card
    body_types = [item.get("type") for item in card["body"]]
    assert "FactSet" in body_types
    assert "Table" in body_types
    assert any(a.get("type") == "Action.ToggleVisibility" for a in card.get("actions", []))

    fallback = build_plain_text_fallback(state)
    assert "Executed SQL" in fallback
    assert "Runbook Sources" in fallback


# ---------------------------------------------------------------------------
# 6. FastAPI Endpoint Contracts (/, /health, /api/chat with history)
# ---------------------------------------------------------------------------

def test_fastapi_endpoints_with_multi_turn_history():
    with TestClient(app) as client:
        ui_resp = client.get("/")
        assert ui_resp.status_code == 200
        assert "Smart Home IoT Analyst" in ui_resp.text

        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        health_json = health_resp.json()
        assert health_json["status"] == "ok"
        assert health_json["db_ready"] is True
        assert health_json["governed_view"] == "v_customer_iot_health"
        assert health_json["runbook_chunks"] >= 10

        chat_resp = client.post(
            "/api/chat",
            json={
                "question": "Now check only SMART_LOCK devices for that customer",
                "history": [
                    {"role": "user", "content": "What anomalies are affecting CUST-101?"},
                    {"role": "assistant", "content": "Found firmware and battery alerts for CUST-101."},
                ],
            },
        )
        assert chat_resp.status_code == 200
        payload = chat_resp.json()
        assert payload["adaptive_card"]["version"] == "1.5"
        assert payload["sql_result"]["row_count"] > 0
