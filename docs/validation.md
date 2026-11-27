# Validation record

## Automation upgrade: results

Run on Python 3.13 in a Linux build environment. **73 Python tests: 72 passed, 1 skipped** (the Mosquitto broker test, no broker installed). The 36 tests that existed before the upgrade all still run: 33 pass unchanged, 2 were edited for the new behaviour (below) and 1 is the skipped broker test. 37 tests were added.

| Area | Tests | What they prove |
| --- | --- | --- |
| `test_automation` | 19 | PID anti-windup/bumpless/derivative rules; **14 faults × full cycle** (fault 90 s → removal → 260 s) each ending `NOMINAL`, fan at baseline, load 100 %, no open incident, no shutdown-level temperature, no new electrical problem, ≤ 4 fan reversals; thermal outranks ventilation; independent safety layer overrides a deliberately broken controller; stuck load limiter and stuck fan detected and compensated; temperature-sensor loss → `FAILSAFE` → recovery; trend flag before the warning limit; gradual (never blind) restoration; manual timeout; safe state survives a restart and never auto-clears; README tables match the code |
| `test_simreset` | 8 | Reset clears faults, incidents, commands, telemetry, supervisor/PID, latch (also its persisted copy), manual state; **a reset run is value-for-value identical to a fresh run**; hardware mode refuses (409) and changes nothing; mixed mode resets only simulated nodes and a spy bridge records **zero** published commands, the physical node's supervisor object, PID state, frames, commands and data are unchanged; API route not shadowed by `/simulation/{k}` |
| `test_hil` | 8 | A physical node (`esp-01`) driven by `hal.DeviceRuntime` + `BenchPlant` through the real backend: same control logic, open temperature wire, out-of-range and frozen sensors, seized rotor, communication loss with local fallback and recovery, protection with the backend completely silent, command validation (node, lifetime, bounds, idempotence) |
| `test_views` | +2 | Streamlit AppTest: mode indicator and Reset control on every page, Control centre / Diagnostics render, Reset button disabled until confirmed, performs the reset and shows the confirmation; disabled in hardware mode |
| `tests.browser_check` | real Chrome | Navigation incl. Control centre, Diagnostics and a full **Reset Simulation** click-through, plus the original checks and mobile overflow. Screenshots in `docs/screenshots/` |
| C++ host test | 1 program | `policy_test.cpp` covers the original fan guard and the new load guard (trips, release, unreadable sensor keeps the trip, fallback limit, no raise while tripped) |

**Defects found by this testing and fixed** (1–3 by sweeping every fault through the full stack rather than by a test written in advance):

1. After ventilation was abandoned as ineffective, the humidity branch crashed (`TypeError`) when it re-entered; the node's control loop would have stopped processing. Fixed, regression test confirmed to fail on the old code.
2. With a stuck load limiter and failed cooling the node stayed in `EMERGENCY` indefinitely: the load actuator fault was masked by the thermal local-override label, and exhaustion required the *reported* load to be at minimum. Now only a load trip explains a load mismatch, and an unusable load actuator counts as exhausted, so the latched safe state follows after `crit_hold_s`.
3. Fan release oscillated (up/down) after a thermal event because the release rate was applied to the applied reading and swallowed by the command dead-band. Release is now tracked on the commanded value and is slower than attack.
4. Found while writing the C++ policy: a device-side load trip could be released by an unreadable temperature sensor. It is now held (Python device and C++ policy).

**Intentional test changes.** (1) `test_humidity_alone_has_no_fan_action` asserted that humidity never produces actuation, which is exactly the behaviour being replaced; it became `test_humidity_is_now_corrected_through_ventilation`. (2) `test_automatic_response_and_manual_hold` now reads the target from either fan or load commands.

### Before / after

`docs/validation_scenarios.md` runs identical scenarios against the original code base and this one (`python -m tools.validate`). Honest summary of that table:

- Every scenario recovers in both. The difference is in *how well* and *what else is controlled*.
- Faults the original could not touch now improve: a power overdraw peaks at 26.4 °C with 0 s above the warning limit (original 28.95 °C, 86 s), because load is shed; blockage peaks 1.5 °C lower; fan failure 2.3 °C lower; failed cooling 1.0 °C lower; electrical peaks are no longer left uncorrected.
- Fan stability: reversals during the overheating case fall from 3 to 1.
- **No improvement** on the physics-limited `heat` pulse (peak 32.7 vs 32.6 °C, 21 s above warning in both): a 380 W pulse cannot be removed faster by any control action, and the new controller does not claim to.
- Humidity above range is only partly correctable by ventilation: peak 88 % vs 94 % while the moisture source persists. The controller reports this as beyond ventilation's authority instead of pushing the fan to its limit.
- New faults (undervoltage, overvoltage, ambient rise) did not exist in the original; they are corrected or latched as documented.

### Not verified

- `firmware/esp32_node/src/main.cpp` was changed (load output, `SET_LOAD_LIMIT`, tach-fault event) but **not compiled or run**; only `policy.h` is host-tested.
- No physical ESP32, fan or sensor measurements. The PID gains are tuned against the simulator and the bench plant, not against a real enclosure.
- The Mosquitto-based MQTT test was skipped in this environment. The `SET_LOAD_LIMIT` handling in `transport.py` is exercised only through the loopback transport and unit paths.

---

# Original validation record (before the automation upgrade)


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
