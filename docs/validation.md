# Validation record

The initial software implementation ran on Python 3.12 using FastAPI, SQLite, Streamlit 1.52.2, Plotly and Paho MQTT. Unit, integration and browser checks exercised real code, database writes and the running API. The broker test used Mosquitto 2.0.22 on loopback with authenticated identities and an ACL. No physical ESP32 measurements were collected.

| Phase | Implementation and test evidence | Repeat from the project root |
| --- | --- | --- |
| 1 Foundation | 3 checks passed for API health, authentication, validation, transactions and restart storage | `python -m unittest tests.test_foundation -v` |
| 2 Simulation | 4 checks passed for thermal and rotor inertia, repeatable independent nodes, blockage, stalls and network fallback | `python -m unittest tests.test_plant -v` |
| 3 Ingestion | 3 checks passed for malformed channels, preserved sibling readings, duplicate/reordered packets and stale/offline history | `python -m unittest tests.test_ingestion -v` |
| 4 Fleet view | A plotting test checked real samples and missing-data gaps. The running dashboard loaded data from the API | `python -m unittest tests.test_dashboard -v` |
| 5 Node details | Streamlit selected different nodes and loaded each node’s history and quality panels | `python -m unittest tests.test_views -v` |
| 6 Diagnosis | 4 rule tests passed for persistence/hysteresis, command-to-RPM mismatch, blockage, rising trends, electrical and humidity patterns | `python -m unittest tests.test_rules -v` |
| 7 Control | 5 tests passed for automatic response, manual authority and restoration, emergency protection, bounded retries/expiry and humidity-only handling | `python -m unittest tests.test_control -v` |
| 8 Incidents and verification | 5 tests passed for measured recovery, partial improvement, failed cooling, missing evidence, audit and manual closure. The combined suite through this phase passed all 26 tests | `python -m unittest tests.test_verification -v` |
| 9 Controls and ten scenarios | 9 test cases passed across the operator API, reports and the ten scenarios. Several tests cover paired scenarios | `python -m unittest tests.test_operations tests.test_scenarios -v` |
| 10 Broker and browser | A separate real Mosquitto test passed for publish, command, acknowledgement and broker-loss fallback. Chromium exercised navigation, chart loading, simulation controls, manual commands, report download controls, settings and narrow-screen overflow | `python -m unittest tests.test_mqtt -v` and `python -m tests.browser_check` |
| 11 ESP32 | PlatformIO firmware, board profile, time/command validation, local protection, host safety test source and bench commissioning procedure prepared. Cross-build and physical acceptance remain pending | `pio run` from `firmware/esp32_node` |

## Measured examples from the software run

The overheating case crossed the critical threshold. The verifier required nine fresh observations spanning the configured eight seconds before closing the incident. In the failed-cooling case, the fan reached its safe maximum and the temperature remained abnormal. The incident stayed open with an unresolved outcome and escalated to the operator.

Missing airflow during a thermal case made the result inconclusive. Reducing humidity severity while humidity remained out of range produced partial recovery. Manual closure retained the measured outcome and the operator’s note.
