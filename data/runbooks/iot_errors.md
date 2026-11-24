# Production IoT Telemetry & Anomaly Remediation Runbook

This operational runbook governs triage, root-cause diagnosis, and remediation for industrial milling telemetry exposed through the read-only governed view `v_customer_iot_health`.

---

## 1. Overview & Governance (`v_customer_iot_health`)

All production SQL analytics executed by the Teams Bot must read exclusively from `v_customer_iot_health`. Direct access to `raw_iot_telemetry` is blocked by SQL guardrails and Unity Catalog column governance (sensitive device authentication tokens such as `internal_device_secret` are excluded from the view).

### Key Derived Telemetry Metrics
- `temp_delta_k`: `process_temp_k - air_temp_k` (Kelvin). Normal operating spread is typically `8.6 K` to `11.5 K`.
- `estimated_power_w`: Mechanical power `torque_nm * (rotational_speed_rpm * 2 * pi / 60)` in Watts.
- `strain_index`: Cumulative mechanical stress `torque_nm * tool_wear_min` in `min * Nm`.
- `health_status`: Classified into `CRITICAL`, `WARNING`, `DATA_QUALITY_ALERT`, or `HEALTHY`.

---

## 2. Mechanical & Thermal Failure Modes (AI4I 2020 Standard)

### ERR_THERMAL_RUNAWAY (Heat Dissipation Failure - HDF)
- **Trigger Condition:** `process_temp_k - air_temp_k < 8.6 K` while `rotational_speed_rpm < 1380` (heat dissipation stall), or elevated thermal differential `temp_delta_k > 12.0 K`.
- **Severity:** `CRITICAL`
- **Root Causes:**
  1. Clogged coolant nozzles or degraded spindle oil chiller efficiency.
  2. Low rotational airflow at sub-1380 RPM under sustained cutting load.
  3. Ambient enclosure ventilation blockage in high-ambient plant bays.
- **Immediate Triage & Remediation:**
  1. Pause continuous cycle at next safe tool retract waypoint; do not emergency-stop mid-cut unless `process_temp_k > 318 K`.
  2. Inspect coolant pump pressure (`target >= 4.2 bar`) and flush heat exchanger manifold filters.
  3. Verify enclosure exhaust fan speed and ambient HVAC intake before resetting the `HDF` interlock.
- **Preventive Action:** Schedule cooling loop thermal imaging every 500 operating hours.

### ERR_POWER_SURGE (Power Failure - PWF)
- **Trigger Condition:** Mechanical shaft power `estimated_power_w` drops below `3500 W` or exceeds `9000 W` (`torque_nm * rotational_speed_rpm * 2 * pi / 60`).
- **Severity:** `CRITICAL`
- **Root Causes:**
  1. Variable Frequency Drive (VFD) DC-bus voltage sag or phase imbalance.
  2. Sudden hard-spot inclusion in workpiece stock causing torque spike above `65 Nm`.
  3. Slipping drive belt or loose spindle coupling causing under-power readings.
- **Immediate Triage & Remediation:**
  1. Lock out spindle drive and inspect VFD fault register for over-current (`OC`) or under-voltage (`UV`) trips.
  2. Check 3-phase line input balance (tolerance `+/- 2%` across L1/L2/L3) and reset the voltage regulator.
  3. Inspect spindle motor stator winding resistance and mechanical belt tension before restarting at 50% feed override.
- **Preventive Action:** Enable VFD harmonic logging at 100 ms resolution on affected `product_id` lines.

### ERR_TOOL_DEGRADATION (Tool Wear Failure - TWF)
- **Trigger Condition:** `tool_wear_min >= 200` minutes (critical rupture risk at `tool_wear_min >= 240` minutes).
- **Severity:** `WARNING` (escalates to `CRITICAL` if paired with high torque)
- **Root Causes:**
  1. Cutting insert exceeded rated flank wear limit without scheduled turret swap.
  2. Incorrect coolant concentration accelerating abrasive edge chipping.
- **Immediate Triage & Remediation:**
  1. Trigger automated tool-change sequence (`M06`) on the CNC magazine and quarantine the worn tool holder.
  2. Run laser tool-setter probe calibration to verify spindle runout (`< 0.005 mm`).
  3. Inspect the last 3 machined parts for surface chatter or dimensional drift.
- **Preventive Action:** Lower automatic tool-life warning threshold to `185 min` for `H`-grade (High-precision) product runs.

### ERR_OVERSTRAIN_LIMIT (Overstrain Failure - OSF)
- **Trigger Condition:** `strain_index = tool_wear_min * torque_nm` exceeds product-type safety limits (`L`: `11,000 min*Nm`, `M`: `12,000 min*Nm`, `H`: `13,000 min*Nm`).
- **Severity:** `CRITICAL`
- **Root Causes:**
  1. Combining a heavily worn tool (`tool_wear_min > 170`) with deep roughing passes (`torque_nm > 55 Nm`).
  2. Incorrect CNC CAM post-processor feed-rate profile loaded for the material grade.
- **Immediate Triage & Remediation:**
  1. Immediately reduce feed rate by `25%` and execute load shedding to bring `torque_nm` below `45 Nm`.
  2. Replace cutting insert and verify workholding fixture clamping pressure.
  3. Audit CAM program G-code parameters against the `machine_type` (`L`, `M`, `H`) material specification sheet.
