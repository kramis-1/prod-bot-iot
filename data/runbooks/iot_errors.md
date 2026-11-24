# Smart Home IoT Fleet Operations & Anomaly Remediation Runbook

This operational runbook governs triage, OTA firmware incident response, root-cause diagnosis, and escalation for connected Smart Home IoT devices exposed through the read-only governed view `v_customer_iot_health`.

---

## 1. Overview & Privacy Governance (`v_customer_iot_health`)

All SQL analytics executed by the Production Bot must read exclusively from `v_customer_iot_health`. Direct queries against `raw_iot_telemetry` are blocked by read-only SQL guardrails and Unity Catalog column governance so homeowner PII and security secrets (`wifi_psk_hash` and `homeowner_email`) are never exposed to LLMs or chat outputs.

### Key Derived Fleet Telemetry Metrics
- `estimated_daily_kwh`: Projected daily energy consumption `ROUND(COALESCE(power_watts, 0) * 24 / 1000, 3)` in kWh.
- `connectivity_score`: Composite wireless link quality (`0` to `100`) derived from `rssi_dbm` and `packet_loss_pct`.
- `health_status`: Classified into `CRITICAL`, `WARNING`, `DATA_QUALITY_ALERT`, or `HEALTHY`.

---

## 2. OTA Firmware Incidents

### ERR_FIRMWARE_REGRESSION (OTA v2.2.0-rc1 Memory Leak & Watchdog Reboots)
- **Trigger Condition:** `firmware_version = 'v2.2.0-rc1'` combined with `latency_ms > 1500` or `reboot_count >= 3`.
- **Severity:** `CRITICAL` (`FIRMWARE_INCIDENT`)
- **Root Causes:**
  1. Heap memory fragmentation in the `v2.2.0-rc1` Matter/MQTT TLS keep-alive handler causing cyclic watchdog resets (`reboot_count >= 3`).
  2. Reconnect storm against regional MQTT brokers spiking command-to-ack `latency_ms` above `1500 ms`.
- **Immediate Triage & OTA Rollback Procedure:**
  1. Immediately halt the `v2.2.0-rc1` canary rollout ring in the OTA fleet controller (`ota-ctl pause --release v2.2.0-rc1`).
  2. Trigger staggered rollback to last known good stable release `v2.1.5` targeting affected `customer_id` cohorts first:
     `ota-ctl rollback --from v2.2.0-rc1 --to v2.1.5 --batch-size 50 --jitter-sec 30`.
  3. Enable MQTT broker exponential backoff (`min=5s, max=120s`) to prevent reconnect thundering herds.
  4. Confirm post-rollback `latency_ms < 250 ms` and `reboot_count = 0` over a 30-minute observation window.
- **Preventive Action:** Require 72-hour soak testing under simulated Zigbee/Wi-Fi packet loss before promoting release candidates beyond internal lab homes.

---

## 3. Smart Home Device Failure Modes

### ERR_POWER_OVERLOAD (Smart Plug / Appliance Breaker Hazard)
- **Trigger Condition:** `power_watts > 2200.0` (exceeding continuous 15A/1800W safe residential smart-plug rating or approaching 10A/230V thermal relay limit).
- **Severity:** `CRITICAL` (`DEVICE_FAILURE`)
- **Root Causes:**
  1. High-draw inductive appliance (space heater, portable AC, or EV trickle charger) plugged into a standard residential `SMART_PLUG`.
  2. Welded relay contact or internal current-sense shunt heating inside the plug enclosure.
- **Immediate Triage & Safety Remediation:**
  1. Issue remote safety relay cutoff command (`mqtt-cmd set relay_state=OFF --device <device_id>`) immediately to prevent thermal fire hazard.
  2. Send automated high-priority push notification to the property manager / resident explaining the safety cutoff and instructing them to unplug high-wattage heating appliances.
  3. Lock the plug in `SAFETY_COOLDOWN` state until manual physical inspection confirms no scorching or housing discoloration.
- **Preventive Action:** Enforce firmware hard-trip threshold at `2100 W` for > 10 seconds on all `SMART_PLUG` units.

### ERR_THERMAL_HVAC_FAULT (Smart Thermostat Extreme Temperature / HVAC Stall)
- **Trigger Condition:** `device_type = 'SMART_THERMOSTAT'` reporting `ambient_temp_c > 34.0` (overheating / AC compressor failure) or `ambient_temp_c < 6.0` (freeze / pipe-burst hazard).
- **Severity:** `CRITICAL` (`DEVICE_FAILURE`)
- **Root Causes:**
  1. HVAC compressor or furnace igniter lockout while thermostat continuously calls for heating/cooling.
  2. Loose 24V AC C-wire power terminal causing thermostat relay chatter or short-cycling.
  3. Occupied unit left with open balcony doors/windows during extreme weather.
