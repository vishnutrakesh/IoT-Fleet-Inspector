"""Independent safety supervisor.

This module is the last word on actuator outputs. It reads only measurements and the node policy, keeps its own
timers, and is applied *after* the optimiser, so no optimisation or tuning error can weaken it. The ESP32
firmware implements the same rules locally (``firmware/esp32_node/include/policy.h``) so protection survives
loss of the backend.

States
  NORMAL      no restriction
  EMERGENCY   critical temperature: fan forced to maximum, released with hysteresis
  FAILSAFE    safety cannot be assured (temperature unmeasurable for too long): fan maximum, load minimum.
              Non-latching: recovers automatically, through gradual restoration, once the cause clears.
  SAFE_STATE  latched shutdown: fan maximum, load zero. Needs an explicit operator clear.
"""
from __future__ import annotations

from dataclasses import dataclass, field

LABEL_EMERGENCY = "Emergency thermal protection"
LABEL_SENSOR = "Temperature sensor fallback"
LABEL_SAFE = "Safe state (latched)"
LABEL_FAILSAFE = "Fail-safe (temperature unmeasurable)"


@dataclass
class SafetyResult:
    state: str = "NORMAL"
    label: str | None = None
    fan_force: int | None = None          # exact fan value, overrides everything
    fan_floor: int | None = None          # fan may not go below this
    load_ceiling: int | None = None       # load limit may not exceed this
    latched: str | None = None
    reasons: list = field(default_factory=list)
    events: list = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.state != "NORMAL"


class SafetyLayer:
    HARD_ELECTRICAL = 1.25        # multiple of the critical limit that trips the safe state
    TRIP_SAMPLES = 3

    def __init__(self, policy):
        self.p = policy
        self.reset()

    def reset(self):
        self.latched = None
        self.latched_since = None
        self.emergency = False
        self._over_shutdown = None
        self._crit_exhausted = None
        self._temp_lost = None
        self._elec = 0
        self._ovp = 0

    # -- persistence of the latch across restarts ----------------------------------------------------------
    def restore_latch(self, reason: str, since: float):
        self.latched, self.latched_since = reason, since

    def _latch(self, reason, t, res):
        if self.latched is None:
            self.latched, self.latched_since = reason, t
            res.events.append(dict(type="SAFE_STATE_ENTERED", detail=dict(reason=reason)))

    def check(self, obs, fan_applied: int, load_applied: int, load_supported: bool, load_actuator_ok: bool = True) -> SafetyResult:
        p, t = self.p, obs.t
        res = SafetyResult()
        v = obs.v
        temp = v.get("temperature_c")
        temp_ok = temp is not None and not obs.integrity
        # ---- thermal ----------------------------------------------------------------------------------------
        if temp_ok:
            self._temp_lost = None
            if temp >= p.temp_crit or obs.local == LABEL_EMERGENCY:
                self.emergency = True
            elif temp <= p.temp_warn-p.temp_hyst:
                self.emergency = False
            if temp >= p.temp_shutdown_c:
                self._over_shutdown = self._over_shutdown if self._over_shutdown is not None else t
                if t-self._over_shutdown >= p.shutdown_hold_s:
                    self._latch(f"Over-temperature shutdown ({temp:.1f} °C ≥ {p.temp_shutdown_c:.0f} °C)", t, res)
            else:
                self._over_shutdown = None
            exhausted = temp >= p.temp_crit and fan_applied >= p.pwm_max-2 and (not load_supported or not load_actuator_ok or load_applied <= p.load_min_pct+2)
            if exhausted:
                self._crit_exhausted = self._crit_exhausted if self._crit_exhausted is not None else t
                if t-self._crit_exhausted >= p.crit_hold_s:
                    self._latch(f"Critical temperature persists for {p.crit_hold_s}s with maximum cooling and minimum load", t, res)
            else:
                self._crit_exhausted = None
        else:
            self._over_shutdown = self._crit_exhausted = None
            self._temp_lost = self._temp_lost if self._temp_lost is not None else t
        # ---- electrical hard limits ---------------------------------------------------------------------------
        i, pw, volt = v.get("current_a"), v.get("power_w"), v.get("voltage_v")
        hard = (i is not None and i >= p.current_crit*self.HARD_ELECTRICAL) or (pw is not None and pw >= p.power_crit*self.HARD_ELECTRICAL)
        self._elec = self._elec+1 if hard else 0
        if self._elec >= self.TRIP_SAMPLES:
            self._latch("Electrical hard limit exceeded (current or power ≥ 125% of critical)", t, res)
        self._ovp = self._ovp+1 if volt is not None and volt >= p.voltage_high_crit else 0
        if self._ovp >= self.TRIP_SAMPLES:
            self._latch(f"Supply over-voltage ({volt:.2f} V) cannot be corrected by control", t, res)
        # ---- outputs -----------------------------------------------------------------------------------------------
        if self.latched:
            res.state, res.label = "SAFE_STATE", LABEL_SAFE
            res.fan_force, res.load_ceiling = p.pwm_max, 0
            res.latched = self.latched
            res.reasons.append(self.latched)
            return res
        if not temp_ok:
            res.fan_floor = p.pwm_fallback
            res.load_ceiling = p.load_fallback_pct
            res.state, res.label = "NORMAL", LABEL_SENSOR
            res.reasons.append("Temperature is not measurable: conservative cooling and reduced load")
            if self._temp_lost is not None and t-self._temp_lost >= p.sensor_loss_s:
                res.state, res.label = "FAILSAFE", LABEL_FAILSAFE
                res.fan_force, res.load_ceiling = p.pwm_max, p.load_min_pct
                res.reasons.append(f"No valid temperature for {p.sensor_loss_s}s")
            return res
        if self.emergency:
            res.state, res.label, res.fan_force = "EMERGENCY", LABEL_EMERGENCY, p.pwm_max
            res.reasons.append(f"Temperature {temp:.1f} °C at or above the critical limit")
        if volt is not None and volt <= p.voltage_low_crit:
            res.load_ceiling = p.load_min_pct
            res.reasons.append("Critical under-voltage: load minimised")
        return res

    # -- operator clear --------------------------------------------------------------------------------------
    def clear(self, obs) -> tuple[bool, str]:
        """Release the latch only when the cause has demonstrably gone. Auto-clearing is never done."""
        if not self.latched:
            return True, "No safe state is latched"
        p, v = self.p, obs.v
        temp = v.get("temperature_c")
        if temp is None or obs.integrity:
            return False, "Temperature is not measurable"
        if temp > p.temp_warn-p.temp_hyst:
            return False, f"Temperature {temp:.1f} °C is not below {p.temp_warn-p.temp_hyst:.1f} °C"
        i, pw, volt = v.get("current_a"), v.get("power_w"), v.get("voltage_v")
        if i is not None and i >= p.current_warn:
            return False, "Current is still above its warning limit"
        if pw is not None and pw >= p.power_warn:
            return False, "Power is still above its warning limit"
        if volt is not None and not p.voltage_low <= volt <= p.voltage_high:
            return False, "Supply voltage is outside its band"
        self.latched = self.latched_since = None
        self._over_shutdown = self._crit_exhausted = None
        self._elec = self._ovp = 0
        self.emergency = temp > p.temp_warn-p.temp_hyst
        return True, "Latched safe state cleared by operator"
