# AI-powered IoT Server Fleet Inspector

A local monitoring and incident-response application for simulated or physical enclosure nodes. Three virtual nodes work immediately. The Python backend stores timestamped evidence in SQLite, issues bounded fan commands, measures actuator response, verifies recovery and escalates persistent faults. The Streamlit dashboard uses the live backend.

## Start on Windows

Install Python 3.12 or 3.11 for Windows. Extract the ZIP fully, open the `fleet-inspector` folder, and double-click `Start_Fleet_Inspector.bat`. The first launch installs dependencies. When the terminal displays the dashboard address, open it in your browser. Keep that window open while the app runs.

For a manual launch, open PowerShell in the folder containing `run.py` and use the following commands.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

Open http://127.0.0.1:8501 and leave the terminal running. Ctrl+C stops the two processes. The default simulation uses local transport, SQLite and rule-based diagnosis. It requires no broker, ESP32 or AI API key.

On Linux or macOS use `python3 -m venv .venv`, `.venv/bin/python -m pip install -r requirements.txt`, then `.venv/bin/python run.py`. The API is available locally at http://127.0.0.1:8000 with the interactive reference at `/docs`. Use `python run.py --api-only` to run just the backend.

## First demo

1. Watch the three nodes in Fleet overview for ten seconds. Open Atlas in Node details.

2. In Simulation control, inject Overheating at 100%. Watch the temperature, applied PWM and measured RPM. Within roughly a minute, inspect the thermal incident and its verified stable window.

3. Reset Atlas, then inject Heat beyond cooling capacity. The command ledger can show an acknowledged maximum PWM while the incident stays unresolved and escalates. Open its full JSON report.

4. Compare Restricted intake on Atlas with Fan degradation on Vega. Inspect the labelled RPM and airflow evidence in AI diagnosis. Open History and reports to download the incident and telemetry CSVs.

The full walkthrough is in `docs/demo.md`. The simulator uses deterministic integration. Replaying an identical scenario from the same fresh configuration gives the same sensor trajectory. Wall-clock timestamps, boot IDs and command IDs vary.

## Project files

| Path | Purpose |
| --- | --- |
| `run.py`, `requirements.txt`, `.env.example` | Launcher, dependencies and optional environment overrides |
| `config/fleet.toml`, `config/scenarios.toml` | Node registry, example policy and ten scenario definitions |
| `backend/api.py`, `models.py`, `ingestion.py`, `service.py` | HTTP routes, validated wire formats, sensor quality, shared lifecycle and scheduler |
| `backend/detection.py`, `diagnosis.py` | Per-channel state and evidence-based likely causes |
| `backend/control.py`, `incidents.py`, `verification.py` | Control authority, retry/ack ledger, incident management and measured outcomes |
| `backend/transport.py`, `storage.py`, `operations.py`, `reports.py` | MQTT, SQLite, operator controls and export |
| `simulator/`, `dashboard/` | Virtual enclosures, demo replay and eight dashboard sections |
| `broker/`, `firmware/esp32_node/` | Authenticated Mosquitto config, ACL and configurable ESP32 firmware |
| `tests/`, `samples/`, `docs/` | Automated checks, generated reports, screenshots, setup and bench instructions |

## Test and replay

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m simulator.demo
```

The optional broker test uses `mosquitto` and `mosquitto_passwd` on PATH or the `MOSQUITTO_BIN` and `MOSQUITTO_PASSWD_BIN` environment variables. It starts an isolated loopback broker, validates genuine telemetry/command/ack messages and stops the broker to check the fallback. The physical-schema peer in this test is software. Optional browser automation uses Playwright Chromium and `python -m tests.browser_check`.

The replay writes to `data/demo-reports/` using isolated databases. `samples/S1-incident.json` and `samples/S8-incident.json` are reports from recorded simulation runs. `samples/S1-telemetry.csv` contains the time series used to inspect the overheating case.

## Configuration and troubleshooting

- **Thresholds and authority.** The shipped values are demo defaults. Nodes inherit them at registration. Use Settings for persisted per-node changes, simulated ambient temperature, sample interval and simulation, hardware or mixed mode. Node mode and confirmed operator actions are audited. Hardware carries its own local PWM envelope.

- **Private access.** The launcher binds the API and dashboard to loopback. It creates a local operator token or uses `FLEET_API_TOKEN`. Keep this token and MQTT passwords private. The dashboard supplies the API token on behalf of the local operator. An internet-facing or multi-user deployment would need deployment-specific authentication.

- **An old value disappears.** Check the freshness label, last telemetry time, heartbeat and quality. Historical readings remain available. A temperature sensor fault activates conservative cooling. Missing airflow or tach evidence can keep thermal recovery inconclusive.

- **MQTT unavailable.** The sidebar reports broker state and active simulation transport. Leave `FLEET_MQTT_HOST` unset for local simulation. If you configure a broker, supply its username/password and correct listener. See `docs/hardware.md` for broker setup and physical commissioning.

- **Port conflict.** Set `FLEET_API_PORT` and/or `FLEET_UI_PORT` in a local `.env`, then launch again. The terminal shows the selected dashboard address.

- **Storage.** The default database is `data/fleet.sqlite3`. To start an independent run, set `FLEET_DB` to a new filename before startup. No existing history has to be deleted. Use one backend worker per database.

- **Physical readings.** Hardware or mixed mode displays only what the ESP32 actually publishes. Set up and validate the device on the bench before recording physical acceptance evidence. The calibration sheet, supported reference hardware and commissioning steps are in `docs/hardware.md`.
