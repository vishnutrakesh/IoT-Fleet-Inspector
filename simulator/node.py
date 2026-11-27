"""A deterministic enclosure model. Fault controls change the plant, never its diagnosis."""
import math
from datetime import datetime, timezone
from uuid import uuid4

FAULTS = {
    "heat": "Overheating · heat pulse and sustained load",
    "blockage": "Restricted intake",
    "degradation": "Fan degradation",
    "fan_failure": "Fan stall",
    "power": "Abnormal electrical load",
    "humidity_high": "High humidity",
    "humidity_low": "Low humidity",
    "sensor_disconnect": "Disconnected sensor",
    "sensor_invalid": "Invalid sensor reading",
    "network": "Network loss",
    "failed_cooling": "Heat beyond cooling capacity",
    "early_trend": "Slow temperature rise",
    "undervoltage": "Supply under-voltage (sags under load)",
    "overvoltage": "Supply over-voltage",
    "fan_stuck": "Fan driver stuck (ignores PWM changes)",
    "load_stuck": "Load limiter unresponsive",
    "ambient_rise": "Ambient temperature rise",
}
FIELDS = ("temperature_c","humidity_rh_pct","airflow_m_s","voltage_v","current_a","power_w","fan_rpm")

def iso(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat().replace("+00:00","Z")


class VirtualNode:
    def __init__(self, node, policy, ambient):
        self.definition = node
        self.policy = policy
        self.ambient = ambient
        self.boot = str(uuid4())
        self.sequence = 0
        self.elapsed = 0.0
        self.running = True
        self.faults = {}
        self.applied_ids = {}
        self.last_command_at = float('-inf')
        self.phase = sum(map(ord,node.id)) % 23
        self.mode = "AUTO"
        self.requested = policy.pwm_idle
        self.pwm = self.requested
        self.drive = self.pwm                 # PWM actually reaching the rotor (differs from pwm only when the driver is stuck)
        self.rpm = policy.rated_rpm*self.pwm/100
        self.flow = 2.9*self.rpm/policy.rated_rpm
        self.temperature = ambient+node.base_w/(5.3+6.8*self.flow)
        self.humidity = 46.0
        self.override = None
        self.load_req = 100                   # load limit requested by the backend
        self.load = 100                       # load limit actually in force (after local protection)
        self.load_trip = None                 # device-side load protection label
        self.applied_load_ids = {}
        self.last_load_command_at = float('-inf')
        self.last_current = node.base_w/12.0

    def checkpoint(self):
        keys=("boot","sequence","elapsed","running","faults","applied_ids","mode","requested","pwm","rpm",
              "flow","temperature","humidity","override","drive","load_req","load","load_trip","applied_load_ids","last_current")
        return {name:getattr(self,name) for name in keys}|{
            "last_command":self.last_command_at if math.isfinite(self.last_command_at) else None,
            "last_load_command":self.last_load_command_at if math.isfinite(self.last_load_command_at) else None}

    def restore(self,data):
        for name in self.checkpoint():
            if name not in ("last_command","last_load_command") and name in data:
                setattr(self,name,data[name])
        self.last_command_at=data.get("last_command") if data.get("last_command") is not None else float("-inf")
        self.last_load_command_at=data.get("last_load_command") if data.get("last_load_command") is not None else float("-inf")

    def inject(self, kind, severity, sensor="temperature_c"):
        if kind not in FAULTS or not 0 < severity <= 1 or sensor not in FIELDS:
            raise ValueError("Unknown fault, sensor or intensity")
        key = f"{kind}:{sensor}" if kind.startswith("sensor_") else kind
        self.faults[key] = dict(kind=kind,severity=severity,sensor=sensor,start=self.elapsed)

    def intensity(self, kind):
        return self.faults.get(kind,{}).get("severity",0)

    def dropout(self, fault):
        # Severity is the missing fraction of a repeatable 20-second cycle.
        return bool(fault and (self.elapsed-fault["start"])%20 < 20*fault["severity"])

    @property
    def network_lost(self):
        return self.dropout(self.faults.get("network"))

    def apply(self, command, now):
        # Pydantic validates the contract at the transport boundary. The actuator independently checks limits.
        key = str(command.command_id)
        target = command.target_pwm_pct
        error = None
        if command.node_id != self.definition.id or command.expires_at.timestamp() <= now or command.issued_at.timestamp() > now+2:
            error = "wrong node or outside command lifetime"
        elif not self.policy.pwm_min <= target <= self.policy.pwm_max:
            error = "outside device bounds"
        elif self.override and target < self.pwm:
            error = "local protection active"
        if error is None and key in self.applied_ids:
            return self.applied_ids[key]
        if error is None and command.issued_at.timestamp()<self.last_command_at:
            error = "superseded command"
        if error is None:
            self.last_command_at = command.issued_at.timestamp()
            self.requested = self.pwm = target
            self.mode = command.mode
        ack = dict(schema_version="1.0",node_id=self.definition.id,command_id=key,
                   accepted=error is None,applied_pwm_pct=self.pwm,fan_rpm=round(self.rpm),
                   timestamp=iso(now),reason=error or "applied")
        if error is None:
            self.applied_ids[key] = ack
            if len(self.applied_ids)>64:
                self.applied_ids.pop(next(iter(self.applied_ids)))
        return ack

    def apply_load(self, command, now):
        """Load-limit actuator. The device refuses to raise the limit while its own protection is tripped."""
        key = str(command.command_id)
        target = command.target_load_pct
        error = None
        if command.node_id != self.definition.id or command.expires_at.timestamp() <= now or command.issued_at.timestamp() > now+2:
            error = "wrong node or outside command lifetime"
        elif self.load_trip and target > self.load:
            error = "local protection active"
        if error is None and key in self.applied_load_ids:
            return self.applied_load_ids[key]
        if error is None and command.issued_at.timestamp()<self.last_load_command_at:
            error = "superseded command"
        if error is None:
            self.last_load_command_at = command.issued_at.timestamp()
            if "load_stuck" not in self.faults:          # a stuck limiter acknowledges but does not move
                self.load_req = target
                self.load = min(target, self.load) if self.load_trip else target
        ack = dict(schema_version="1.0",node_id=self.definition.id,command_id=key,
                   accepted=error is None,applied_pwm_pct=self.pwm,applied_load_pct=self.load if "load_stuck" not in self.faults or error else target,
                   fan_rpm=round(self.rpm),timestamp=iso(now),reason=error or "applied")
        if error is None:
            self.applied_load_ids[key] = ack
            if len(self.applied_load_ids)>64:
                self.applied_load_ids.pop(next(iter(self.applied_load_ids)))
        return ack

    def step(self, dt, now, link=True):
        if not self.running:
            return None
        self.elapsed += dt
        self.sequence += 1
        p = self.policy
        online = link and not self.network_lost
        temp_fault = any(f["sensor"]=="temperature_c" and f["kind"].startswith("sensor_") and self.dropout(f) for f in self.faults.values())
        if not temp_fault and (self.temperature>=p.temp_crit or self.override=="Emergency thermal protection" and self.temperature>p.temp_warn-p.temp_hyst):
            self.override = "Emergency thermal protection"
            self.pwm = p.pwm_max
        elif temp_fault or not online:
            self.override = "Temperature sensor fallback" if temp_fault else "Local connectivity fallback"
            self.pwm = max(self.pwm,self.requested,p.pwm_fallback)
        else:
            self.override = None
            self.pwm = min(p.pwm_max,max(p.pwm_min,self.requested))
        stuck = "fan_stuck" in self.faults
        if not stuck:
            self.drive = self.pwm
        rotor_factor = (1-0.86*self.intensity("degradation"))*(1-self.intensity("fan_failure"))
        desired_rpm = p.rated_rpm*self.drive/100*rotor_factor
        self.rpm += (desired_rpm-self.rpm)*(-math.expm1(-dt/1.7))
        self.flow = 2.9*self.rpm/p.rated_rpm*(1-0.97*self.intensity("blockage"))
        wave = math.sin((self.phase+self.elapsed)/11)
        # Device-side load protection: independent of the backend, mirrors the firmware guard.
        if self.temperature>=p.temp_shutdown_c:
            self.load_trip = "Over-temperature load trip"
        elif self.last_current>=p.current_crit*1.3:
            self.load_trip = "Over-current load trip"
        elif self.load_trip and self.temperature<=p.temp_warn and self.last_current<p.current_crit:
            self.load_trip = None
        if self.load_trip=="Over-temperature load trip":
            self.load = 0
        elif self.load_trip:
            self.load = min(self.load_req,p.load_min_pct)
        else:
            self.load = self.load_req
        frac = self.load/100
        base = self.definition.base_w
        # Controllable (dynamic) share of the draw scales with the load limit; the idle floor does not.
        power = 0.4*base+(0.6*base+105*self.intensity("power"))*frac+1.4*wave+0.07*(self.pwm-p.pwm_idle)
        heat_age = self.elapsed-self.faults.get("heat",{}).get("start",self.elapsed)
        severity = self.intensity("heat")
        pulse = 120+260*max(0,(severity-0.8)/0.2)
        heat = severity*(38+pulse*math.exp(-heat_age/8))
        slow_age = self.elapsed-self.faults.get("early_trend",{}).get("start",self.elapsed)
        slow_heat = min(slow_age,22)*2.4*self.intensity("early_trend")
        ambient = self.ambient+10*self.intensity("ambient_rise")
        target_temp = ambient+(power+heat+slow_heat+330*self.intensity("failed_cooling"))/(5.3+6.8*self.flow)
        self.temperature += (target_temp-self.temperature)*(-math.expm1(-dt/10))
        # Ventilation exchanges enclosure air with room air: more flow dilutes moisture ingress and dries a dry enclosure faster.
        flow_ref = 2.9*p.pwm_idle/100
        rel = min(3.0,max(0.1,self.flow/flow_ref))
        dilution = min(2.0,1/(1+0.9*(rel-1)))
        drying = min(1.5,max(0.3,rel**0.5))
        target_rh = min(99.0,max(3.0,46+48*self.intensity("humidity_high")*dilution-38*self.intensity("humidity_low")*drying+0.22*wave))
        self.humidity += (target_rh-self.humidity)*(-math.expm1(-dt/4))
        nominal_v = 12+0.02*wave
        source_r = 0.2*self.intensity("undervoltage")
        if source_r>0:
            voltage = (nominal_v+math.sqrt(max(0.0,nominal_v**2-4*source_r*power)))/2
        else:
            voltage = nominal_v
        voltage += 2.2*self.intensity("overvoltage")
        self.last_current = power/voltage
        sensors = dict(temperature_c=round(self.temperature+0.012*wave,3), humidity_rh_pct=round(self.humidity,2),
                       airflow_m_s=round(max(0,self.flow+0.006*wave),3),voltage_v=round(voltage,3),
                       current_a=round(power/voltage,3),power_w=round(power,2),fan_rpm=round(self.rpm))
        faults = []
        for f in self.faults.values():
            if not self.dropout(f):
                continue
            if f["kind"]=="sensor_disconnect":
                sensors[f["sensor"]] = None
                faults.append(f["sensor"])
            elif f["kind"]=="sensor_invalid":
                sensors[f["sensor"]] = -9999
        if not online:
            return None
        return dict(schema_version="1.0",node_id=self.definition.id,source="simulated",
                    boot_id=self.boot,timestamp=iso(now),sequence=self.sequence,sensors=sensors,
                    actuator=dict(fan_pwm_pct=self.pwm,mode=self.mode,local_override=self.override or self.load_trip,
                                  load_limit_pct=self.load,load_supported=True),
                    health=dict(heartbeat=True,sensor_faults=faults))
