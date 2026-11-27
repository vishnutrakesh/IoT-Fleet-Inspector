"""Parameter registry: the single source of truth for setpoints, operating bands and control relationships.

Nothing here knows about the simulator or any transport. The supervisor, the dashboard and the generated
README tables all read this module, so the documented behaviour cannot drift from the implemented one.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ACTUATORS = ("fan_pwm_pct", "load_limit_pct")


@dataclass(frozen=True)
class ParamSpec:
    key: str
    label: str
    unit: str
    kind: str                       # sensor | actuator
    safety_critical: bool
    purpose: str
    abnormal: str
    detect: str
    correct: str
    affects: str
    verify: str
    restore: str
    controllable_by: tuple = ()
    digits: int = 1


SPECS: tuple[ParamSpec, ...] = (
    ParamSpec(
        "temperature_c", "Temperature", "°C", "sensor", True,
        "Enclosure air temperature. The primary safety variable.",
        "Above the warning limit, above the critical limit, rising faster than the trend limit, or above the independent shutdown limit.",
        "Three-sample median, persistence counter and recovery hysteresis. Critical raw readings bypass persistence. A least-squares slope over the prediction window gives a projected time-to-limit.",
        "PID on the fan (anti-windup, derivative on measurement, slew and dwell limits). If the fan is saturated or cannot help, the load limit is stepped down. At the critical limit the independent safety layer forces maximum fan.",
        "Fan PWM, airflow, RPM, fan power (small), and through the load limit also power, current and voltage sag.",
        "Temperature must fall below the recovery limit and stay there for the verification window while measured RPM and airflow confirm the fan response. Correction effectiveness is judged separately and escalates if the fan is saturated and temperature is not falling.",
        "The PID integrator unwinds as temperature falls below the setpoint, so the fan returns toward its idle baseline with a limited release rate. A load ceiling is released in steps only when a prediction says the next step stays inside limits, then probed. The fan is not forced back to a remembered value: if ambient or load changed, the new equilibrium is kept.",
        ("fan_pwm_pct", "load_limit_pct"), 1),
    ParamSpec(
        "humidity_rh_pct", "Humidity", "% RH", "sensor", False,
        "Relative humidity of the enclosure air. Condensation and static risk.",
        "Above the high limit (condensation risk) or below the low limit (static risk).",
        "Two-sided banded state with hysteresis and persistence. A frozen-value check flags a stuck sensor.",
        "High: ventilation boost on the fan, proportional to the excess, capped, and withdrawn if it does not help within the verification time. Low: reduced ventilation (fan below idle, never below minimum) only while temperature has margin. Both are lower priority than thermal control.",
        "Fan PWM, airflow, fan power. Thermal control always outranks humidity corrections.",
        "Humidity must return inside both recovery limits and stay there. An ineffective boost is detected and abandoned, which is reported as beyond the system's authority (needs a dehumidifier, humidifier or source repair).",
        "The boost or reduction is withdrawn when the reading is back in range, and the fan relaxes to the thermal demand at a limited rate.",
        ("fan_pwm_pct",), 1),
    ParamSpec(
        "airflow_m_s", "Airflow", "m/s", "sensor", True,
        "Air velocity in the cooling path. Proves that cooling is physically happening.",
        "Below the warning or critical limit while the rotor turns (restriction) or while it does not (fan fault).",
        "Banded state. Interpreted together with the measured/expected RPM ratio to separate a restricted path from a fan fault.",
        "Restricted path with a turning rotor: boost is capped (more PWM adds little flow and wears the fan) and heat is handled through the load limit if needed. Fan under-speed: PWM compensation proportional to the speed deficit.",
        "Fan PWM, temperature, humidity dilution.",
        "Airflow and RPM must both sit above their recovery limits. The airflow-per-RPM health indicator tracks how restricted the path is.",
        "The cap is lifted when airflow recovers and the fan returns to the thermal demand.",
        ("fan_pwm_pct",), 2),
    ParamSpec(
        "fan_rpm", "Fan speed", "RPM", "sensor", True,
        "Measured rotor speed from the tachometer. Closes the loop on the fan actuator.",
        "Under-speed (degraded rotor), stall, no response to a PWM step (stuck driver), or over-speed against the commanded value.",
        "Measured/expected ratio after the spin-up settling time, plus a response check after every PWM step of 10 points or more.",
        "Moderate under-speed: PWM is boosted by the speed deficit. Severe under-speed or stall: boosting is stopped (pointless and hazardous), PWM is held at the fallback value, load is shed if the enclosure is hot, and the fault is raised. Stuck driver: fault raised, load shed.",
        "Airflow, temperature, fan power.",
        "Ratio back above the recovery limit; for a stuck driver the response check must pass again.",
        "Compensation is released as the ratio recovers.",
        ("fan_pwm_pct",), 0),
    ParamSpec(
        "voltage_v", "Supply voltage", "V", "sensor", True,
        "Supply rail feeding the load and the fan.",
        "Under-voltage (sag under load) or over-voltage.",
        "Two-sided banded state with hysteresis, plus a hard critical bypass.",
        "Under-voltage: load limit is stepped down because the sag is proportional to current. Over-voltage cannot be corrected by control: it is alarmed and, when critical, latches the safe state.",
        "Current, power, load limit.",
        "Voltage back inside both recovery limits and stable.",
        "The load ceiling is released in predicted, probed steps. The prediction uses the sag measured so far to estimate the voltage at the next step.",
        ("load_limit_pct",), 2),
    ParamSpec(
        "current_a", "Current", "A", "sensor", True,
        "Supply current. Wiring and driver protection.",
        "Above the warning or critical limit.",
        "Banded state with hysteresis. Cross-checked against power ÷ voltage.",
        "Load limit scaled by (target ÷ measured) so the next measurement lands inside the recovery limit, with a settling delay between steps. An independent hard trip at 125% of the critical limit latches the safe state.",
        "Power, voltage sag, temperature, load limit.",
        "Current below the recovery limit and stable.",
        "Gradual load restoration, each step predicted (proportional) and then probed; a failed probe reverts the step and backs off.",
        ("load_limit_pct",), 2),
    ParamSpec(
        "power_w", "Power", "W", "sensor", False,
        "Electrical power drawn by the monitored load.",
        "Above the warning or critical limit.",
        "Banded state with hysteresis. Cross-checked against voltage × current.",
        "Same load-limit mechanism as current. Fan boosts requested by lower-priority corrections are blocked when the estimated fan power would push the system over the power limit.",
        "Temperature (heat), current, voltage sag, load limit.",
        "Power below the recovery limit and stable.",
        "Gradual, predicted and probed load restoration. If the cause persists the controller settles at the highest safe limit and reports DEGRADED.",
        ("load_limit_pct",), 1),
    ParamSpec(
        "fan_pwm_pct", "Fan PWM", "%", "actuator", True,
        "The cooling actuator command (percent of full drive).",
        "Stuck at a value, saturated at the maximum, oscillating, or not matching the measured rotor speed.",
        "Applied value read back in every telemetry frame, acknowledgement check, RPM response check, saturation timer, reversal counter.",
        "Commanded by the supervisor within [minimum, maximum] with slew and dwell limits, a command dead-band, and a reversal-based oscillation guard that damps the loop.",
        "Everything thermal, airflow, RPM, humidity and fan power.",
        "Acknowledged applied value equals the command; measured RPM follows.",
        "Returns to the idle baseline (or the new equilibrium) through the integrator unwind and release-rate limit.",
        ("fan_pwm_pct",), 0),
    ParamSpec(
        "load_limit_pct", "Load limit", "%", "actuator", False,
        "Cap on the controllable electrical load (workload throttle or load-shed output). Only present on nodes with a load actuator.",
        "Held below 100% by a thermal, electrical, voltage or safety ceiling; not responding to commands.",
        "Applied value read back in telemetry; power response check after a step.",
        "The effective limit is the minimum of the thermal, power, voltage and safety ceilings and any manual cap.",
        "Power, current, voltage, temperature.",
        "Acknowledged value equals the command and power moves by the expected proportion.",
        "Each ceiling is released independently, in steps, only when its own condition has been clear for the hold time and the prediction passes. Probe failures revert and back off.",
        ("load_limit_pct",), 0),
)
BY_KEY = {s.key: s for s in SPECS}


def bands(p) -> dict:
    """Operating bands for every sensor parameter, derived from a node policy.

    ``optimal`` is the recovery band (inside it the parameter is NORMAL). ``setpoint`` is the original
    optimal value restored after a disturbance, or None when the parameter has no single setpoint.
    """
    return {
        "temperature_c": dict(setpoint=p.setpoint_c, optimal=(None, p.temp_warn-p.temp_hyst), warn=(None, p.temp_warn), crit=(None, p.temp_crit)),
        "humidity_rh_pct": dict(setpoint=round((p.humidity_low+p.humidity_high)/2, 1),
                                optimal=(p.humidity_low+p.humidity_hyst, p.humidity_high-p.humidity_hyst),
                                warn=(p.humidity_low, p.humidity_high), crit=(p.humidity_low_crit, p.humidity_high_crit)),
        "airflow_m_s": dict(setpoint=None, optimal=(p.air_warn+p.air_hyst, None), warn=(p.air_warn, None), crit=(p.air_crit, None)),
        "fan_rpm": dict(setpoint=p.rated_rpm*p.pwm_idle/100, optimal=(None, None), warn=(None, None), crit=(None, None),
                        ratio=dict(optimal=p.rpm_ratio_warn+p.rpm_hyst, warn=p.rpm_ratio_warn, crit=p.rpm_ratio_crit)),
        "voltage_v": dict(setpoint=p.voltage_nominal, optimal=(p.voltage_low+p.voltage_hyst, p.voltage_high-p.voltage_hyst),
                          warn=(p.voltage_low, p.voltage_high), crit=(p.voltage_low_crit, p.voltage_high_crit)),
        "current_a": dict(setpoint=None, optimal=(None, p.current_warn-p.current_hyst), warn=(None, p.current_warn), crit=(None, p.current_crit)),
        "power_w": dict(setpoint=None, optimal=(None, p.power_warn-p.power_hyst), warn=(None, p.power_warn), crit=(None, p.power_crit)),
        "fan_pwm_pct": dict(setpoint=p.pwm_idle, optimal=(p.pwm_min, p.pwm_max), warn=(None, None), crit=(None, None)),
        "load_limit_pct": dict(setpoint=100, optimal=(p.load_min_pct, 100), warn=(None, None), crit=(None, None)),
    }


def excursion(key: str, value, p) -> float:
    """Distance outside the recovery band in units of the warning-to-critical span (0 = inside)."""
    if value is None or key not in ("temperature_c", "humidity_rh_pct", "airflow_m_s", "voltage_v", "current_a", "power_w"):
        return 0.0
    b = bands(p)[key]
    lo, hi = b["optimal"]
    c_lo, c_hi = b["crit"]
    w_lo, w_hi = b["warn"]
    if hi is not None and value > hi:
        span = max(1e-9, (c_hi - w_hi) if c_hi is not None and w_hi is not None else 1.0)
        return (value-hi)/span
    if lo is not None and value < lo:
        span = max(1e-9, (w_lo - c_lo) if c_lo is not None and w_lo is not None else 1.0)
        return (lo-value)/span
    return 0.0


def fmt_band(lo, hi, digits=1, unit="") -> str:
    u = f" {unit}" if unit else ""
    if lo is None and hi is None:
        return "—"
    if lo is None:
        return f"≤ {hi:.{digits}f}{u}"
    if hi is None:
        return f"≥ {lo:.{digits}f}{u}"
    return f"{lo:.{digits}f} – {hi:.{digits}f}{u}"


def operating_table(p) -> list[dict]:
    """Rows for the dashboard and the README: label, setpoint, optimal band, warning and critical limits."""
    b = bands(p)
    rows = []
    for s in SPECS:
        x = b[s.key]
        if s.key == "fan_rpm":
            r = x["ratio"]
            rows.append(dict(key=s.key, label=s.label, unit=s.unit, setpoint=f"{x['setpoint']:.0f} RPM at idle",
                             optimal=f"measured/expected ≥ {r['optimal']:.2f}", warn=f"< {r['warn']:.2f}", crit=f"< {r['crit']:.2f}"))
            continue
        sp = "—" if x["setpoint"] is None else f"{x['setpoint']:.{s.digits}f} {s.unit}"
        rows.append(dict(key=s.key, label=s.label, unit=s.unit, setpoint=sp,
                         optimal=fmt_band(*x["optimal"], s.digits, s.unit),
                         warn=fmt_band(*x["warn"], s.digits, s.unit) if s.kind == "sensor" else "—",
                         crit=fmt_band(*x["crit"], s.digits, s.unit) if s.kind == "sensor" else "—"))
    return rows


def markdown(p) -> str:
    """The per-parameter reference used in the README."""
    out = []
    for s, row in zip(SPECS, operating_table(p)):
        out += [f"#### {s.label} (`{s.key}`)", "",
                "| Item | Description |", "| --- | --- |",
                f"| Purpose | {s.purpose} |",
                f"| Setpoint (original optimum) | {row['setpoint']} |",
                f"| Normal operating range | {row['optimal']} |",
                f"| Warning / critical | {row['warn']} / {row['crit']} |",
                f"| Abnormal conditions | {s.abnormal} |",
                f"| Detection | {s.detect} |",
                f"| Corrective action | {s.correct} |",
                f"| Other parameters affected | {s.affects} |",
                f"| Correction verified by | {s.verify} |",
                f"| Restoration | {s.restore} |", ""]
    return "\n".join(out)


if __name__ == "__main__":      # python -m controller.spec  → prints the README section from the shipped defaults
    from backend.config import load_config
    print(markdown(load_config().policy))