- **Immediate Triage & Remediation:**
  1. Verify thermostat `hvac_mode` and check 24V AC C-wire voltage telemetry (`expected 22V - 28V AC`).
  2. For `< 6.0 C` alerts, engage emergency auxiliary heat (`aux_heat=ON`) and dispatch building facilities within 15 minutes to prevent frozen pipes.
  3. For `> 34.0 C` alerts (especially in `CUST-103` *Oakridge Senior Living*), trigger an immediate resident wellness check and HVAC technician dispatch.
- **Preventive Action:** Enable predictive HVAC efficiency alerts whenever indoor temperature drifts > 3 C from setpoint for 45+ minutes.

### ERR_BATTERY_CRITICAL (Smart Lock & Sensor Low Battery / Lockout Risk)
- **Trigger Condition:** `battery_pct IS NOT NULL AND battery_pct <= 15` on battery-powered devices (`SMART_LOCK`, `SMART_THERMOSTAT`, `AIR_QUALITY_SENSOR`).
- **Severity:** `CRITICAL` for `SMART_LOCK` (resident lockout / physical security risk); `WARNING` for `SMART_THERMOSTAT` and `AIR_QUALITY_SENSOR`.
- **Root Causes:**
  1. Normal lithium/alkaline cell depletion past 6–12 month service interval.
  2. High motor torque on misaligned door deadbolt (`SMART_LOCK`) draining battery 3x faster than baseline.
  3. Aggressive Zigbee polling interval (`< 5s`) preventing sleepy-end-device deep sleep.
- **Immediate Triage & Remediation:**
  1. For `SMART_LOCK` devices (`battery_pct <= 15`): open a **Priority-1 Maintenance Work Order (2-hour SLA)** to replace batteries and verify deadbolt strike-plate alignment; ensure resident has backup PIN / 9V external terminal instructions.
  2. For sensors/thermostats: switch device telemetry reporting into `LOW_POWER_MODE` (15-minute heartbeat) and schedule battery swap during next maintenance round.
- **Preventive Action:** Trigger proactive resident/property alerts at `battery_pct = 25%` before reaching the 15% critical threshold.

### ERR_MESH_SIGNAL_DROP (Zigbee / Wi-Fi Mesh Connectivity Degradation)
- **Trigger Condition:** `rssi_dbm < -82` or `packet_loss_pct > 15.0` (resulting in degraded `connectivity_score` and missed smart-home automations).
- **Severity:** `WARNING` (`DEVICE_FAILURE`)
- **Root Causes:**
  1. 2.4 GHz Wi-Fi channel congestion overlapping Zigbee channels (`11`, `15`, `20`, `25`).
  2. Mains-powered Zigbee router/repeater (`SMART_PLUG` or `ZIGBEE_HUB`) unplugged in hallway/utility closet, breaking mesh parent routes.
  3. Concrete/foil-backed insulation attenuation in garages or utility rooms.
- **Immediate Triage & Remediation:**
  1. Run remote Zigbee mesh heal (`hub-ctl mesh-heal --customer <customer_id>`) to force orphaned end devices to re-parent to stronger routers.
  2. Perform RF spectrum scan on the local `ZIGBEE_HUB` and migrate Zigbee PAN to non-overlapping channel `25` if Wi-Fi channel 6/11 congestion exceeds 70%.
  3. Recommend adding a mains-powered `SMART_PLUG` repeater between the `ZIGBEE_HUB` and affected rooms (`Garage`, `Back Door`).

---

## 4. Telemetry Data Quality Anomalies

### DQ_IMPOSSIBLE_BATTERY (Corrupted ADC Battery Payload)
- **Trigger Condition:** `battery_pct < 0` or `battery_pct > 100` (e.g., `-12%` or `255%` uninitialized byte).
- **Severity:** `DATA_QUALITY_ALERT` (`DATA_QUALITY_ANOMALY`)
- **Root Causes:**
  1. Unsigned 8-bit integer (`0xFF = 255`) sentinel value published during brown-out boot before ADC stabilizes.
  2. Signed/unsigned decoding mismatch in edge MQTT bridge after payload schema update.
