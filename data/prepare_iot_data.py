"""Prepare local DuckDB IoT telemetry database and governed read-only view.

Loads the AI4I 2020 Predictive Maintenance dataset via Hugging Face `datasets`
(with a deterministic statistical fallback when offline), enriches records with
enterprise customer/plant metadata and realistic data quality anomalies, stores
them in `raw_iot_telemetry`, and exposes the governed view
`v_customer_iot_health`.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import duckdb
import numpy as np
import pandas as pd

# Allow standalone execution from repo root or data/
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import get_settings

logger = logging.getLogger(__name__)

CUSTOMERS = [
    ("CUST-101", "Apex Precision Manufacturing", "NA-East"),
    ("CUST-102", "Vanguard Aerospace Components", "NA-East"),
    ("CUST-103", "RheinWerk Industrial GmbH", "EMEA-Central"),
    ("CUST-104", "Helios Heavy Robotics", "EMEA-Central"),
    ("CUST-105", "Pacific Turbine Dynamics", "APAC-South"),
    ("CUST-106", "Kurogane Micro-Machining", "APAC-West"),
    ("CUST-107", "Summit Automotive Tooling", "NA-East"),
    ("CUST-108", "Nordic Wind Drives", "EMEA-Central"),
    ("CUST-109", "Surya Semiconductor Fab", "APAC-South"),
    ("CUST-110", "Meridian Defense Systems", "APAC-West"),
]

HF_CANDIDATE_DATASETS = [
    "aisquared/ai4i-2020-predictive-maintenance",
    "stephanie-s/ai4i-2020-predictive-maintenance",
]


def _normalize_hf_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize Hugging Face AI4I 2020 column names to snake_case."""
    col_map = {}
    for col in df.columns:
        clean = (
            col.strip()
            .lower()
            .replace("[k]", "")
            .replace("[rpm]", "")
            .replace("[nm]", "")
            .replace("[min]", "")
            .replace(" ", "_")
        )
        while "__" in clean:
            clean = clean.replace("__", "_")
        clean = clean.strip("_")
        col_map[col] = clean

    df = df.rename(columns=col_map)
    rename_aliases = {
        "product_id": "product_id",
        "type": "machine_type",
        "air_temperature": "air_temp_k",
        "air_temperature_k": "air_temp_k",
        "process_temperature": "process_temp_k",
        "process_temperature_k": "process_temp_k",
        "rotational_speed": "rotational_speed_rpm",
        "rotational_speed_rpm": "rotational_speed_rpm",
        "torque": "torque_nm",
        "torque_nm": "torque_nm",
        "tool_wear": "tool_wear_min",
        "tool_wear_min": "tool_wear_min",
        "machine_failure": "machine_failure",
        "twf": "twf",
        "hdf": "hdf",
        "pwf": "pwf",
        "osf": "osf",
        "rnf": "rnf",
    }
    df = df.rename(columns={k: v for k, v in rename_aliases.items() if k in df.columns})
    if "udi" not in df.columns:
        df["udi"] = np.arange(1, len(df) + 1)
    required = [
        "udi",
        "product_id",
        "machine_type",
        "air_temp_k",
        "process_temp_k",
        "rotational_speed_rpm",
        "torque_nm",
        "tool_wear_min",
        "machine_failure",
        "twf",
        "hdf",
        "pwf",
        "osf",
        "rnf",
    ]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"HF dataset missing expected columns: {missing}")
    return df[required].copy()


def _load_ai4i_from_huggingface() -> Optional[pd.DataFrame]:
    """Attempt to load AI4I 2020 dataset from Hugging Face Hub."""
    try:
        from datasets import load_dataset
    except ImportError:
        logger.warning("Hugging Face `datasets` library not installed; using fallback.")
        return None

    for dataset_name in HF_CANDIDATE_DATASETS:
        try:
            ds = load_dataset(dataset_name, split="train")
            df = ds.to_pandas()
            normalized = _normalize_hf_dataframe(df)
            logger.info("Loaded %d rows from Hugging Face dataset '%s'.", len(normalized), dataset_name)
            return normalized
        except Exception as exc:
            logger.debug("Could not load HF dataset '%s': %s", dataset_name, exc)
    return None


