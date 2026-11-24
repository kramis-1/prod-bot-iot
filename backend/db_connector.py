"""Read-only SQL validator and provider-agnostic query executor.

Enforces strict read-only guardrails (blocking DML/DDL and direct access to
`raw_iot_telemetry`) across both LOCAL (DuckDB) and DATABRICKS (SQL Warehouse
Statement Execution REST API) backends.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

import duckdb
import httpx

from backend.config import Settings, get_settings

logger = logging.getLogger(__name__)


class SQLValidationError(ValueError):
    """Raised when an incoming SQL query violates read-only or governance rules."""


FORBIDDEN_KEYWORDS_RE = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|"
    r"GRANT|REVOKE|ATTACH|DETACH|COPY|EXPORT|PRAGMA|CALL|EXEC|EXECUTE|"
    r"INSTALL|LOAD|MERGE|VACUUM"
    r")\b",
    flags=re.IGNORECASE,
)

RAW_TABLE_RE = re.compile(r"\braw_iot_telemetry\b", flags=re.IGNORECASE)
LIMIT_RE = re.compile(r"\bLIMIT\s+\d+\b", flags=re.IGNORECASE)
SINGLE_QUOTED_STR_RE = re.compile(r"'(?:''|[^'])*'")
BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", flags=re.DOTALL)
LINE_COMMENT_RE = re.compile(r"--[^\r\n]*")
CODE_FENCE_RE = re.compile(r"^```(?:sql)?\s*|\s*```$", flags=re.IGNORECASE | re.MULTILINE)


def _to_json_primitive(value: Any) -> Any:
    """Convert database driver values into JSON-serializable Python primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "item"):
        return value.item()
    return str(value)


class DatabaseConnector:
    """Validates and executes read-only analytics queries against the governed view."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()

    def validate_sql(self, sql: str) -> str:
        """Clean, validate, and enforce read-only governance on a SQL query."""
        if not sql or not sql.strip():
            raise SQLValidationError("SQL query is empty.")

        cleaned = CODE_FENCE_RE.sub("", sql).strip()
        cleaned = BLOCK_COMMENT_RE.sub(" ", cleaned)
        cleaned = LINE_COMMENT_RE.sub(" ", cleaned).strip()
        cleaned = cleaned.rstrip(";").strip()

        if not cleaned:
            raise SQLValidationError("SQL query contains no executable statements.")

        # Strip single-quoted string literals before checking statement boundaries/keywords
        syntax_only = SINGLE_QUOTED_STR_RE.sub("''", cleaned)

        if ";" in syntax_only:
            raise SQLValidationError(
                "Multiple SQL statements are not permitted; only a single SELECT query is allowed."
            )

        if not re.match(r"^(SELECT|WITH)\b", syntax_only, flags=re.IGNORECASE):
            raise SQLValidationError(
                "Only read-only SELECT or WITH queries are permitted."
            )

        forbidden_match = FORBIDDEN_KEYWORDS_RE.search(syntax_only)
        if forbidden_match:
            raise SQLValidationError(
                f"Forbidden SQL keyword detected: '{forbidden_match.group(1).upper()}'. "
                "Database writes and DDL statements are blocked."
            )

        if RAW_TABLE_RE.search(cleaned):
            raise SQLValidationError(
                "Direct access to 'raw_iot_telemetry' is blocked by governance policy. "
                f"Query '{self.settings.governed_view_name}' instead."
            )

        if not LIMIT_RE.search(syntax_only):
            cleaned = f"{cleaned}\nLIMIT 100"

        return cleaned

    def execute_query(self, sql: str) -> Dict[str, Any]:
        """Validate and execute a read-only SQL query on the configured backend."""
        clean_sql = self.validate_sql(sql)

        if self.settings.is_local:
            return self._execute_duckdb(clean_sql)
        return self._execute_databricks(clean_sql)

    def _execute_duckdb(self, clean_sql: str) -> Dict[str, Any]:
        """Execute read-only SQL against local DuckDB."""
        db_path = self.settings.duckdb_path
        if not db_path.exists():
            raise FileNotFoundError(
                f"DuckDB database not found at '{db_path}'. "
                "Run 'python data/prepare_iot_data.py' first."
            )

        with duckdb.connect(str(db_path), read_only=True) as conn:
            cursor = conn.execute(clean_sql)
            columns = [desc[0] for desc in (cursor.description or [])]
            raw_rows = cursor.fetchall()

        rows: List[Dict[str, Any]] = [
            {col: _to_json_primitive(val) for col, val in zip(columns, row)}
            for row in raw_rows
        ]
        return {
            "sql": clean_sql,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "error": None,
        }

    def _execute_databricks(self, clean_sql: str) -> Dict[str, Any]:
        """Execute read-only SQL via Databricks SQL Statement Execution REST API."""
        host = self.settings.databricks_host.rstrip("/")
        token = self.settings.databricks_token
        http_path = self.settings.databricks_http_path

        if not host or not token or not http_path:
            raise ValueError(
                "DATABRICKS_HOST, DATABRICKS_TOKEN, and DATABRICKS_HTTP_PATH "
                "must be configured when MODE=DATABRICKS."
            )

        warehouse_id = http_path.rstrip("/").split("/")[-1]
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "statement": clean_sql,
            "warehouse_id": warehouse_id,
            "catalog": self.settings.databricks_catalog,
            "schema": self.settings.databricks_schema,
            "wait_timeout": "30s",
            "disposition": "INLINE",
            "format": "JSON_ARRAY",
        }

        with httpx.Client(timeout=45.0) as client:
            resp = client.post(
                f"{host}/api/2.0/sql/statements",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()

            statement_id = data.get("statement_id")
            status_state = data.get("status", {}).get("state")
            poll_attempts = 0
            while status_state in {"PENDING", "RUNNING"} and statement_id and poll_attempts < 15:
                time.sleep(1.0)
                poll_resp = client.get(
                    f"{host}/api/2.0/sql/statements/{statement_id}",
                    headers=headers,
                )
                poll_resp.raise_for_status()
                data = poll_resp.json()
                status_state = data.get("status", {}).get("state")
                poll_attempts += 1

        if status_state != "SUCCEEDED":
            err_msg = data.get("status", {}).get("error", {}).get(
                "message", f"Databricks SQL statement ended with state={status_state}"
            )
            raise RuntimeError(err_msg)

        schema_cols = data.get("manifest", {}).get("schema", {}).get("columns", [])
        columns = [col["name"] for col in schema_cols]
        raw_rows = data.get("result", {}).get("data_array", []) or []

        rows: List[Dict[str, Any]] = [
            {col: _to_json_primitive(val) for col, val in zip(columns, row)}
            for row in raw_rows
        ]
        return {
            "sql": clean_sql,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "error": None,
        }

    def get_schema_prompt(self) -> str:
        """Return Smart Home IoT schema metadata and allowed values for Text-to-SQL."""
        view_name = self.settings.governed_view_name
        return f"""
