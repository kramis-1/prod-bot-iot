"""Prepare local DuckDB Smart Home IoT fleet database and governed read-only view.

Loads real Smart Home Zigbee wireless sensor network telemetry from Hugging Face
(`hoangbang/smart-home-energy-prediction` — UCI Appliances Energy Prediction:
room-by-room temperatures `T1..T9`, humidities `RH_1..RH_9`, `Appliances` & `lights`
power draw), with automatic HF Parquet fallback and deterministic offline fallback.

Enriches 10,000 real telemetry records with managed Smart Home community metadata
(`CUST-101` to `CUST-110`), 6 device categories, an active OTA firmware
`v2.2.0-rc1` regression cohort, physical device failures, telemetry data quality
anomalies, and masked PII (`wifi_psk_hash`, `homeowner_email`).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Tuple

import duckdb
import httpx
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import get_settings

logger = logging.getLogger(__name__)

HF_DATASET_ID = "hoangbang/smart-home-energy-prediction"
HF_PARQUET_API_URL = (
    f"https://huggingface.co/api/datasets/{HF_DATASET_ID}/parquet/default/train"
)

CUSTOMERS = [
    ("CUST-101", "Skyline Smart Apartments", "NA-East"),
    ("CUST-102", "GreenValley Solar Homes", "NA-East"),
    ("CUST-103", "Oakridge Senior Living", "NA-West"),
    ("CUST-104", "MetroLoft Connected Condos", "EMEA-Central"),
    ("CUST-105", "HarborView Smart Villas", "APAC-South"),
    ("CUST-106", "Alpine Eco Residences", "EMEA-Central"),
    ("CUST-107", "Suncrest Smart Townhomes", "NA-West"),
    ("CUST-108", "Bayside Tech Estates", "APAC-South"),
    ("CUST-109", "MapleWood Family Homes", "NA-East"),
    ("CUST-110", "Nordic Smart Living", "EMEA-Central"),
]

DEVICE_SPECS = [
    # (device_type, id_prefix, weight, battery_powered, rooms, base_power_w)
    ("SMART_THERMOSTAT", "THRM", 0.24, True, ["Living Room", "Master Bedroom", "Hallway"], 180.0),
    ("SMART_LOCK", "LOCK", 0.20, True, ["Front Door", "Back Door", "Garage"], 1.5),
    ("SMART_PLUG", "PLUG", 0.20, False, ["Kitchen", "Living Room", "Utility Closet", "Garage"], 420.0),
    ("AIR_QUALITY_SENSOR", "AQSN", 0.14, True, ["Master Bedroom", "Living Room", "Kitchen"], 0.8),
    ("SECURITY_CAMERA", "CAMR", 0.12, False, ["Front Door", "Garage", "Back Door"], 11.0),
    ("ZIGBEE_HUB", "ZHUB", 0.10, False, ["Hallway", "Utility Closet", "Living Room"], 6.5),
]

# Maps each Smart Home room to its real Zigbee sensor pair in the UCI Smart Home dataset
ROOM_TO_UCI_SENSOR = {
    "Kitchen": ("T1", "RH_1"),
    "Living Room": ("T2", "RH_2"),
    "Utility Closet": ("T3", "RH_3"),
    "Hallway": ("T4", "RH_4"),
    "Master Bedroom": ("T8", "RH_8"),
    "Front Door": ("T6", "RH_6"),
    "Back Door": ("T5", "RH_5"),
    "Garage": ("T7", "RH_7"),
}


def _load_smart_home_from_huggingface(num_rows: int = 10000) -> Optional[pd.DataFrame]:
    """Load `hoangbang/smart-home-energy-prediction` via `datasets` or HF Parquet API."""
    # Tier 1: Standard Hugging Face `datasets` library
    try:
        from datasets import load_dataset

        ds = load_dataset(HF_DATASET_ID, split="train")
        df = ds.to_pandas()
        if len(df) > 0:
            logger.info("Loaded %d rows from Hugging Face `datasets` (%s).", len(df), HF_DATASET_ID)
            return df.iloc[:num_rows].reset_index(drop=True)
    except Exception as exc:
        logger.debug("HF `datasets` loader unavailable (%s); trying HF Parquet API.", exc)

    # Tier 2: Direct official Hugging Face Parquet API (works regardless of huggingface-hub pin)
    try:
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            meta_resp = client.get(HF_PARQUET_API_URL)
            meta_resp.raise_for_status()
            parquet_urls = meta_resp.json()
            if isinstance(parquet_urls, list) and parquet_urls:
                pq_resp = client.get(parquet_urls[0])
                pq_resp.raise_for_status()
                df = pd.read_parquet(io.BytesIO(pq_resp.content))
                if len(df) > 0:
                    logger.info(
                        "Loaded %d rows from Hugging Face Parquet API (%s).",
                        len(df),
                        HF_DATASET_ID,
                    )
                    return df.iloc[:num_rows].reset_index(drop=True)
    except Exception as exc:
        logger.warning("Could not fetch Hugging Face dataset '%s' (%s); using offline fallback.", HF_DATASET_ID, exc)

    return None


def generate_smart_home_telemetry(
    num_rows: int = 10000,
    seed: int = 42,
    prefer_hf: bool = True,
) -> Tuple[pd.DataFrame, str]:
    """Build 10,000 Smart Home IoT fleet rows anchored on real HF telemetry when online."""
    rng = np.random.default_rng(seed)
    hf_df = _load_smart_home_from_huggingface(num_rows=num_rows) if prefer_hf else None

    if hf_df is not None and len(hf_df) >= 1000:
        data_source = f"hf:{HF_DATASET_ID}"
        # Sample/cycle to exact num_rows deterministically if HF split has fewer rows
        if len(hf_df) < num_rows:
            sample_idx = rng.integers(0, len(hf_df), size=num_rows)
            hf_df = hf_df.iloc[sample_idx].reset_index(drop=True)
        else:
            hf_df = hf_df.iloc[:num_rows].reset_index(drop=True)
    else:
        data_source = "synthetic-offline-fallback"
        hf_df = None

    event_ids = np.arange(1, num_rows + 1, dtype=np.int64)

    # Assign subscribers with higher volume on Tier-1 managed communities (CUST-101..104)
    cust_weights = np.array([0.16, 0.14, 0.13, 0.11, 0.10, 0.09, 0.08, 0.07, 0.06, 0.06])
    cust_idx = rng.choice(len(CUSTOMERS), size=num_rows, p=cust_weights)
    customer_id = np.array([CUSTOMERS[i][0] for i in cust_idx], dtype=object)
    customer_name = np.array([CUSTOMERS[i][1] for i in cust_idx], dtype=object)
    home_region = np.array([CUSTOMERS[i][2] for i in cust_idx], dtype=object)

    # Assign device types, IDs, and rooms
    dev_weights = np.array([d[2] for d in DEVICE_SPECS])
    dev_idx = rng.choice(len(DEVICE_SPECS), size=num_rows, p=dev_weights)
    device_type = np.array([DEVICE_SPECS[i][0] for i in dev_idx], dtype=object)
    device_id = np.array(
        [f"{DEVICE_SPECS[i][1]}-{1000 + int(rng.integers(0, 600))}" for i in dev_idx],
        dtype=object,
    )
    room_name = np.array(
        [DEVICE_SPECS[i][4][int(rng.integers(0, len(DEVICE_SPECS[i][4])))] for i in dev_idx],
        dtype=object,
    )

    # Assign firmware versions: concentrate v2.2.0-rc1 canary cohort in CUST-101, CUST-102, NA-East
    firmware_version = np.empty(num_rows, dtype=object)
    for i in range(num_rows):
        if customer_id[i] in {"CUST-101", "CUST-102"}:
            firmware_version[i] = rng.choice(
                ["v2.1.4", "v2.1.5", "v2.2.0-rc1"], p=[0.20, 0.45, 0.35]
            )
        elif home_region[i] == "NA-East":
            firmware_version[i] = rng.choice(
                ["v2.1.4", "v2.1.5", "v2.2.0-rc1"], p=[0.25, 0.55, 0.20]
            )
        else:
            firmware_version[i] = rng.choice(
                ["v2.1.4", "v2.1.5", "v2.2.0-rc1"], p=[0.30, 0.65, 0.05]
            )

    # Timestamps over the last 14 days
    anchor = datetime(2026, 11, 24, 12, 0, 0, tzinfo=timezone.utc)
    offsets_minutes = rng.integers(0, 14 * 24 * 60, size=num_rows)
    recorded_at = [
        (anchor - timedelta(minutes=int(m))).replace(tzinfo=None) for m in offsets_minutes
    ]

    # Baseline ambient_temp_c, humidity_pct, and power_watts anchored on REAL HF UCI Zigbee readings
    ambient_temp_c = np.zeros(num_rows, dtype=float)
    humidity_pct = np.zeros(num_rows, dtype=float)
    battery_pct = np.full(num_rows, np.nan, dtype=float)
    power_watts = np.zeros(num_rows, dtype=float)

    if hf_df is not None:
        appliances_wh = hf_df["Appliances"].to_numpy(dtype=float)
        lights_wh = hf_df["lights"].to_numpy(dtype=float)
        # Convert 10-minute energy (Wh) to average instantaneous Watts (* 6)
        real_home_watts = np.clip((appliances_wh + lights_wh) * 6.0, 20.0, 1950.0)

        sensor_cols = {
            room: (hf_df[t_col].to_numpy(dtype=float), hf_df[rh_col].to_numpy(dtype=float))
            for room, (t_col, rh_col) in ROOM_TO_UCI_SENSOR.items()
            if t_col in hf_df.columns and rh_col in hf_df.columns
        }
        fallback_t = hf_df["T1"].to_numpy(dtype=float)
        fallback_rh = hf_df["RH_1"].to_numpy(dtype=float)

        for i, d_i in enumerate(dev_idx):
            room = room_name[i]
            t_arr, rh_arr = sensor_cols.get(room, (fallback_t, fallback_rh))
            ambient_temp_c[i] = round(float(np.clip(t_arr[i], 8.0, 32.0)), 1)
            humidity_pct[i] = round(float(np.clip(rh_arr[i], 15.0, 92.0)), 1)

            is_batt = DEVICE_SPECS[d_i][3]
            base_w = DEVICE_SPECS[d_i][5]
            if is_batt:
                battery_pct[i] = float(np.clip(np.round(rng.normal(loc=74.0, scale=18.0)), 18, 100))
            if device_type[i] == "SMART_PLUG":
                power_watts[i] = round(float(real_home_watts[i]), 1)
            elif device_type[i] == "SMART_THERMOSTAT":
                power_watts[i] = round(float(np.clip(real_home_watts[i] * 0.45, 40.0, 1400.0)), 1)
            else:
                power_watts[i] = float(
                    np.clip(np.round(rng.normal(loc=base_w, scale=max(base_w * 0.25, 0.4)), 1), 0.2, 50.0)
                )
    else:
        ambient_temp_c = np.round(rng.normal(loc=22.0, scale=2.4, size=num_rows), 1)
        humidity_pct = np.clip(np.round(rng.normal(loc=46.0, scale=8.5, size=num_rows), 1), 15.0, 92.0)
        for i, d_i in enumerate(dev_idx):
            is_batt = DEVICE_SPECS[d_i][3]
            base_w = DEVICE_SPECS[d_i][5]
            if is_batt:
                battery_pct[i] = float(np.clip(np.round(rng.normal(loc=74.0, scale=18.0)), 18, 100))
            power_watts[i] = float(
                np.clip(np.round(rng.normal(loc=base_w, scale=max(base_w * 0.28, 0.5)), 1), 0.2, 1850.0)
            )

    rssi_dbm = np.clip(np.round(rng.normal(loc=-61.0, scale=7.5, size=num_rows)).astype(int), -95, -35)
    latency_ms = np.clip(np.round(rng.normal(loc=115.0, scale=45.0, size=num_rows)).astype(int), 18, 900)
    packet_loss_pct = np.clip(np.round(rng.exponential(scale=1.6, size=num_rows), 2), 0.0, 12.0)
    reboot_count = rng.choice([0, 1], size=num_rows, p=[0.96, 0.04]).astype(np.int64)

    # --- Inject Realistic Smart Home Fleet Incident Scenarios ---

    # 1. OTA Firmware v2.2.0-rc1 Regression Incident (~24% of canary fleet exhibits latency/reboot bug)
    rc1_indices = np.where(firmware_version == "v2.2.0-rc1")[0]
    fw_bug_count = int(len(rc1_indices) * 0.24)
    fw_bug_idx = rng.choice(rc1_indices, size=fw_bug_count, replace=False)
    latency_ms[fw_bug_idx] = rng.integers(1650, 4800, size=fw_bug_count)
    reboot_count[fw_bug_idx] = rng.integers(3, 9, size=fw_bug_count)

    # 2. Smart Plug Power Overloads (> 2200 W breaker hazard)
    plug_indices = np.where((device_type == "SMART_PLUG") & (~np.isin(np.arange(num_rows), fw_bug_idx)))[0]
    overload_idx = rng.choice(plug_indices, size=min(165, len(plug_indices)), replace=False)
    power_watts[overload_idx] = np.round(rng.uniform(2250.0, 3650.0, size=len(overload_idx)), 1)

    # 3. Smart Thermostat HVAC Thermal Faults (> 34 C or < 6 C)
    thrm_indices = np.where((device_type == "SMART_THERMOSTAT") & (~np.isin(np.arange(num_rows), fw_bug_idx)))[0]
    hvac_idx = rng.choice(thrm_indices, size=min(140, len(thrm_indices)), replace=False)
    half_hvac = len(hvac_idx) // 2
    ambient_temp_c[hvac_idx[:half_hvac]] = np.round(rng.uniform(34.5, 43.0, size=half_hvac), 1)
    ambient_temp_c[hvac_idx[half_hvac:]] = np.round(rng.uniform(0.5, 5.5, size=len(hvac_idx) - half_hvac), 1)

    # 4. Critical Low Battery on Battery-Powered Devices (especially SMART_LOCK lockout risk)
    batt_indices = np.where((~np.isnan(battery_pct)) & (~np.isin(np.arange(num_rows), fw_bug_idx)))[0]
    low_batt_idx = rng.choice(batt_indices, size=min(290, len(batt_indices)), replace=False)
    battery_pct[low_batt_idx] = rng.integers(2, 16, size=len(low_batt_idx)).astype(float)

    # 5. Zigbee / Wi-Fi Mesh Signal Drop (rssi < -82 dBm or packet_loss > 15%)
    used_mask = np.isin(
        np.arange(num_rows),
        np.concatenate([fw_bug_idx, overload_idx, hvac_idx, low_batt_idx]),
    )
    healthy_pool = np.where(~used_mask)[0]
    mesh_idx = rng.choice(healthy_pool, size=min(260, len(healthy_pool)), replace=False)
    rssi_dbm[mesh_idx] = rng.integers(-96, -82, size=len(mesh_idx))
    packet_loss_pct[mesh_idx] = np.round(rng.uniform(16.0, 42.0, size=len(mesh_idx)), 2)

    # 6. Inject ~1.5% Data Quality Anomalies (DQ_*) on remaining healthy rows
    dq_pool = np.setdiff1d(healthy_pool, mesh_idx)
    dq_count = min(150, len(dq_pool))
    dq_indices = rng.choice(dq_pool, size=dq_count, replace=False)
    third = dq_count // 3

    dq_batt_idx = dq_indices[:third]
    battery_pct[dq_batt_idx] = rng.choice([-12.0, -5.0, 128.0, 255.0], size=len(dq_batt_idx))

    dq_temp_idx = dq_indices[third : 2 * third]
    ambient_temp_c[dq_temp_idx] = rng.choice([-45.0, 98.6, 112.4, 140.0], size=len(dq_temp_idx))

    mains_dq_candidates = dq_pool[
        np.isin(device_type[dq_pool], ["SMART_PLUG", "SMART_THERMOSTAT", "ZIGBEE_HUB"])
        & (~np.isin(dq_pool, dq_indices[: 2 * third]))
    ]
    dq_power_idx = rng.choice(mains_dq_candidates, size=min(third, len(mains_dq_candidates)), replace=False)
    power_watts[dq_power_idx] = np.nan

    # Sensitive PII & device secrets (intentionally excluded from v_customer_iot_health)
    wifi_psk_hash = [
        hashlib.sha256(f"{did}:{eid}:psk".encode("utf-8")).hexdigest()[:24]
        for did, eid in zip(device_id, event_ids)
    ]
    homeowner_email = [
        f"resident.{int(eid % 500):03d}@{cid.lower()}.smarthome.example"
        for cid, eid in zip(customer_id, event_ids)
    ]

    df = pd.DataFrame(
        {
            "event_id": event_ids,
            "device_id": device_id,
            "device_type": device_type,
            "room_name": room_name,
            "firmware_version": firmware_version,
            "customer_id": customer_id,
            "customer_name": customer_name,
            "home_region": home_region,
            "recorded_at": recorded_at,
            "ambient_temp_c": ambient_temp_c,
            "humidity_pct": humidity_pct,
            "battery_pct": battery_pct,
            "power_watts": power_watts,
            "rssi_dbm": rssi_dbm.astype("int64"),
            "latency_ms": latency_ms.astype("int64"),
            "packet_loss_pct": packet_loss_pct,
            "reboot_count": reboot_count,
            "data_source": data_source,
            "wifi_psk_hash": wifi_psk_hash,
            "homeowner_email": homeowner_email,
        }
    )
    return df, data_source


GOVERNED_VIEW_SQL = """
CREATE OR REPLACE VIEW v_customer_iot_health AS
WITH classified AS (
    SELECT
        event_id,
        device_id,
        device_type,
        room_name,
        firmware_version,
        customer_id,
        customer_name,
        home_region,
        recorded_at,
        ambient_temp_c,
        humidity_pct,
        battery_pct,
        power_watts,
        ROUND(COALESCE(power_watts, 0.0) * 24.0 / 1000.0, 3) AS estimated_daily_kwh,
        rssi_dbm,
        latency_ms,
        packet_loss_pct,
        reboot_count,
        GREATEST(
            0.0,
            LEAST(
                100.0,
                ROUND(100.0 + (rssi_dbm + 50.0) * 1.2 - packet_loss_pct * 2.0, 1)
            )
        ) AS connectivity_score,
        data_source,
        CASE
            WHEN battery_pct IS NOT NULL AND (battery_pct < 0 OR battery_pct > 100) THEN 'DQ_IMPOSSIBLE_BATTERY'
            WHEN ambient_temp_c < -30.0 OR ambient_temp_c > 85.0 THEN 'DQ_SENSOR_SPIKE_TEMP'
            WHEN device_type IN ('SMART_PLUG', 'SMART_THERMOSTAT', 'ZIGBEE_HUB') AND power_watts IS NULL THEN 'DQ_MISSING_POWER'
            WHEN firmware_version = 'v2.2.0-rc1' AND (latency_ms > 1500 OR reboot_count >= 3) THEN 'ERR_FIRMWARE_REGRESSION'
            WHEN power_watts > 2200.0 THEN 'ERR_POWER_OVERLOAD'
            WHEN device_type = 'SMART_THERMOSTAT' AND (ambient_temp_c > 34.0 OR ambient_temp_c < 6.0) THEN 'ERR_THERMAL_HVAC_FAULT'
            WHEN battery_pct IS NOT NULL AND battery_pct <= 15 THEN 'ERR_BATTERY_CRITICAL'
            WHEN rssi_dbm < -82 OR packet_loss_pct > 15.0 THEN 'ERR_MESH_SIGNAL_DROP'
            ELSE 'NONE'
        END AS anomaly_code
    FROM raw_iot_telemetry
)
SELECT
    *,
    CASE
        WHEN anomaly_code LIKE 'DQ_%' THEN 'DATA_QUALITY_ANOMALY'
        WHEN anomaly_code = 'ERR_FIRMWARE_REGRESSION' THEN 'FIRMWARE_INCIDENT'
        WHEN anomaly_code LIKE 'ERR_%' THEN 'DEVICE_FAILURE'
        ELSE 'NORMAL'
    END AS anomaly_category,
    CASE
        WHEN anomaly_code LIKE 'DQ_%' THEN 'DATA_QUALITY_ALERT'
        WHEN anomaly_code IN ('ERR_FIRMWARE_REGRESSION', 'ERR_POWER_OVERLOAD', 'ERR_THERMAL_HVAC_FAULT') THEN 'CRITICAL'
        WHEN anomaly_code = 'ERR_BATTERY_CRITICAL' AND device_type = 'SMART_LOCK' THEN 'CRITICAL'
        WHEN anomaly_code IN ('ERR_BATTERY_CRITICAL', 'ERR_MESH_SIGNAL_DROP') THEN 'WARNING'
        ELSE 'HEALTHY'
    END AS health_status