def _generate_ai4i_synthetic(num_rows: int = 10000, seed: int = 42) -> pd.DataFrame:
    """Deterministic generator matching the AI4I 2020 Predictive Maintenance distributions."""
    rng = np.random.default_rng(seed)

    udi = np.arange(1, num_rows + 1, dtype=np.int64)
    machine_types = rng.choice(["L", "M", "H"], size=num_rows, p=[0.60, 0.30, 0.10])
    product_ids = np.array(
        [f"{t}{10000 + idx}" for idx, t in enumerate(machine_types)], dtype=object
    )

    air_temp_k = np.round(rng.normal(loc=300.0, scale=2.0, size=num_rows), 1)
    process_temp_k = np.round(air_temp_k + rng.normal(loc=10.0, scale=1.0, size=num_rows), 1)
    rotational_speed_rpm = np.clip(
        np.round(rng.normal(loc=1538.0, scale=179.0, size=num_rows)).astype(int),
        1168,
        2886,
    )
    torque_nm = np.clip(np.round(rng.normal(loc=40.0, scale=9.9, size=num_rows), 1), 3.8, 76.6)
    tool_wear_min = rng.integers(0, 254, size=num_rows)

    # Physical failure rules matching AI4I 2020 specification
    twf = (tool_wear_min >= 240).astype(int)
    hdf = (((process_temp_k - air_temp_k) < 8.6) & (rotational_speed_rpm < 1380)).astype(int)

    power_w = torque_nm * (rotational_speed_rpm * 2.0 * np.pi / 60.0)
    pwf = ((power_w < 3500.0) | (power_w > 9000.0)).astype(int)

    overstrain_limits = np.where(
        machine_types == "L",
        11000.0,
        np.where(machine_types == "M", 12000.0, 13000.0),
    )
    osf = ((tool_wear_min * torque_nm) > overstrain_limits).astype(int)
    rnf = (rng.random(size=num_rows) < 0.002).astype(int)

    machine_failure = ((twf | hdf | pwf | osf | rnf) > 0).astype(int)

    return pd.DataFrame(
        {
            "udi": udi,
            "product_id": product_ids,
            "machine_type": machine_types,
            "air_temp_k": air_temp_k,
            "process_temp_k": process_temp_k,
            "rotational_speed_rpm": rotational_speed_rpm,
            "torque_nm": torque_nm,
            "tool_wear_min": tool_wear_min,
            "machine_failure": machine_failure,
            "twf": twf,
            "hdf": hdf,
            "pwf": pwf,
            "osf": osf,
            "rnf": rnf,
        }
    )


def enrich_telemetry(df: pd.DataFrame, seed: int = 42) -> pd.DataFrame:
    """Enrich AI4I dataset with customer IDs, timestamps, secrets, and DQ anomalies."""
    rng = np.random.default_rng(seed)
    n = len(df)
    df = df.copy()

    # Assign customers with realistic skew (Tier-1 accounts have higher telemetry volume)
    weights = np.array([0.16, 0.14, 0.12, 0.11, 0.10, 0.09, 0.08, 0.08, 0.06, 0.06])
    cust_indices = rng.choice(len(CUSTOMERS), size=n, p=weights)
    df["customer_id"] = [CUSTOMERS[i][0] for i in cust_indices]
    df["customer_name"] = [CUSTOMERS[i][1] for i in cust_indices]
    df["plant_region"] = [CUSTOMERS[i][2] for i in cust_indices]

    # Spread timestamps over the last 14 days anchored deterministically for reproducibility
    anchor = datetime(2026, 11, 21, 12, 0, 0, tzinfo=timezone.utc)
    offsets_minutes = rng.integers(0, 14 * 24 * 60, size=n)
    df["recorded_at"] = [
        (anchor - timedelta(minutes=int(m))).replace(tzinfo=None) for m in offsets_minutes
    ]

    # Sensitive token intentionally excluded from the governed view v_customer_iot_health
    df["internal_device_secret"] = [
        hashlib.sha256(f"{pid}:{uid}:secret".encode("utf-8")).hexdigest()[:24]
        for pid, uid in zip(df["product_id"], df["udi"])
    ]

    # Inject ~1.5% realistic Data Quality (DQ) anomalies on non-mechanical-failure rows
    healthy_indices = df.index[df["machine_failure"] == 0].to_numpy()
    dq_count = min(max(int(n * 0.015), 30), len(healthy_indices))
    dq_indices = rng.choice(healthy_indices, size=dq_count, replace=False)

    third = dq_count // 3
    neg_rpm_idx = dq_indices[:third]
    drift_temp_idx = dq_indices[third : 2 * third]
    null_torque_idx = dq_indices[2 * third :]

    df.loc[neg_rpm_idx, "rotational_speed_rpm"] = rng.choice([-150, -45, 0], size=len(neg_rpm_idx))
    df.loc[drift_temp_idx, "air_temp_k"] = np.round(
        rng.uniform(180.0, 220.0, size=len(drift_temp_idx)), 1
    )
    df.loc[drift_temp_idx, "process_temp_k"] = np.round(
        rng.uniform(365.0, 410.0, size=len(drift_temp_idx)), 1
    )
    df.loc[null_torque_idx, "torque_nm"] = np.nan

    # Enforce clean column types
    df["udi"] = df["udi"].astype("int64")
    df["rotational_speed_rpm"] = df["rotational_speed_rpm"].astype("int64")
    df["tool_wear_min"] = df["tool_wear_min"].astype("int64")
    for flag in ("machine_failure", "twf", "hdf", "pwf", "osf", "rnf"):
        df[flag] = df[flag].astype("int64")

    return df