Governed Read-Only View: `{view_name}`
(NEVER query `raw_iot_telemetry` directly and NEVER request masked PII columns `wifi_psk_hash` or `homeowner_email`; ALWAYS query `{view_name}`.)

Columns:
- event_id (BIGINT): Unique telemetry event ID (1..10000)
- device_id (VARCHAR): Smart home device serial ID (e.g., 'THRM-1042', 'LOCK-1201', 'PLUG-1310')
- device_type (VARCHAR): One of 'SMART_THERMOSTAT', 'SMART_LOCK', 'SMART_PLUG', 'AIR_QUALITY_SENSOR', 'SECURITY_CAMERA', 'ZIGBEE_HUB'
- room_name (VARCHAR): One of 'Living Room', 'Front Door', 'Back Door', 'Kitchen', 'Master Bedroom', 'Utility Closet', 'Garage', 'Hallway'
- firmware_version (VARCHAR): One of 'v2.1.4', 'v2.1.5', 'v2.2.0-rc1' (note: 'v2.2.0-rc1' is the canary release with a known regression)
- customer_id (VARCHAR): Managed smart-home community / subscriber ID ('CUST-101' through 'CUST-110')
- customer_name (VARCHAR): Community name (e.g., 'Skyline Smart Apartments', 'GreenValley Solar Homes', 'Oakridge Senior Living')
- home_region (VARCHAR): One of 'NA-East', 'NA-West', 'EMEA-Central', 'APAC-South'
- recorded_at (TIMESTAMP): Telemetry timestamp (UTC)
- ambient_temp_c (DOUBLE): Indoor temperature in Celsius (~18-26 normal; <6 or >34 on SMART_THERMOSTAT is HVAC fault; <-30 or >85 is DQ anomaly)
- humidity_pct (DOUBLE): Relative humidity percentage (15..92)
- battery_pct (DOUBLE): Battery percentage for battery-powered devices (NULL for mains-powered plugs/cameras/hubs; <=15 is critical; <0 or >100 is DQ anomaly)
- power_watts (DOUBLE): Instantaneous power draw in Watts (>2200 is power overload; NULL on mains devices is DQ anomaly)
- estimated_daily_kwh (DOUBLE): Projected daily energy usage in kWh
- rssi_dbm (BIGINT): Wireless RSSI signal strength in dBm (<-82 indicates mesh signal drop)
- latency_ms (BIGINT): Device command-to-ack latency in ms (>1500 on v2.2.0-rc1 indicates firmware regression)
- packet_loss_pct (DOUBLE): Wireless packet loss percentage (>15% indicates mesh drop)
- reboot_count (BIGINT): Watchdog reboot count (>=3 on v2.2.0-rc1 indicates firmware regression)
- connectivity_score (DOUBLE): Composite link quality score (0..100)
- data_source (VARCHAR): Provenance tag (e.g., 'hf:hoangbang/smart-home-energy-prediction' or 'synthetic-offline-fallback')
- anomaly_code (VARCHAR): One of:
    'NONE', 'ERR_FIRMWARE_REGRESSION', 'ERR_POWER_OVERLOAD', 'ERR_THERMAL_HVAC_FAULT',
    'ERR_BATTERY_CRITICAL', 'ERR_MESH_SIGNAL_DROP',
    'DQ_IMPOSSIBLE_BATTERY', 'DQ_SENSOR_SPIKE_TEMP', 'DQ_MISSING_POWER'
- anomaly_category (VARCHAR): 'NORMAL', 'FIRMWARE_INCIDENT', 'DEVICE_FAILURE', or 'DATA_QUALITY_ANOMALY'
- health_status (VARCHAR): 'HEALTHY', 'CRITICAL', 'WARNING', or 'DATA_QUALITY_ALERT'
""".strip()