FROM classified;
"""


def prepare_database(
    db_path: Optional[Path] = None,
    force: bool = False,
    prefer_hf: bool = True,
) -> Path:
    """Create or refresh the DuckDB Smart Home IoT database and governed view."""
    settings = get_settings()
    target_path = Path(db_path) if db_path is not None else settings.duckdb_path
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if target_path.exists() and not force:
        with duckdb.connect(str(target_path), read_only=True) as conn:
            tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
            if {"raw_iot_telemetry", "v_customer_iot_health"}.issubset(tables):
                cols = {
                    row[0]
                    for row in conn.execute(
                        "DESCRIBE v_customer_iot_health"
                    ).fetchall()
                }
                if {"device_type", "firmware_version", "connectivity_score", "data_source"}.issubset(cols):
                    return target_path

    df, data_source = generate_smart_home_telemetry(
        num_rows=10000, seed=42, prefer_hf=prefer_hf
    )

    with duckdb.connect(str(target_path)) as conn:
        conn.register("smart_home_df_view", df)
        conn.execute(
            "CREATE OR REPLACE TABLE raw_iot_telemetry AS SELECT * FROM smart_home_df_view"
        )
        conn.execute(GOVERNED_VIEW_SQL)
        total_rows = conn.execute(
            "SELECT COUNT(*) FROM v_customer_iot_health"
        ).fetchone()[0]
        anomalies = conn.execute(
            """
            SELECT anomaly_code, COUNT(*) AS cnt
            FROM v_customer_iot_health
            WHERE anomaly_code != 'NONE'
            GROUP BY anomaly_code
            ORDER BY cnt DESC
            """
        ).fetchall()

    logger.info(
        "Prepared Smart Home DuckDB at %s (%d rows, source=%s).",
        target_path,
        total_rows,
        data_source,
    )
    for code, count in anomalies:
        logger.info("  - %s: %d rows", code, count)

    return target_path


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = argparse.ArgumentParser(
        description="Prepare local DuckDB Smart Home IoT database and governed view."
    )
    parser.add_argument("--force", action="store_true", help="Rebuild database even if present.")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Skip Hugging Face download and use deterministic offline Smart Home generator.",
    )
    args = parser.parse_args()

    db_file = prepare_database(force=args.force, prefer_hf=not args.offline)
    with duckdb.connect(str(db_file), read_only=True) as conn:
        source_val = conn.execute(
            "SELECT DISTINCT data_source FROM v_customer_iot_health LIMIT 1"
        ).fetchone()[0]
        summary = conn.execute(
            """
            SELECT health_status, COUNT(*) AS total
            FROM v_customer_iot_health
            GROUP BY health_status
            ORDER BY total DESC
            """
        ).fetchall()
    print(f"Smart Home IoT Database ready: {db_file} (source: {source_val})")
    for status, total in summary:
        print(f"  {status}: {total}")


if __name__ == "__main__":
    main()