GOVERNED_VIEW_SQL = """
CREATE OR REPLACE VIEW v_customer_iot_health AS
WITH classified AS (
    SELECT
        udi,
        product_id,
        machine_type,
        customer_id,
        customer_name,
        plant_region,
        recorded_at,
        air_temp_k,
        process_temp_k,
        ROUND(process_temp_k - air_temp_k, 2) AS temp_delta_k,
        rotational_speed_rpm,
        torque_nm,
        tool_wear_min,
        ROUND(COALESCE(torque_nm, 0.0) * rotational_speed_rpm * 2.0 * 3.14159265 / 60.0, 2) AS estimated_power_w,
        ROUND(COALESCE(torque_nm, 0.0) * tool_wear_min, 2) AS strain_index,
        machine_failure,
        twf,
        hdf,
        pwf,
        osf,
        rnf,
        CASE
            WHEN rotational_speed_rpm <= 0 THEN 'DQ_NEGATIVE_RPM'
            WHEN air_temp_k < 250.0 OR process_temp_k > 350.0 THEN 'DQ_SENSOR_DRIFT_TEMP'
            WHEN torque_nm IS NULL THEN 'DQ_MISSING_TORQUE'
            WHEN hdf = 1 THEN 'ERR_THERMAL_RUNAWAY'
            WHEN pwf = 1 THEN 'ERR_POWER_SURGE'
            WHEN osf = 1 THEN 'ERR_OVERSTRAIN_LIMIT'
            WHEN twf = 1 THEN 'ERR_TOOL_DEGRADATION'
            WHEN rnf = 1 THEN 'ERR_RANDOM_FAULT'
            ELSE 'NONE'
        END AS anomaly_code
    FROM raw_iot_telemetry
)
SELECT
    *,
    CASE
        WHEN anomaly_code LIKE 'DQ_%' THEN 'DATA_QUALITY_ANOMALY'
        WHEN anomaly_code LIKE 'ERR_%' THEN 'MECHANICAL_FAILURE'
        ELSE 'NORMAL'
    END AS anomaly_category,
    CASE
        WHEN anomaly_code LIKE 'DQ_%' THEN 'DATA_QUALITY_ALERT'
        WHEN anomaly_code IN ('ERR_THERMAL_RUNAWAY', 'ERR_POWER_SURGE', 'ERR_OVERSTRAIN_LIMIT') THEN 'CRITICAL'
        WHEN anomaly_code IN ('ERR_TOOL_DEGRADATION', 'ERR_RANDOM_FAULT') THEN 'WARNING'
        ELSE 'HEALTHY'
    END AS health_status
FROM classified;
"""


def prepare_database(
    db_path: Optional[Path] = None,
    force: bool = False,
    prefer_hf: bool = True,
) -> Path:
    """Create or refresh the DuckDB database with raw table and governed view."""
    settings = get_settings()
    target_path = Path(db_path) if db_path is not None else settings.duckdb_path
    target_path.parent.mkdir(parents=True, exist_ok=True)

    if target_path.exists() and not force:
        with duckdb.connect(str(target_path), read_only=True) as conn:
            tables = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
            if {"raw_iot_telemetry", "v_customer_iot_health"}.issubset(tables):
                return target_path

    raw_df = _load_ai4i_from_huggingface() if prefer_hf else None
    if raw_df is None:
        raw_df = _generate_ai4i_synthetic(num_rows=10000, seed=42)

    enriched_df = enrich_telemetry(raw_df, seed=42)

    with duckdb.connect(str(target_path)) as conn:
        conn.register("enriched_df_view", enriched_df)
        conn.execute(
            "CREATE OR REPLACE TABLE raw_iot_telemetry AS SELECT * FROM enriched_df_view"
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

    logger.info("Prepared DuckDB at %s (%d rows).", target_path, total_rows)
    for code, count in anomalies:
        logger.info("  - %s: %d rows", code, count)

    return target_path


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = argparse.ArgumentParser(
        description="Prepare local DuckDB IoT database and governed view."
    )
    parser.add_argument("--force", action="store_true", help="Rebuild database even if present.")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Skip Hugging Face download and use deterministic synthetic generator.",
    )
    args = parser.parse_args()

    db_file = prepare_database(force=args.force, prefer_hf=not args.offline)
    with duckdb.connect(str(db_file), read_only=True) as conn:
        summary = conn.execute(
            """
            SELECT health_status, COUNT(*) AS total
            FROM v_customer_iot_health
            GROUP BY health_status
            ORDER BY total DESC
            """
        ).fetchall()
    print(f"Database ready: {db_file}")
    for status, total in summary:
        print(f"  {status}: {total}")


if __name__ == "__main__":
    main()