- **Preventive Action:** Enforce PLC interlock preventing roughing cycles when `tool_wear_min > 160`.

### ERR_RANDOM_FAULT (Random Failure - RNF)
- **Trigger Condition:** Stochastic controller or sensor interlock trip (`rnf = 1`) not explained by continuous thermal, power, wear, or strain thresholds.
- **Severity:** `WARNING`
- **Root Causes:**
  1. Transient EMI spike on analog I/O wiring or unshielded fieldbus drop.
  2. PLC firmware watchdog micro-reset during telemetry packet burst.
- **Immediate Triage & Remediation:**
  1. Pull last 60 seconds of PLC diagnostic ring-buffer logs and check fieldbus CRC error counters.
  2. Inspect cabinet grounding straps and shield terminations near high-power servo drives.
  3. Clear latch fault only after confirming mechanical axes home cleanly without vibration.

---

## 3. Data Quality & Telemetry Anomalies

### DQ_NEGATIVE_RPM (Corrupted Tachometer Payload)
- **Trigger Condition:** `rotational_speed_rpm <= 0` reported during an active production window.
- **Severity:** `DATA_QUALITY_ALERT`
- **Root Causes:**
  1. Edge gateway signed 16-bit integer Modbus register overflow or inverted quadrature encoder wiring.
  2. Uninitialized tachometer buffer published immediately after gateway reboot.
- **Immediate Triage & Remediation:**
  1. Exclude affected `udi` records from OEE/power KPIs (`estimated_power_w` is unreliable when RPM `<= 0`).
  2. Inspect edge gateway Modbus register mapping (`uint16` vs `int16`) and restart the OPC-UA collector service.
  3. Verify Hall-effect tachometer gap distance (`0.8 mm - 1.2 mm`) on the spindle encoder wheel.

### DQ_SENSOR_DRIFT_TEMP (Unphysical Temperature Reading)
- **Trigger Condition:** `air_temp_k < 250` or `process_temp_k > 350` (physically impossible for indoor CNC ambient/process telemetry).
- **Severity:** `DATA_QUALITY_ALERT`
- **Root Causes:**
  1. Open-circuit or loose PT100 RTD thermocouple terminal generating out-of-range rail values.
  2. Missing Kelvin offset (`+273.15`) in a newly deployed edge firmware payload (Celsius sent as Kelvin).
- **Immediate Triage & Remediation:**
  1. Flag sensor stream as `QUARANTINED` in telemetry ingestion and check edge firmware version for unit-conversion regressions.
  2. Measure RTD loop resistance (`~109.7 Ohm` at `25 C`) and re-seat thermocouple terminal block.
  3. Re-run ice-bath/dry-well two-point calibration before restoring sensor to `HEALTHY` status.

### DQ_MISSING_TORQUE (Null Sensor Spike)
- **Trigger Condition:** `torque_nm IS NULL` in telemetry ingestion records.
- **Severity:** `DATA_QUALITY_ALERT`
- **Root Causes:**
  1. Intermittent MQTT broker packet drop or JSON schema mismatch from torque transducer bridge.
  2. Strain-gauge rotary telemetry battery depletion or wireless receiver interference.
- **Immediate Triage & Remediation:**
  1. Replay failed messages from the Kafka/MQTT dead-letter queue (DLQ) for the affected `customer_id` and time window.
  2. Check MQTT broker packet-drop rate and torque transducer signal-to-noise ratio (`SNR >= 18 dB`).
  3. Replace rotary torque collar battery if voltage reads below `3.1 V`.

---

## 4. Escalation Matrix & Customer SLA Tiers

| Severity / Anomaly Category | Target Response SLA | Primary Owner | Escalation Path |
| :--- | :--- | :--- | :--- |
| `CRITICAL` (`ERR_THERMAL_RUNAWAY`, `ERR_POWER_SURGE`, `ERR_OVERSTRAIN_LIMIT`) | **15 minutes** | On-Call Plant Reliability Engineer | Page Regional Maintenance Lead + Notify Customer Account TAM within 30 mins |
| `WARNING` (`ERR_TOOL_DEGRADATION`, `ERR_RANDOM_FAULT`) | **2 hours** | Shift CNC Maintenance Technician | Create automated CMMS work order; escalate to Plant Supervisor if repeated > 3x/24h |
| `DATA_QUALITY_ALERT` (`DQ_NEGATIVE_RPM`, `DQ_SENSOR_DRIFT_TEMP`, `DQ_MISSING_TORQUE`) | **4 hours** | OT/IoT Data Platform Engineer | Quarantine telemetry slice from executive SLA reporting; open Edge Gateway ticket |

### Customer Escalation Notes
- **Tier-1 Strategic Customers (`CUST-101` to `CUST-104`):** Require immediate Microsoft Teams incident card broadcast to `#ops-tier1-alerts` whenever `CRITICAL` failures exceed 2 devices in a 24-hour rolling window.
- **Tier-2 Standard Customers (`CUST-105` to `CUST-110`):** Batch non-critical `WARNING` and `DATA_QUALITY_ALERT` summaries into the daily shift-handover digest unless a single `product_id` experiences repeated trips.
