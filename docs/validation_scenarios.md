# Before / after scenario comparison

Identical scenarios (20 s healthy · fault for 90 s · fault removed · 260 s recovery) run against the original code base and this one.
Peaks are over the whole run. `reversals` counts fan direction changes (a stability measure).

| Fault | Original | Now |
| --- | --- | --- |
| heat | T≤32.56 °C (21 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.9 W · end fan 42% load 100% · NORMAL · reversals 3 · unresolved 0 | T≤32.72 °C (21 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.9 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| early_trend | T≤27.45 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤56.6 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤27.39 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.0 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| blockage | T≤31.03 °C (87 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤59.5 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤29.5 °C (83 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤55.4 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| fan_failure | T≤32.14 °C (88 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤59.5 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤29.82 °C (83 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤55.4 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| degradation | T≤28.8 °C (75 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.7 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤28.02 °C (6 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.8 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| power | T≤28.95 °C (86 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤162.8 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤26.38 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤159.3 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| humidity_high | T≤25.06 °C (0 s > warn) · RH 45.8–94.2 (91 s out of band) · P≤55.4 W · end fan 42% load 100% · NORMAL · reversals 0 · unresolved 0 | T≤25.06 °C (0 s > warn) · RH 45.8–88.2 (89 s out of band) · P≤58.4 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| humidity_low | T≤25.06 °C (0 s > warn) · RH 7.8–46.2 (91 s out of band) · P≤55.4 W · end fan 42% load 100% · NORMAL · reversals 0 · unresolved 0 | T≤25.11 °C (0 s > warn) · RH 7.8–46.2 (91 s out of band) · P≤55.4 W · end fan 42% load 100% · NOMINAL · reversals 3 · unresolved 0 |
| undervoltage | n/a · fault not supported | T≤25.06 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤55.4 W · end fan 42% load 100% · NOMINAL · reversals 0 · unresolved 0 |
| overvoltage | n/a · fault not supported | T≤25.06 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤55.4 W · end fan 100% load 0% · SAFE_STATE · reversals 0 · unresolved 0 |
| ambient_rise | n/a · fault not supported | T≤32.55 °C (92 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.2 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| failed_cooling | T≤36.55 °C (99 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤59.5 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤35.56 °C (97 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.9 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| sensor_disconnect | T≤25.06 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤57.7 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤25.06 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤56.6 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |
| network | T≤25.06 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤55.4 W · end fan 42% load 100% · NORMAL · reversals 1 · unresolved 0 | T≤25.06 °C (0 s > warn) · RH 45.8–46.2 (0 s out of band) · P≤55.4 W · end fan 42% load 100% · NOMINAL · reversals 1 · unresolved 0 |

Generated in 15 s by `python -m tools.validate`.
