"""Central control and optimisation: one supervisor per node.

Data flow per telemetry frame
    Observation ──► diagnostics ──► root-cause analysis ──► demands (with priorities) ──► arbitration
                                                      └──► load ceilings (shed / predicted, probed release)
                ──► oscillation guard, slew and dwell limits ──► independent safety layer (last word)
                ──► Decision (fan target, load target, state, corrections, events)

The supervisor is pure: it sees an ``Observation`` and returns a ``Decision``. It knows nothing about the
simulator, MQTT, SQLite or the dashboard, so the identical object runs on simulated and physical nodes.

Priorities (lower number wins a conflict; on a tie a *maximum* limit beats a *minimum* demand)
    0  safety layer (applied last, cannot be outvoted)
    1  protection: thermal demand, fan-fault compensation, stalled-fan hold, restricted-path cap
    2  stability: ventilation (humidity), fan-power headroom
    3  optimisation: idle baseline
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .diagnostics import Diagnostics
from .pid import PID
from .safety import SafetyLayer
from .spec import BY_KEY, excursion, operating_table

CEILINGS = ("safety", "thermal", "power", "voltage")
ABNORMAL = ("WARNING", "CRITICAL", "FAULT")


@dataclass
class Observation:
    t: float
    v: dict                  # validated readings (None when the channel is not GOOD)
    f: dict                  # three-sample median of the same
    q: dict                  # channel quality
    st: dict                 # channel state from the detection layer
    slope: float | None      # temperature slope, degC/s
    rpm_ratio: float | None  # measured / expected RPM
    pwm: int                 # fan PWM currently applied (read back from the device)
    load: int                # load limit currently applied (read back)
    load_supported: bool
    local: str | None        # device-side protection label, if any
    mode: str                # AUTO | MANUAL
    manual_pwm: int | None = None
    manual_load: int | None = None
    thermal_open: bool = False
    integrity: list = field(default_factory=list)


def observe(frame: dict, row: dict, thermal_open: bool) -> Observation:
    a = frame["actuator"]
    return Observation(
        t=frame["t"], v=dict(frame["values"]), f=dict(frame["filtered"]), q=dict(frame["quality"]), st=dict(frame["states"]),
        slope=frame.get("slope_c_s"), rpm_ratio=frame.get("rpm_ratio"), pwm=a["fan_pwm_pct"],
        load=a.get("load_limit_pct", 100), load_supported=bool(a.get("load_supported", False)),
        local=a.get("local_override"), mode=row["mode"], manual_pwm=row.get("manual_pwm"),
        manual_load=row.get("manual_load"), thermal_open=thermal_open, integrity=list(frame.get("integrity_fault") or []))


@dataclass
class Demand:
    kind: str       # 'min' or 'max'
    value: float
    prio: int
    source: str
    why: str


@dataclass
class Decision:
    fan_pwm: int
    fan_reason: str
    fan_safety: bool = False
    fan_send: bool = False
    load_pct: int | None = None
    load_reason: str | None = None
    load_safety: bool = False
    load_send: bool = False
    label: str | None = None
    state: str = "NOMINAL"
    corrections: list = field(default_factory=list)
    causes: list = field(default_factory=list)
    events: list = field(default_factory=list)
    revert_manual: bool = False
    load_incident_kind: str | None = None

    def compact(self) -> dict:
        """Small record stored with every telemetry frame (history of what the controller was doing)."""
        return dict(state=self.state, fan=self.fan_pwm, load=self.load_pct, reason=self.fan_reason,
                    corrections=[c["id"] for c in self.corrections])


def _rs():
    return dict(clear_since=None, next_try=0.0, probe_until=None, probe_from=None, fails=0, last_shed=-1e9)


class Supervisor:
    def __init__(self, node_id: str, policy):
        self.id = node_id
        self.p = policy
        self.pid = PID(policy.gain, policy.ki, policy.kd, policy.pwm_max-policy.pwm_idle)
        self.safety = SafetyLayer(policy)
        self.diag = Diagnostics(policy)
        self.reset()

    # ------------------------------------------------------------------------------------------------ reset
    def reset(self):
        """Return every internal state variable to its power-on value (used by Reset Simulation)."""
        self.pid.configure(self.p.gain, self.p.ki, self.p.kd, self.p.pwm_max-self.p.pwm_idle)
        self.pid.reset()
        self.safety.reset()
        self.diag.reset()
        self.phase = "NOMINAL"
        self.phase_since = None
        self.stable_since = None
        self.episode = None                          # recovery episode bookkeeping
        self.ceil = {n: 100 for n in CEILINGS}
        self.rs = {n: _rs() for n in CEILINGS}
        self.t_prev = None
        self.last_dir = 0
        self.last_move_t = -1e9
        self.reversals = deque(maxlen=64)
        self.damped = False
        self.damp_since = None
        self.vent = dict(start=None, rh0=None, abandoned_until=0.0, mode=None)
        self.corr = {}
        self.causes = []
        self.conflicts = 0
        self.last_conflict = None
        self._conflict_sig = set()
        self.fan_target = None
        self.fan_cmd = None
        self.fan_cmd_next = None
        self.load_target = None
        self.last_load_target = None
        self.load_mismatch_since = None
        self.load_actuator_ok = True
        self.manual_since = None
        self.pwm_changed_t = -1e9
        self.last_pwm = None
        self.comm = dict(lost_since=None, losses=0, last_frame=None)
        self.last_obs = None
        self.last_decision = None
        self.exc = {}
        self.cooling_ineffective = False

    def set_policy(self, p):
        """Policy changed: keep state, retune. Integrator is clipped to the new range."""
        self.p = p
        self.safety.p = p
        self.diag.set_policy(p)
        self.pid.configure(p.gain*(0.6 if self.damped else 1), p.ki*(0.5 if self.damped else 1), p.kd*(0.5 if self.damped else 1),
                           p.pwm_max-p.pwm_idle)
        self.pid.integral = min(self.pid.integral, p.pwm_max-p.pwm_idle)

    # -------------------------------------------------------------------------------------------- comm / watchdog
    def comm_lost(self, t) -> list:
        if self.comm["lost_since"] is not None:
            return []
        self.comm["lost_since"] = t
        self.comm["losses"] += 1
        return [dict(type="WATCHDOG_TIMEOUT", detail=dict(last_frame=self.comm["last_frame"], action="Outputs held; the device runs its own protection"))]

    def comm_restored(self, t, obs=None) -> list:
        if self.comm["lost_since"] is None:
            return []
        gap = t-self.comm["lost_since"]
        self.comm["lost_since"] = None
        if obs is not None:                                    # bumpless re-entry: do not jump after the gap
            self.pid.track(max(0.0, obs.pwm-self.p.pwm_idle))
            self.last_dir = 0
        return [dict(type="WATCHDOG_RECOVERED", detail=dict(gap_s=round(gap, 1)))]

    # ------------------------------------------------------------------------------------------------ helpers
    def _state(self, obs, key):
        return obs.st.get(key, "NORMAL")

    def _abnormal(self, obs, *keys):
        return any(self._state(obs, k) in ("WARNING", "CRITICAL") for k in keys)

    def _event(self, ev, kind, **detail):
        ev.append(dict(type=kind, detail=detail))

    def _note(self, ev, key, param, actuator, action, exc, t):
        """Track a correction and its measured effectiveness."""
        c = self.corr.get(key)
        if c is None:
            c = self.corr[key] = dict(id=key, parameter=param, actuator=actuator, action=action, since=t, start_exc=max(exc, 1e-6),
                                      exc=exc, status="applied", seen=t, reported=None)
            self._event(ev, "CONTROL_ACTION", correction=key, parameter=param, actuator=actuator, action=action, excursion=round(exc, 3))
        c["action"], c["exc"], c["seen"] = action, exc, t
        age = t-c["since"]
        if exc <= 0.02:
            c["status"] = "effective"
        elif age < 3:
            c["status"] = "applied"
        elif exc <= 0.6*c["start_exc"]:
            c["status"] = "improving"
        elif age >= max(2*self.p.verify_s, 15) and exc >= 0.9*c["start_exc"]:
            c["status"] = "ineffective"
        else:
            c["status"] = "verifying"
        if c["status"] != c["reported"] and c["status"] in ("effective", "ineffective"):
            self._event(ev, "CORRECTION_" + c["status"].upper(), correction=key, parameter=param, after_s=round(age, 1), excursion=round(exc, 3))
            c["reported"] = c["status"]
        return c

    def _expire_corrections(self, ev, t):
        for key in [k for k, c in self.corr.items() if c["seen"] < t]:
            c = self.corr.pop(key)
            self._event(ev, "CORRECTION_ENDED", correction=key, parameter=c["parameter"], outcome=c["status"], duration_s=round(t-c["since"], 1))

    # ---------------------------------------------------------------------------------------- root-cause analysis
    def _classify(self, obs):
        p = self.p
        fan = None
        ratio = obs.rpm_ratio
        resp = self.diag.fan_response.get("status")
        if self._state(obs, "fan_rpm") == "CRITICAL":
            fan = "STALL"
        elif self._state(obs, "fan_rpm") == "WARNING":
            fan = "UNDERSPEED"
        if resp == "NO_RESPONSE":
            fan = "STUCK"
        blocked = (self._abnormal(obs, "airflow_m_s") and ratio is not None and ratio >= p.rpm_ratio_warn and fan is None)
        return fan, blocked

    def _analyse(self, obs, fan_class, blocked, sres):
        c, st = [], obs.st
        hot = self._abnormal(obs, "temperature_c") or self._state(obs, "trend") == "WARNING"
        if hot:
            if fan_class:
                c.append(dict(id="heat_fan_fault", cause=f"Heat with fan {fan_class.lower().replace('_', ' ')}", action="Compensate or hold the fan, shed load"))
            elif blocked:
                c.append(dict(id="heat_restricted_air", cause="Heat with restricted airflow", action="Cap fan boost, shed load if needed"))
            elif self._abnormal(obs, "power_w", "current_a"):
                c.append(dict(id="heat_electrical", cause="Heat from electrical overload", action="Shed load, add cooling"))
            else:
                c.append(dict(id="heat_load", cause="Heat load exceeds the current cooling", action="Raise fan (PID)"))
        if fan_class and not hot:
            c.append(dict(id="fan_fault", cause=f"Fan {fan_class.lower().replace('_', ' ')}", action="Compensate or hold the fan"))
        if blocked and not hot:
            c.append(dict(id="restricted_air", cause="Restricted airflow path", action="Cap fan boost"))
        if self._abnormal(obs, "power_w", "current_a") and not hot:
            c.append(dict(id="electrical_overload", cause="Electrical overload", action="Shed load"))
        if self._abnormal(obs, "voltage_v"):
            low = obs.v.get("voltage_v") is not None and obs.v["voltage_v"] < self.p.voltage_nominal
            c.append(dict(id="supply_voltage", cause="Supply sag under load" if low else "Supply over-voltage",
                          action="Shed load" if low else "Alarm only: cannot be corrected by control"))
        if self._abnormal(obs, "humidity_rh_pct"):
            high = obs.v.get("humidity_rh_pct") is not None and obs.v["humidity_rh_pct"] >= (self.p.humidity_low+self.p.humidity_high)/2
            c.append(dict(id="humidity_high" if high else "humidity_low", cause="Humidity above the band" if high else "Humidity below the band",
                          action="Ventilate (bounded)" if high else "Reduce ventilation while thermally safe"))
        for k, q in obs.q.items():
            if q not in ("GOOD", "UNAVAILABLE"):
                c.append(dict(id="sensor_" + k, cause=f"Sensor {k} {q.lower()}", action="Conservative handling; operator inspection"))
        if self.diag.fan_response.get("status") == "NO_RESPONSE":
            c.append(dict(id="fan_actuator", cause="Fan does not follow PWM changes", action="Alarm, shed load"))
        if self.diag.load_response.get("status") == "NO_RESPONSE" or not self.load_actuator_ok:
            c.append(dict(id="load_actuator", cause="Load limiter does not reduce power", action="Alarm; thermal and electrical protection escalate"))
        if self.diag.plausibility.get("power_vi_consistent") is False:
            c.append(dict(id="power_inconsistent", cause="Power does not match voltage × current", action="Use the larger reading; inspect sensors"))
        if sres.active or sres.label:
            c.append(dict(id="safety_" + sres.state.lower(), cause="; ".join(sres.reasons) or sres.state, action="Independent safety layer in command"))
        return c

    # ----------------------------------------------------------------------------------------------- arbitration
    def _resolve(self, mins, maxs):
        """Drop the lowest-priority party of every conflict (ties: the protective maximum wins)."""
        mins, maxs, dropped = list(mins), list(maxs), []
        while mins and maxs:
            lo_d = max(mins, key=lambda d: d.value)
            hi_d = min(maxs, key=lambda d: d.value)
            if lo_d.value <= hi_d.value:
                break
            loser = hi_d if lo_d.prio < hi_d.prio else lo_d
            (maxs if loser is hi_d else mins).remove(loser)
            dropped.append(dict(dropped=loser.source, kept=(lo_d if loser is hi_d else hi_d).source,
                                detail=f"{lo_d.source} wants ≥{lo_d.value:.0f}%, {hi_d.source} limits to ≤{hi_d.value:.0f}%"))
        lo = max([d.value for d in mins], default=None)
        hi = min([d.value for d in maxs], default=None)
        return lo, hi, dropped

    # ---------------------------------------------------------------------------------------------- main entry
    def decide(self, obs: Observation) -> Decision:
        p, t = self.p, obs.t
        ev: list = []
        dt = 1.0 if self.t_prev is None else min(max(t-self.t_prev, 0.05), p.stale_s)
        self.t_prev = t
        self.last_obs = obs
        self.comm["last_frame"] = t
        if self.last_pwm is None or obs.pwm != self.last_pwm:
            self.pwm_changed_t, self.last_pwm = t, obs.pwm

        sres = self.safety.check(obs, obs.pwm, obs.load, obs.load_supported, self.load_actuator_ok)
        ev += sres.events
        healthy = not sres.active and all(s in ("NORMAL", "UNAVAILABLE") for s in obs.st.values())
        ev += self.diag.update(obs, healthy, t-self.pwm_changed_t >= p.fan_settle_s+3)
        fan_class, blocked = self._classify(obs)
        self.causes = self._analyse(obs, fan_class, blocked, sres)
        self.exc = {k: excursion(k, obs.v.get(k), p) for k in ("temperature_c", "humidity_rh_pct", "airflow_m_s", "voltage_v", "current_a", "power_w")}
        manual = obs.mode == "MANUAL"

        # manual override watchdog: it never lasts forever
        revert = False
        if manual:
            self.manual_since = self.manual_since if self.manual_since is not None else t
            if p.manual_timeout_s and t-self.manual_since >= p.manual_timeout_s:
                revert = True
                self._event(ev, "MANUAL_EXPIRED", after_s=round(t-self.manual_since))
        else:
            self.manual_since = None

        self.fan_cmd_next = None
        fan_t, fan_reason, fan_limit = self._fan(obs, ev, sres, fan_class, blocked, manual, dt)
        load_t, load_reason, load_kind = self._load(obs, ev, sres, fan_class, blocked, manual, fan_limit)

        # ---- independent safety layer: final authority --------------------------------------------------------
        fan_safety = False
        if sres.fan_force is not None:
            fan_t, fan_reason, fan_safety = sres.fan_force, sres.label or "Safety", True
        elif sres.fan_floor is not None and fan_t < sres.fan_floor:
            fan_t, fan_reason, fan_safety = max(obs.pwm, sres.fan_floor), sres.label or "Safety", True
        fan_t = int(min(p.pwm_max, max(p.pwm_min, round(fan_t))))
        load_safety = False
        if load_t is not None and sres.load_ceiling is not None and load_t > sres.load_ceiling:
            load_t, load_reason, load_safety = sres.load_ceiling, sres.label or "Safety load limit", True
        if load_t is not None:
            load_t = int(min(100, max(0, round(load_t))))

        # ---- bookkeeping, state machine, commanding hints -------------------------------------------------------
        self._expire_corrections(ev, t)
        corrections = [dict(c) for c in self.corr.values()]
        self._phase(obs, ev, sres, corrections, fan_t, t)
        d = Decision(fan_pwm=fan_t, fan_reason=fan_reason, fan_safety=fan_safety, load_pct=load_t, load_reason=load_reason,
                     load_safety=load_safety, label=sres.label, state=self.phase, corrections=corrections, causes=self.causes,
                     events=ev, revert_manual=revert, load_incident_kind=load_kind)
        edge = fan_t in (p.pwm_min, p.pwm_idle, p.pwm_max)
        d.fan_send = fan_t != obs.pwm and (fan_safety or manual or abs(fan_t-obs.pwm) >= p.cmd_deadband_pct or edge)
        d.load_send = load_t is not None and obs.load_supported and load_t != obs.load
        if d.fan_send:
            self.diag.note_command()
        self.fan_target, self.load_target = fan_t, load_t
        self.fan_cmd = float(fan_t) if (fan_safety or manual) else self.fan_cmd_next
        self.last_decision = d
        return d

    # --------------------------------------------------------------------------------------------------- fan
    def _fan(self, obs, ev, sres, fan_class, blocked, manual, dt):
        p, t = self.p, obs.t
        cur, idle = obs.pwm, p.pwm_idle
        T = obs.f.get("temperature_c")
        raw_T = obs.v.get("temperature_c")
        emergency = sres.state in ("EMERGENCY", "SAFE_STATE", "FAILSAFE")
        # ------ manual: the operator owns the setpoint, safety still applies; PID follows so AUTO re-entry is bumpless
        if manual:
            goal = obs.manual_pwm if obs.manual_pwm is not None else cur
            delta = max(1, round(p.ramp_per_s*dt))
            self.pid.track(max(0.0, cur-idle))
            return max(p.pwm_min, min(p.pwm_max, max(cur-delta, min(cur+delta, goal)))), "Manual setpoint", p.pwm_max
        # ------ thermal PID ---------------------------------------------------------------------------------------
        if T is None or raw_T is None:
            return max(cur, sres.fan_floor or p.pwm_fallback), "Temperature sensor fallback", p.pwm_max
        e = T-p.setpoint_c
        band = p.temp_deadband_c
        e_shaped = 0.0 if abs(e) <= band else e-band if e > 0 else e+band
        corr = self.pid.update(e_shaped, dt, obs.slope)
        therm = idle+corr
        if self._state(obs, "trend") == "WARNING":
            therm = max(therm, idle+p.ramp_per_s)
        mins, maxs = [], []
        if corr > 0.5 or self._state(obs, "trend") == "WARNING":
            mins.append(Demand("min", therm, 1, "thermal", f"PID {corr:.1f} points above idle (error {e:+.2f} °C)"))
            self._note(ev, "thermal_fan", "temperature_c", "fan_pwm_pct", f"Fan {cur}% → PID demand {therm:.0f}%", max(self.exc["temperature_c"], 0.001), t)
        # fan-fault compensation / stall hold
        ratio = obs.rpm_ratio
        if fan_class == "UNDERSPEED" and ratio:
            comp = min(p.pwm_max, max(therm, idle)/max(ratio, 0.35))
            mins.append(Demand("min", comp, 1, "fan_compensation", f"Rotor at {ratio:.0%} of expected: boosting by the deficit"))
            self._note(ev, "fan_compensation", "fan_rpm", "fan_pwm_pct", f"Compensating under-speed (ratio {ratio:.2f}) → {comp:.0f}%", max(self.exc.get("temperature_c", 0), 0.05), t)
        if fan_class in ("STALL", "STUCK"):
            maxs.append(Demand("max", p.pwm_fallback, 1, "fan_hold", "Fan not responding: more PWM would only waste power"))
            self._note(ev, "fan_hold", "fan_rpm", "fan_pwm_pct", f"Fan {fan_class.lower()}: holding {p.pwm_fallback}% and shedding load", 1.0, t)
        if blocked:
            maxs.append(Demand("max", p.blocked_cap_pct, 1, "blocked_cap", "Restricted path: extra PWM adds little airflow"))
            self._note(ev, "blocked_cap", "airflow_m_s", "fan_pwm_pct", f"Intake restricted: fan capped at {p.blocked_cap_pct}%", max(self.exc["airflow_m_s"], 0.05), t)
        # humidity via ventilation
        self._humidity(obs, ev, mins, maxs, T, t, idle)
        # dependency guard: do not let lower-priority boosts push electrical power over its limit
        pw = obs.f.get("power_w")
        if pw is not None and p.fan_w_per_pct > 0:
            headroom = (p.power_warn-p.power_hyst-pw)/p.fan_w_per_pct
            maxs.append(Demand("max", cur+max(0.0, headroom), 2, "power_headroom", "Fan power would exceed the power recovery limit"))
        lo, hi, dropped = self._resolve(mins, maxs)
        signature = {(dr["dropped"], dr["kept"]) for dr in dropped}
        for dr in dropped:
            if (dr["dropped"], dr["kept"]) not in self._conflict_sig:      # report each distinct conflict once, not every tick
                self.conflicts += 1
                self.last_conflict = dr
                self._event(ev, "CONFLICT_RESOLVED", **dr)
        self._conflict_sig = signature
        # The idle baseline is only lowered by genuine reduction requests; the power-headroom guard limits boosts, not the baseline.
        hard_hi = min([d.value for d in maxs if d.source != "power_headroom"], default=None)
        base = idle if hard_hi is None else min(idle, hard_hi)
        target = base if lo is None else max(lo, base)
        fan_limit = min([d.value for d in maxs if d.source != "power_headroom"], default=p.pwm_max)
        fan_limit = max(p.pwm_min, min(p.pwm_max, fan_limit))
        target = max(p.pwm_min, min(p.pwm_max, target))
        # hold while a thermal incident is open (verification needs the response to persist)
        if obs.thermal_open and target < cur and not emergency:
            target = cur
        # Slew limits act on the last *commanded* value (not the applied reading) so slow releases accumulate
        # across the command dead-band instead of being swallowed by it.
        ref = self.fan_cmd if self.fan_cmd is not None and abs(self.fan_cmd-cur) <= max(10.0, 2*p.ramp_per_s) else float(cur)
        up = max(1.0, p.ramp_per_s*dt)
        down = max(1.0, p.ramp_per_s*dt/6)        # release is much slower than attack: the enclosure lags by ~10 s
        target = max(ref-down, min(ref+up, target))
        # dwell: no reversal until the last move has had time to act (a rising temperature always may raise the fan)
        direction = (target > ref+1e-9)-(target < ref-1e-9)
        dwell = p.min_dwell_s*(2 if self.damped else 1)
        urgent = direction > 0 and T >= p.temp_warn
        if direction and self.last_dir and direction != self.last_dir and t-self.last_move_t < dwell and not urgent:
            target, direction = ref, 0
        if direction:
            if self.last_dir and direction != self.last_dir:
                self.reversals.append(t)
            self.last_dir, self.last_move_t = direction, t
        self._oscillation(ev, t)
        self.fan_cmd_next = target
        reason = "Thermal control" if (mins or target > idle) else "Baseline"
        if lo is not None and any(d.source == "ventilation" for d in mins) and target >= idle:
            reason = "Ventilation (humidity)"
        return target, reason, fan_limit

    def _oscillation(self, ev, t):
        p = self.p
        recent = [x for x in self.reversals if t-x <= p.osc_window_s]
        if not self.damped and len(recent) >= p.osc_reversals:
            self.damped, self.damp_since = True, t
            self.pid.configure(p.gain*0.6, p.ki*0.5, p.kd*0.5)
            self._event(ev, "OSCILLATION_DAMPED", reversals=len(recent), window_s=p.osc_window_s, action="Loop gains reduced, dwell doubled")
        elif self.damped and not recent and t-self.damp_since >= 3*p.osc_window_s:
            self.damped, self.damp_since = False, None
            self.pid.configure(p.gain, p.ki, p.kd)
            self._event(ev, "OSCILLATION_CLEARED", action="Loop gains restored")

    def _humidity(self, obs, ev, mins, maxs, T, t, idle):
        p = self.p
        rh = obs.v.get("humidity_rh_pct")
        st = self._state(obs, "humidity_rh_pct")
        vent = self.vent
        if rh is None or st not in ("WARNING", "CRITICAL"):
            vent["start"] = vent["rh0"] = vent["mode"] = None
            return
        high = rh >= (p.humidity_low+p.humidity_high)/2
        mode = "high" if high else "low"
        if t < vent["abandoned_until"]:
            return                                          # boost was abandoned as ineffective; do not retry until the hold expires
        if vent["mode"] != mode or vent["start"] is None:
            vent.update(mode=mode, start=t, rh0=rh)         # new episode (also after an abandoned one expires)
        age = t-vent["start"]
        improved = (vent["rh0"]-rh) if high else (rh-vent["rh0"])
        if age >= p.vent_verify_s and improved < 1.0:
            vent["abandoned_until"] = t+300
            vent["start"] = None
            self._event(ev, "CORRECTION_INEFFECTIVE", correction="ventilation", parameter="humidity_rh_pct",
                        after_s=round(age), note="Beyond the authority of ventilation: needs a (de)humidifier or removal of the moisture source",
                        change_rh=round(-improved if high else improved, 2))
            return
        if high:
            excess = rh-(p.humidity_high-p.humidity_hyst)
            want = min(float(p.vent_cap_pct), idle+p.vent_gain*max(0.0, excess))
            mins.append(Demand("min", want, 2, "ventilation", f"Humidity {rh:.1f}% above band: bounded ventilation"))
            self._note(ev, "ventilation", "humidity_rh_pct", "fan_pwm_pct", f"Ventilating → {want:.0f}% for {rh:.1f} %RH", max(self.exc["humidity_rh_pct"], 0.001), t)
        else:
            margin = T is not None and T <= p.setpoint_c-1.0 and (obs.slope is None or obs.slope <= 0.005)
            if margin:
                maxs.append(Demand("max", max(p.pwm_min, idle-10), 2, "dry_air_reduction", "Humidity below band: less air exchange while temperature has margin"))
                self._note(ev, "dry_air_reduction", "humidity_rh_pct", "fan_pwm_pct", f"Reducing ventilation to ≤{max(p.pwm_min, idle-10)}%", max(self.exc["humidity_rh_pct"], 0.001), t)

    # -------------------------------------------------------------------------------------------------- load
    def _load(self, obs, ev, sres, fan_class, blocked, manual, fan_limit):
        p, t = self.p, obs.t
        if not obs.load_supported:
            return None, None, None
        T = obs.f.get("temperature_c")
        pw, cu, vo = obs.f.get("power_w"), obs.f.get("current_a"), obs.f.get("voltage_v")
        # a load limiter that acknowledges but does nothing must not be relied on
        load_trip = bool(obs.local) and str(obs.local).endswith("load trip")      # only the load guard explains a load mismatch (a thermal fan override does not)
        mism = obs.load != self.last_load_target and self.last_load_target is not None and not load_trip
        self.load_mismatch_since = (self.load_mismatch_since or t) if mism else None
        if (self.diag.load_response.get("status") == "NO_RESPONSE") or (self.load_mismatch_since and t-self.load_mismatch_since > 8):
            if self.load_actuator_ok:
                self.load_actuator_ok = False
                self._event(ev, "ACTUATOR_FAULT", actuator="load", detail="Load limit read back does not follow the command")
        elif self.load_actuator_ok is False and self.diag.load_response.get("status") == "OK" and not mism:
            self.load_actuator_ok = True
            self._event(ev, "ACTUATOR_RECOVERED", actuator="load")
        # safety ceiling follows the independent layer; it is released gradually like the others
        if sres.load_ceiling is not None:
            self.ceil["safety"] = min(self.ceil["safety"], sres.load_ceiling)
        kind = None
        if not manual:
            settle = max(2, p.fan_settle_s)
            applied_ok = self.load_actuator_ok
            # --- electrical: scale the ceiling so the next sample lands inside the recovery limit
            if applied_ok and self._abnormal(obs, "power_w", "current_a") and t-self.rs["power"]["last_shed"] >= settle:
                ratios = []
                if pw: ratios.append((p.power_warn-p.power_hyst-3.0)/pw)
                if cu: ratios.append((p.current_warn-p.current_hyst-0.2)/cu)
                if ratios:
                    new = max(p.load_min_pct, int(obs.load*min(ratios)))
                    if new < self.ceil["power"]:
                        self._shed(ev, "power", new, f"{'power' if pw else 'current'} over limit", t)
                        kind = "power" if self._abnormal(obs, "power_w") else "current"
            # --- voltage sag
            if applied_ok and self._abnormal(obs, "voltage_v") and vo is not None and vo < p.voltage_nominal and t-self.rs["voltage"]["last_shed"] >= settle:
                step = 10 if self._state(obs, "voltage_v") == "CRITICAL" else 5
                new = max(p.load_min_pct, min(self.ceil["voltage"], obs.load)-step)
                if new < self.ceil["voltage"]:
                    self._shed(ev, "voltage", new, "supply sag", t)
                    kind = "voltage"
            # --- thermal: only when cooling cannot do the job
            exhausted = obs.pwm >= fan_limit-2 or fan_class in ("STALL", "STUCK") or self._corr_status("thermal_fan") == "ineffective"
            if applied_ok and T is not None and T >= p.temp_warn and exhausted and (obs.slope is None or obs.slope >= -0.01) \
                    and t-self.rs["thermal"]["last_shed"] >= settle:
                step = 10 if T >= p.temp_crit else 5
                new = max(p.load_min_pct, min(self.ceil["thermal"], obs.load)-step)
                if new < self.ceil["thermal"]:
                    self._shed(ev, "thermal", new, "cooling exhausted", t)
            # --- gradual, predicted, probed release
            self._release_all(obs, ev, sres, fan_limit, t)
        # corrections for the dashboard
        shed = {n: c for n, c in self.ceil.items() if c < 100}
        names = dict(power=("power_w", "Electrical load"), voltage=("voltage_v", "Supply sag"), thermal=("temperature_c", "Heat"), safety=("temperature_c", "Safety"))
        for n, c in shed.items():
            param = names[n][0]
            self._note(ev, "load_" + n, param, "load_limit_pct", f"{names[n][1]}: load limited to {c}%",
                       self.exc.get(param, 0.0) if n != "safety" else 0.0, t)
        target = min([100]+list(self.ceil.values()))
        if manual and obs.manual_load is not None:
            target = obs.manual_load
        elif manual:
            target = obs.load
        reason = "Load limit" if target < 100 else "Full load"
        self.last_load_target = int(round(target))
        return target, reason, kind

    def _corr_status(self, key):
        c = self.corr.get(key)
        return c["status"] if c else None

    def _shed(self, ev, name, new, why, t):
        old = self.ceil[name]
        self.ceil[name] = int(new)
        self.rs[name]["last_shed"] = t
        self.rs[name]["clear_since"] = None
        self.rs[name]["probe_until"] = None
        self._event(ev, "LOAD_SHED", ceiling=name, frm=old, to=int(new), reason=why)

    def _release_all(self, obs, ev, sres, fan_limit, t):
        p = self.p
        T = obs.f.get("temperature_c")
        pw, cu, vo = obs.f.get("power_w"), obs.f.get("current_a"), obs.f.get("voltage_v")
        step = p.restore_step_pct
        cool = T is not None and T <= p.temp_warn-2*p.temp_hyst and (obs.slope is None or obs.slope <= 0.01) and obs.pwm <= fan_limit-15

        def elec_ok(new):
            load = max(obs.load, 1)
            if obs.load <= 1:
                return pw is not None
            ok = True
            if pw is not None:
                ok &= pw*new/load <= p.power_warn-p.power_hyst-2.0
            if cu is not None:
                ok &= cu*new/load <= p.current_warn-p.current_hyst-0.1
            return ok and (pw is not None or cu is not None)

        def volt_ok(new):
            if vo is None:
                return False
            if obs.load <= 1 or vo >= p.voltage_nominal-0.05:
                return vo >= p.voltage_low+2*p.voltage_hyst
            sag = (p.voltage_nominal-vo)*new/obs.load
            return p.voltage_nominal-sag >= p.voltage_low+2*p.voltage_hyst

        norm = lambda *k: all(self._state(obs, x) == "NORMAL" for x in k)
        specs = {
            "power": (norm("power_w", "current_a"), elec_ok, self._abnormal(obs, "power_w", "current_a")),
            "voltage": (norm("voltage_v"), volt_ok, self._abnormal(obs, "voltage_v")),
            "thermal": (norm("temperature_c") and cool, lambda new: cool, self._abnormal(obs, "temperature_c")),
            "safety": (sres.load_ceiling is None and not sres.active and cool, lambda new: cool and (obs.load <= 1 or elec_ok(new) or pw is None), False),
        }
        for name, (clear, predicted, violated) in specs.items():
            cur, r = self.ceil[name], self.rs[name]
            if cur >= 100:
                r.update(clear_since=None, probe_until=None, fails=0)
                continue
            if r["probe_until"] is not None:
                if violated:                                           # the probe step recreated the problem: revert, back off
                    self.ceil[name] = r["probe_from"]
                    r["fails"] += 1
                    r["probe_until"] = None
                    r["next_try"] = t+min(300.0, p.restore_hold_s*(2**r["fails"]))
                    r["clear_since"] = None
                    self._event(ev, "RESTORE_REVERTED", ceiling=name, back_to=r["probe_from"], failures=r["fails"], retry_in_s=round(r["next_try"]-t))
                    continue
                if t >= r["probe_until"]:
                    r["probe_until"] = None
            if not clear:
                r["clear_since"] = None
                continue
            r["clear_since"] = r["clear_since"] if r["clear_since"] is not None else t
            new = min(100, cur+step)
            if r["probe_until"] is None and t-r["clear_since"] >= p.restore_hold_s and t >= r["next_try"] and predicted(new):
                r["probe_from"], self.ceil[name], r["probe_until"], r["next_try"] = cur, new, t+p.restore_interval_s, t+p.restore_interval_s
                self._event(ev, "RESTORE_STEP", ceiling=name, frm=cur, to=new, verified_by="prediction, then probe")

    # ------------------------------------------------------------------------------------- state machine / recovery
    def _distance(self, obs):
        p = self.p
        T = obs.f.get("temperature_c")
        d = (100-min(self.ceil.values()))/100
        if T is not None:
            d += max(0.0, T-p.setpoint_c)/max(1e-6, p.temp_warn-p.setpoint_c)
        d += sum(v for k, v in self.exc.items() if k != "temperature_c")
        return d

    def _phase(self, obs, ev, sres, corrections, fan_t, t):
        p = self.p
        T = obs.f.get("temperature_c")
        abnormal = sres.active or any(s in ABNORMAL for s in obs.st.values())
        shed = any(c < 100 for c in self.ceil.values())
        limited = shed and any(r["fails"] >= 3 for r in self.rs.values())
        ramping = fan_t != obs.pwm
        settled_t = T is None or abs(T-p.setpoint_c) <= p.temp_deadband_c+0.2 or self.pid.terms["out"] <= 0.5
        fan_busy = ramping or not settled_t
        if sres.state in ("SAFE_STATE", "FAILSAFE", "EMERGENCY"):
            new = sres.state
        elif abnormal:
            new = "CORRECTING" if corrections else "ALERT"
        elif shed:
            new = "DEGRADED" if limited else "RECOVERING"
        elif fan_busy and self.phase not in ("NOMINAL", "STABILIZING"):
            new = "RECOVERING"
        elif self.phase in ("NOMINAL",):
            new = "NOMINAL"
        else:
            new = "STABILIZING"
        # transitions
        if new == "STABILIZING":
            self.stable_since = self.stable_since if self.stable_since is not None else t
            if t-self.stable_since >= p.stable_window_s:
                new = "NOMINAL"
        else:
            self.stable_since = None
        if new != self.phase:
            old = self.phase
            self._event(ev, "CONTROL_STATE", frm=old, to=new)
            if new in ("CORRECTING", "ALERT", "EMERGENCY", "SAFE_STATE", "FAILSAFE") and self.episode is None:
                self.episode = dict(start=t, peak=self._distance(obs), recovery_start=None)
            if new in ("RECOVERING", "DEGRADED") and self.episode and self.episode["recovery_start"] is None:
                self.episode["recovery_start"] = t
                self._event(ev, "RECOVERY_STARTED", after_s=round(t-self.episode["start"], 1), distance=round(self._distance(obs), 3))
            if new == "NOMINAL" and self.episode:
                self._event(ev, "RECOVERY_COMPLETE", total_s=round(t-self.episode["start"], 1),
                            recovery_s=round(t-(self.episode["recovery_start"] or t), 1),
                            note="All parameters inside their recovery bands for the stability window")
                self.episode = None
            self.phase, self.phase_since = new, t
        if self.episode:
            self.episode["peak"] = max(self.episode["peak"], self._distance(obs))

    def recovery(self):
        o = self.last_obs
        if o is None:
            return dict(phase=self.phase, progress=1.0)
        prog = 1.0
        if self.episode and self.phase in ("CORRECTING", "ALERT", "RECOVERING", "DEGRADED", "EMERGENCY", "FAILSAFE", "SAFE_STATE"):
            peak = max(self.episode["peak"], 1e-6)
            prog = max(0.0, min(1.0, 1-self._distance(o)/peak))
            if self.phase in ("EMERGENCY", "SAFE_STATE", "FAILSAFE"):
                prog = 0.0
        stable = 0.0
        if self.phase == "STABILIZING" and self.stable_since is not None:
            stable = min(1.0, (o.t-self.stable_since)/max(1, self.p.stable_window_s))
        elif self.phase == "NOMINAL":
            stable = 1.0
        return dict(phase=self.phase, since=self.phase_since, progress=prog, stable_fraction=stable,
                    ceilings={n: dict(limit=self.ceil[n], restore_failures=self.rs[n]["fails"],
                                      probing=self.rs[n]["probe_until"] is not None) for n in CEILINGS},
                    fan_baseline=self.p.pwm_idle, load_baseline=100,
                    episode_started=self.episode["start"] if self.episode else None)

    # -------------------------------------------------------------------------------------------- operator hooks
    def clear_safe_state(self):
        if self.last_obs is None:
            return False, "No telemetry yet"
        ok, why = self.safety.clear(self.last_obs)
        if ok:
            self.pid.reset()
            for n in CEILINGS:
                self.rs[n] = _rs()
        return ok, why

    # ------------------------------------------------------------------------------------------------- snapshot
    def snapshot(self, now: float | None = None) -> dict:
        p, o = self.p, self.last_obs
        out = dict(node=self.id, state=self.phase, since=self.phase_since, damped=self.damped, policy_setpoint_c=p.setpoint_c)
        if o is None:
            return out | dict(parameters=[], corrections=[], causes=[], recovery=self.recovery(), safety=dict(state="NORMAL"),
                              diagnostics={}, maintenance=self.diag.maintenance(), performance=self.diag.performance(now or 0))
        rows = []
        corrected = {}
        for c in self.corr.values():
            corrected.setdefault(c["parameter"], []).append(c)
        table = {r["key"]: r for r in operating_table(p)}
        vals = dict(o.v)
        vals["fan_pwm_pct"], vals["load_limit_pct"] = o.pwm, (o.load if o.load_supported else None)
        for s in BY_KEY.values():
            k = s.key
            r = table[k]
            state = o.st.get(k, "NORMAL") if s.kind == "sensor" else "NORMAL"
            if k == "fan_pwm_pct":
                adjusted = abs(o.pwm-p.pwm_idle) >= 3
            elif k == "load_limit_pct":
                adjusted = o.load < 100
            else:
                adjusted = k in corrected
            if k == "load_limit_pct" and not o.load_supported:
                state = "UNAVAILABLE"
            cs = corrected.get(k, [])
            if k == "fan_pwm_pct":
                cs = [c for c in self.corr.values() if c["actuator"] == "fan_pwm_pct"]
            if k == "load_limit_pct":
                cs = [c for c in self.corr.values() if c["actuator"] == "load_limit_pct"]
            rows.append(dict(key=k, label=s.label, unit=s.unit, kind=s.kind, digits=s.digits, value=vals.get(k), filtered=o.f.get(k),
                             quality=o.q.get(k, "GOOD"), state=state, setpoint=r["setpoint"], optimal=r["optimal"], warn=r["warn"], crit=r["crit"],
                             adjusted=adjusted, corrections=[dict(id=c["id"], action=c["action"], status=c["status"]) for c in cs],
                             safety_critical=s.safety_critical))
        restore = {n: dict(limit=self.ceil[n], failures=self.rs[n]["fails"]) for n in CEILINGS}
        diag = dict(
            trends={k: v for k, v in self.diag.trends.items()},
            fan_response=self.diag.fan_response, load_response=self.diag.load_response, load_actuator_ok=self.load_actuator_ok,
            plausibility=self.diag.plausibility,
            pid=dict(self.pid.terms, integral=self.pid.integral, kp=self.pid.kp, ki=self.pid.ki, kd=self.pid.kd),
            oscillation=dict(damped=self.damped, reversals_recent=len([x for x in self.reversals if o.t-x <= p.osc_window_s]),
                             limit=p.osc_reversals, window_s=p.osc_window_s),
            conflicts=dict(total=self.conflicts, last=self.last_conflict),
            watchdog=dict(last_frame=self.comm["last_frame"], losses=self.comm["losses"], lost_since=self.comm["lost_since"],
                          timeout_s=p.stale_s),
            ventilation=dict(mode=self.vent["mode"], abandoned_until=self.vent["abandoned_until"] if self.vent["abandoned_until"] > o.t else None),
            sensor_quality={k: v for k, v in o.q.items() if v != "GOOD"})
        sr = self.safety.latched
        safety = dict(state=self.last_decision.state if self.last_decision and self.last_decision.state in ("SAFE_STATE", "FAILSAFE", "EMERGENCY") else "NORMAL",
                      latched=sr, since=self.safety.latched_since, label=self.last_decision.label if self.last_decision else None)
        return dict(node=self.id, state=self.phase, since=self.phase_since, damped=self.damped, t=o.t, mode=o.mode, policy_setpoint_c=p.setpoint_c,
                    fan=dict(now=o.pwm, target=self.fan_target, baseline=p.pwm_idle, min=p.pwm_min, max=p.pwm_max),
                    load=dict(now=o.load if o.load_supported else None, target=self.load_target, baseline=100, supported=o.load_supported,
                              min=p.load_min_pct, ceilings=restore),
                    parameters=rows, corrections=[dict(c) for c in self.corr.values()], causes=self.causes,
                    recovery=self.recovery(), safety=safety, diagnostics=diag, maintenance=self.diag.maintenance(),
                    performance=self.diag.performance(o.t), setpoint_c=p.setpoint_c)
