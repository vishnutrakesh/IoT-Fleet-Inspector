# Architecture and contracts

A node publishes version 1.0 telemetry. The decoder checks identity, source, UTC timestamp, boot session, sequence and channel quality. SQLite holds the raw message and the validated values, three-sample median, per-channel states, overall health and acquisition time. A bad individual reading becomes unavailable while its siblings continue through the pipeline. Missing optional hardware channels are marked UNAVAILABLE.

## Runtime

1. Simulator or ESP32 produces measurements. The simulator integrates rotor lag, airflow and enclosure temperature for each tick. The heat balance depends on ambient temperature, electrical power, external heat and effective airflow. The per-node phase makes the normal load reproducible. Network faults drop packets while the virtual device continues its local control loop.
2. FastAPI owns one service and a serialized write path. Run one Uvicorn worker per database. A periodic worker advances virtual nodes, services MQTT, retries commands and checks stale nodes. The dashboard is a separate process using authenticated HTTP. SQLite uses WAL, foreign keys, transaction boundaries and unique active incidents per node and cause.
3. Detection combines thresholds, persistence, separate recovery limits, a rolling least-squares temperature slope and measured-to-expected fan RPM after spin-up. Critical raw thermal and electrical readings bypass ordinary persistence checks. Exact long flat temperature/humidity traces can flag a frozen sensor. The frozen interval and slope limits need tuning for real sensor resolution.
4. Rule-based diagnosis ranks explanations and cites channels, PWM, RPM ratio and slope. A score expresses rule confidence. The engine has no access to injected fault names. Core functionality runs offline with no external AI service.
5. Bounded proportional control raises cooling with thermal demand. A manual request stores a durable setpoint and approaches it in limited steps. Emergency thermal protection can take precedence immediately. The manual setpoint resumes after protection clears. Humidity alone and electrical load alone have no fan action. A secondary temperature rise can independently justify cooling.
6. Acknowledgements confirm the applied **PWM**. Each acknowledged command also has a measured-response record. An intermediate command replaced by a different target can have inconclusive individual feedback. A thermal incident can still be verified using the final observed response. The raw tach/airflow readings, command events and evidence remain inspectable.
7. Incident verification uses fresh consecutive observations after the action. Thermal recovery requires a valid in-band temperature, non-rising trend, credible RPM and measured airflow. When abnormal electrical load contributed, it must recover too. Gaps, a new boot session, changed targets and missing evidence interrupt the relevant observation. A failed final command keeps the outcome unresolved. A separate deadline distinguishes partial improvement from unresolved conditions. Acknowledgement is independent of closure. Manual closure keeps the measured outcome and requires a note. Continuing faults may open a new incident.

## MQTT

| Topic | Publisher | Consumer | Payload |
| --- | --- | --- | --- |
| `fleet/{id}/telemetry` | Node | Backend | Telemetry |
| `fleet/{id}/status` | Node | Backend | Online heartbeat with UTC timestamp or offline last will |
| `fleet/{id}/command` | Backend | Node | Expiring, targeted SET_FAN_PWM |
| `fleet/{id}/command_ack` | Node | Backend | Command ID, acceptance, applied PWM, measured RPM if available |
| `fleet/{id}/event` | Node | Backend | Version, node_id, message |
| `fleet/backend/status` | Backend | Nodes | Online beacon or offline will |

Commands and telemetry are never retained. The backend sends critical control messages with QoS 1. The reference microcontroller client publishes telemetry and acks at QoS 0 and subscribes to commands at QoS 1. An unconfirmed command is retried with the same UUID within its expiry and retry budget. Duplicate packets are idempotent. The device independently validates identity, expiry, ordering, bounds and local protection. Fresh telemetry alone establishes live sensor status. A heartbeat alone cannot revive old readings.

### Telemetry example

```json
{"schema_version":"1.0","node_id":"sim-01","source":"simulated","boot_id":"sample-session","timestamp":"2026-11-22T10:30:00Z","sequence":12,"sensors":{"temperature_c":26.2,"humidity_rh_pct":47.2,"airflow_m_s":1.5,"voltage_v":12.1,"current_a":4.5,"power_w":54.45,"fan_rpm":1800},"actuator":{"fan_pwm_pct":48,"mode":"AUTO","local_override":null},"health":{"heartbeat":true,"sensor_faults":[],"unsupported":[]}}
```

`backend/models.py` defines the executable versioned contracts. The optional `health.unsupported` array declares physically absent channels. A disconnected installed channel belongs in `sensor_faults` and its value is null. All command issue/expiry fields use UTC ISO 8601. A boot ID plus sequence number is unique per node. Source identity must match the configured registry. Backend/API accepts offset-aware input; the reference command publisher serializes UTC.

## HTTP

Open `http://127.0.0.1:8000/docs` or `/openapi.json` for request/response data and routes. All operational endpoints require `Authorization: Bearer <local token>`. Only the coarse health endpoint and generated API reference are public on loopback. POST bodies and effects include the following.