- **Immediate Triage & Remediation:**
  1. Exclude `DQ_IMPOSSIBLE_BATTERY` rows from fleet battery-health KPIs and automated lockout dispatches.
  2. Inspect edge MQTT decoder config for `uint8` vs `int8` battery field mapping and force a fresh telemetry sync packet.

### DQ_SENSOR_SPIKE_TEMP (Unphysical Temperature / Unit Mismatch)
- **Trigger Condition:** `ambient_temp_c < -30.0` or `ambient_temp_c > 85.0` (physically impossible indoor readings such as `98.6` or `140.0` C).
- **Severity:** `DATA_QUALITY_ALERT` (`DATA_QUALITY_ANOMALY`)
- **Root Causes:**
  1. Firmware parser reporting Fahrenheit (`~72-100 F`) into the `ambient_temp_c` field without `(F - 32) * 5/9` conversion.
  2. Open-circuit NTC thermistor pin floating to rail value (`-45.0 C` or `140.0 C`).
- **Immediate Triage & Remediation:**
  1. Quarantine affected `event_id` slices from HVAC automation loops so false readings do not falsely trigger `ERR_THERMAL_HVAC_FAULT` dispatches.
  2. Verify device firmware unit-conversion table and schedule thermistor module swap if rail values persist across 3 consecutive heartbeats.

### DQ_MISSING_POWER (Null Power Telemetry on Mains Devices)
- **Trigger Condition:** `power_watts IS NULL` on mains-powered devices (`SMART_PLUG`, `SMART_THERMOSTAT`, `ZIGBEE_HUB`).
- **Severity:** `DATA_QUALITY_ALERT` (`DATA_QUALITY_ANOMALY`)
- **Root Causes:**
  1. MQTT JSON payload truncation or schema drift dropping the `power_watts` key in ingestion pipeline.
  2. I2C bus timeout communicating with the onboard energy-metering IC.
- **Immediate Triage & Remediation:**
  1. Replay dropped payloads from the Kafka/MQTT dead-letter queue (DLQ) for the affected `customer_id` and time window.
  2. Issue soft telemetry-stack reset on the device; exclude null rows from `estimated_daily_kwh` energy billing reports.

---

## 5. Escalation Matrix & Smart Home SLA Tiers

| Severity / Anomaly Category | Target Response SLA | Primary Owner | Escalation Path |
| :--- | :--- | :--- | :--- |
| `CRITICAL` — Safety & Firmware (`ERR_FIRMWARE_REGRESSION`, `ERR_POWER_OVERLOAD`, `ERR_THERMAL_HVAC_FAULT`) | **15 minutes** | On-Call IoT Fleet Reliability Engineer | Page OTA Release Lead / Building Safety Dispatch + Notify Community Account Manager within 30 mins |
| `CRITICAL` — Security Access (`ERR_BATTERY_CRITICAL` on `SMART_LOCK`) | **2 hours** | On-Site Smart Home Maintenance Tech | Send resident backup-access alert + Escalate to Property Manager if unacknowledged in 45 mins |
| `WARNING` (`ERR_BATTERY_CRITICAL` non-lock, `ERR_MESH_SIGNAL_DROP`) | **4 hours** | Tier-1 Support / Remote Hub Ops | Trigger remote mesh heal or low-power mode; batch into daily shift maintenance queue |
| `DATA_QUALITY_ALERT` (`DQ_IMPOSSIBLE_BATTERY`, `DQ_SENSOR_SPIKE_TEMP`, `DQ_MISSING_POWER`) | **4 hours** | IoT Data Platform Engineer | Quarantine corrupted rows from SLA & energy billing dashboards; open Ingestion Pipeline ticket |

### Community & Resident Safety Priority Notes
- **Senior Living Safety Tier (`CUST-103` — Oakridge Senior Living):** Any `ERR_THERMAL_HVAC_FAULT`, `ERR_POWER_OVERLOAD`, or `SMART_LOCK` `ERR_BATTERY_CRITICAL` event requires **immediate 10-minute escalation** to on-site nursing/facilities staff and Microsoft Teams broadcast to `#ops-senior-living-safety`.
- **Tier-1 Managed Communities (`CUST-101` to `CUST-104`):** Broadcast Teams Adaptive Card incident alerts to `#ops-tier1-smarthome` whenever `CRITICAL` faults exceed 5 devices or `v2.2.0-rc1` regression events spike.
- **Tier-2 Standard Communities (`CUST-105` to `CUST-110`):** Consolidate `WARNING` and `DATA_QUALITY_ALERT` anomalies into the daily fleet health digest unless a single `device_id` triggers > 3 alerts in 24 hours.
