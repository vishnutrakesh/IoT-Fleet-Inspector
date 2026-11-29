"""Device runtime: the loop that lives next to the sensors and actuators.

It is deliberately independent of the backend. Even if the backend, the network or the supervisor is gone, this
loop alone keeps the hardware inside its limits (local protection, sensor-fallback, comm-fallback). It validates
every command itself, verifies its own actuators, and reports through the same wire contract the ESP32 firmware
uses - so the backend runs identical control logic for simulated and physical nodes.
"""
import json
import math
from collections import deque
from datetime import datetime, timezone
from uuid import uuid4

# Plausible physical span per channel. Outside it a reading is a sensor fault, not data.
SPAN = dict(temperature_c=(-40, 125), humidity_rh_pct=(0, 100), airflow_m_s=(0, 50), voltage_v=(0, 60),
            current_a=(-5, 60), power_w=(0, 2000), fan_rpm=(0, 40000))


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class DeviceRuntime:
    def __init__(self, node_id, policy, sensors, fan, load, link, boot_id=None):
        self.id, self.p = node_id, policy
        self.sensors, self.fan, self.load, self.link = sensors, fan, load, link
        self.boot = boot_id or uuid4().hex[:16]
        self.seq = 0
        self.requested = policy.pwm_idle           # last accepted backend fan request
        self.load_req = 100
        self.mode = "AUTO"
        self.override = None
        self.load_trip = None
        self.last_cmd_issued = -math.inf
        self.last_load_issued = -math.inf
        self.last_backend = None                   # last time a valid backend command / ack-able message arrived
        self.applied = {}                          # idempotence: command id -> ack
        self.hist = {k: deque(maxlen=40) for k in SPAN}
        self.sensor_faults = set()
        self.events = []                           # device events emitted this tick (sent as DEVICE_EVENT)
        self.fan_fault = None
        self._fan_bad_since = None
        self.last_current = 0.0
        self.started = None

    # ------------------------------------------------------------------------------------------------ sensing
    def _validate(self, raw, now):
        """Per-channel fault detection: disconnected, out of physical span, non-numeric, or frozen."""
        clean, faults = {}, set()
        for ch, (lo, hi) in SPAN.items():
            v = raw.get(ch)
            ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi
            if not ok:
                faults.add(ch)
                clean[ch] = None if v is None else v
                continue
            h = self.hist[ch]
            h.append((now, v))
            # temperature and voltage always carry measurement noise; an exactly repeating value for the whole
            # window means the converter or wire is stuck.
            if ch in ("temperature_c", "voltage_v", "humidity_rh_pct") and len(h) >= 30 and now - h[0][0] >= 25 and len({x[1] for x in h}) == 1:
                faults.add(ch)
            clean[ch] = v
        new = faults - self.sensor_faults
        gone = self.sensor_faults - faults
        for ch in sorted(new):
            self.events.append(f"sensor fault: {ch}")
        for ch in sorted(gone):
            self.events.append(f"sensor recovered: {ch}")
        self.sensor_faults = faults
        return clean

    # ---------------------------------------------------------------------------------------------- protection
    def _protect(self, now, v):
        p = self.p
        temp = v.get("temperature_c")
        temp_bad = "temperature_c" in self.sensor_faults
        online = self.last_backend is not None and now - self.last_backend < p.stale_s
        if not temp_bad and temp is not None and (temp >= p.temp_crit or (self.override == "Emergency thermal protection" and temp > p.temp_warn - p.temp_hyst)):
            self.override, duty = "Emergency thermal protection", p.pwm_max
        elif temp_bad or not online:
            self.override = "Temperature sensor fallback" if temp_bad else "Local connectivity fallback"
            duty = max(self.fan.duty, self.requested, p.pwm_fallback)
        else:
            self.override, duty = None, min(p.pwm_max, max(p.pwm_min, self.requested))
        self.fan.set_duty(duty)
        cur = v.get("current_a")
        if temp is not None and not temp_bad and temp >= p.temp_shutdown_c:
            self.load_trip = "Over-temperature load trip"
        elif cur is not None and cur >= p.current_crit * 1.3:
            self.load_trip = "Over-current load trip"
        elif self.load_trip and temp is not None and not temp_bad and temp <= p.temp_warn and (cur is None or cur < p.current_crit):
            self.load_trip = None            # released only on a valid reading; an unreadable sensor keeps the trip (as the firmware does)
        if not self.load.supported:
            return
        if self.load_trip == "Over-temperature load trip":
            self.load.set_limit(0)
        elif self.load_trip:
            self.load.set_limit(min(self.load_req, p.load_min_pct))
        elif temp_bad:
            self.load.set_limit(min(self.load_req, p.load_fallback_pct))
        else:
            self.load.set_limit(self.load_req)

    def _verify_actuator(self, now, v):
        """The device checks its own fan: a driven fan that does not spin is reported, not assumed healthy."""
        rpm, duty = v.get("fan_rpm"), self.fan.duty
        expected = self.p.rated_rpm * duty / 100
        bad = rpm is not None and duty >= 30 and rpm < 0.25 * expected
        if bad:
            self._fan_bad_since = self._fan_bad_since or now
            if now - self._fan_bad_since >= 6 and not self.fan_fault:
                self.fan_fault = "no tach response"
                self.events.append(f"fan actuator fault: {duty}% commanded, {rpm:.0f} rpm measured")
        else:
            if self.fan_fault:
                self.events.append("fan actuator recovered")
            self._fan_bad_since, self.fan_fault = None, None

    # ----------------------------------------------------------------------------------------------- commands
    def _handle(self, cmd, now):
        key = str(cmd.get("command_id"))
        p = self.p
        load = cmd.get("action") == "SET_LOAD_LIMIT"
        target = cmd.get("target_load_pct" if load else "target_pwm_pct")
        err = None
        try:
            issued = datetime.fromisoformat(cmd["issued_at"].replace("Z", "+00:00")).timestamp()
            expires = datetime.fromisoformat(cmd["expires_at"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError, AttributeError):
            issued, expires, err = 0, 0, "malformed command"
        if err is None and (cmd.get("node_id") != self.id or expires <= now or issued > now + 2):
            err = "wrong node or outside command lifetime"
        elif err is None and not isinstance(target, int):
            err = "malformed command"
        elif err is None and load and not self.load.supported:
            err = "no load actuator"
        elif err is None and not load and not p.pwm_min <= target <= p.pwm_max:
            err = "outside device bounds"
        elif err is None and load and not 0 <= target <= 100:
            err = "outside device bounds"
        elif err is None and not load and self.override and target < self.fan.duty:
            err = "local protection active"
        elif err is None and load and self.load_trip and target > self.load.limit:
            err = "local protection active"
        if err is None and key in self.applied:
            return self.applied[key]
        if err is None and issued < (self.last_load_issued if load else self.last_cmd_issued):
            err = "superseded command"
        if err is None:
            self.last_backend = now
            if load:
                self.last_load_issued, self.load_req = issued, target
            else:
                self.last_cmd_issued, self.requested, self.mode = issued, target, cmd.get("mode", "AUTO")
            self._protect(now, {k: (h[-1][1] if h else None) for k, h in self.hist.items()})
        ack = dict(schema_version="1.0", node_id=self.id, command_id=key, accepted=err is None, applied_pwm_pct=int(self.fan.duty),
                   fan_rpm=round(self.fan.tach_rpm(now)), timestamp=iso(now), reason=err or "applied")
        if self.load.supported:
            ack["applied_load_pct"] = int(self.load.limit)
        if err is None:
            self.applied[key] = ack
            if len(self.applied) > 64:
                self.applied.pop(next(iter(self.applied)))
        return ack

    # ------------------------------------------------------------------------------------------------- loop
    def tick(self, now):
        """One sample period: read, protect, serve commands, report. Returns the telemetry dict that was sent."""
        self.events = []
        self.started = self.started or now
        raw = self.sensors.read(now)
        clean = self._validate(raw, now)
        while (cmd := self.link.poll_command()) is not None:
            self.link.send_ack(self._handle(cmd, now))
        if self.last_backend is None:
            self.last_backend = now                       # grace period from boot, then the fallback applies
        if self.link.connected() and self.link.last_rx is not None:
            self.last_backend = max(self.last_backend, self.link.last_rx)   # any backend traffic (beacon or command) is liveness
        self._protect(now, clean)
        self._verify_actuator(now, clean)
        self.seq += 1
        sensors = {k: raw.get(k) for k in SPAN}
        faults = sorted(self.sensor_faults)
        msg = dict(schema_version="1.0", node_id=self.id, source="physical", boot_id=self.boot, timestamp=iso(now), sequence=self.seq,
                   sensors=sensors,
                   actuator=dict(fan_pwm_pct=int(self.fan.duty), mode=self.mode, local_override=self.override or self.load_trip,
                                 load_limit_pct=int(self.load.limit) if self.load.supported else 100, load_supported=bool(self.load.supported)),
                   health=dict(heartbeat=True, sensor_faults=faults))
        self.link.send_telemetry(msg)
        return msg