| Method and path | Input or result |
| --- | --- |
| GET /api/health, /api/fleet, /api/registry | Dependencies, operating configuration, all registered identities |
| GET /api/nodes, /api/nodes/{id} | Enabled fleet or one node, latest live values and policy |
| GET /api/nodes/{id}/telemetry | UTC epoch seconds `start`, `end`, `limit`; newest N returned chronologically |
| POST /api/nodes/{id}/telemetry | Versioned telemetry, useful for trusted hardware contract tests |
| POST /api/nodes/{id}/mode | `{"mode":"MANUAL","confirm":true}` |
| POST /api/nodes/{id}/fan | `{"pwm":58,"confirm":true}`; requires fresh manual control |
| GET /api/nodes/{id}/commands | Delivery acknowledgements and measured feedback |
| GET /api/incidents, /api/incidents/{id} | Filtered incidents, detailed diagnosis/timeline/commands/verification |
| POST /api/incidents/{id}/acknowledge, /close | Operator note; confirmation required for closure |
| GET /api/events | Audit timeline with optional node filter |
| GET/POST /api/settings/{id} | Read policy or send `{"values":{"temp_warn":29},"confirm":true}` |
| POST /api/fleet | Confirmed full fleet settings, including simulation, hardware or mixed mode |
| GET/POST /api/simulation/{id} | Catalog/state; inject, remove, start, stop, reset |
| GET /api/reports/incidents | Whole filtered CSV; node, status, severity, outcome, start, end |
| GET /api/reports/incidents/{id} | Full auditable JSON report |
| GET /api/reports/telemetry/{id} | Stream raw/filtered sensor CSV with state and quality |

In incident list views, `status=open|closed` selects lifecycle group. The JSON record retains the detailed state, including ESCALATED and CLOSED_BY_OPERATOR. An incident records first/last detection, baseline, current diagnosis, operator intervention, each linked action, latest verified sample, observation duration and outcome.

## Persistence and transport

SQLite tables include nodes, telemetry, incidents, commands, command_feedback, events and meta. The simulator saves its physical state and active faults. Restarting the service resumes the virtual plant; a deliberate node reset creates a new virtual boot and retains history. Charts show gaps during downtime. A simulation/hardware mode change hides disabled nodes from live operations. The registry and reports retain historical nodes.

Set no broker host for the in-process simulation transport. With an authenticated broker configured, simulated telemetry, commands and ACKs go through MQTT. On connection loss, simulated nodes continue in process. Physical nodes keep their firmware's independent control and go stale unless fresh device telemetry returns. The recorded health endpoint names the active simulation transport.


## Automatic control layer

The supervisor in `controller/` is a pure function of an `Observation` (one frame, the node row and whether a thermal incident is open) that returns a `Decision` (fan target, load target, state, corrections, events). It has no database, clock or transport dependency, so the same code is exercised by unit tests, the simulator, the hardware-in-the-loop rig and a real ESP32 behind MQTT.

Per sample, `Service.process` runs: normalise → `detection.evaluate` → `diagnosis.assess` → `incidents.observe` → `Supervisor.decide` → command ledger → feedback → incident verification. Inside `decide`:

1. integrity and communication checks (watchdog, sensor quality, plausibility),
2. `SafetyLayer.check` computes forced values and ceilings from hard limits,
3. demands from every parameter are collected as minimum/maximum constraints with a priority and resolved (`CONFLICT_RESOLVED` records what yielded),
4. the PID produces the thermal fan demand; the load optimiser steps a per-cause ceiling (`safety`, `thermal`, `power`, `voltage`) down quickly and up slowly (prediction, probe, exponential back-off),
5. slew limits, dwell, command dead-band and the oscillation guard shape the output,
6. the safety layer's forced values are applied **last**,
7. the recovery state machine (`NOMINAL → CORRECTING → RECOVERING → STABILIZING → NOMINAL`, plus `ALERT`, `DEGRADED`, `EMERGENCY`, `FAILSAFE`, `SAFE_STATE`) is updated.

Fan and load are independent command streams (one pending command per action) in the ledger. Everything the dashboard shows comes from `Supervisor.snapshot` via `GET /api/nodes/{id}/control`.

### New and extended interfaces

| Interface | Purpose |
| --- | --- |
| `GET /api/nodes/{id}/control`, `GET /api/control` | Supervisor snapshot: parameters with state, setpoint vs current, corrections, recovery progress, diagnostics, maintenance, performance, delivery statistics |
| `POST /api/nodes/{id}/load` | Manual load limit (manual mode only, inside safety limits) |
| `POST /api/nodes/{id}/safe-state/clear` | Operator clears a latched safe state after inspection |
| `POST /api/simulation/reset`, `GET /api/simulation-reset` | Reset Simulation (see README D); 409 in hardware mode |
| `GET /api/events?type=` | Event history by type prefix |
| Wire: `SET_LOAD_LIMIT`, `actuator.load_limit_pct`, `actuator.load_supported`, `ack.applied_load_pct` | All optional/additive; older devices keep working |

Database migration: `nodes.manual_load` is added automatically to existing databases. Policy fields added by the automation layer all have defaults, so policies stored by earlier versions still load.
