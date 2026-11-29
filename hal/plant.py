"""BenchPlant: a physical-world stand-in (enclosure thermal mass, fan, load) behind the HAL drivers.

It models *the world*, not the device: it has no protection logic, no setpoints, no control. The device loop in
`hal.device` must keep it safe exactly as it must keep a real enclosure safe. Faults are physical (a disconnected
wire, a seized rotor), injected per channel so hardware-failure handling can be tested.
"""
import math


class BenchPlant:
    CHANNELS = ("temperature_c", "humidity_rh_pct", "airflow_m_s", "voltage_v", "current_a", "power_w", "fan_rpm")

    def __init__(self, rated_rpm=3300, ambient=24.0, base_w=60.0, supported_load=True):
        self.rated_rpm, self.ambient, self.base_w = rated_rpm, ambient, base_w
        self.temp, self.rh, self.rpm, self.flow = ambient + 2, 46.0, 0.0, 0.0
        self.duty, self.load_limit, self.supported = 0, 100, supported_load
        self.heat_w = 0.0              # extra heat dissipated in the enclosure (a failing component)
        self.blocked = 0.0             # 0..1 intake restriction
        self.rotor_seized = False
        self.rh_source = 0.0           # moisture ingress, 0..1
        self.supply_v = 12.0
        self.wires = {}                # channel -> "open" | "stuck" | "invalid" (physical sensor faults)
        self._stuck = {}
        self.t = None
        self.power = base_w

    @property
    def limit(self):
        return self.load_limit

    # ---- drivers -------------------------------------------------------------------------------------------
    def set_duty(self, pct): self.duty = int(pct)
    def set_limit(self, pct): self.load_limit = int(pct)
    def tach_rpm(self, now): return 0.0 if self.rotor_seized else self.rpm

    # ---- physics -------------------------------------------------------------------------------------------
    def advance(self, now):
        dt = 0.0 if self.t is None else min(5.0, now - self.t)
        self.t = now
        if dt <= 0:
            return
        target = 0.0 if self.rotor_seized else self.rated_rpm * self.duty / 100
        self.rpm += (target - self.rpm) * (-math.expm1(-dt / 1.7))
        self.flow = 2.9 * self.rpm / self.rated_rpm * (1 - 0.97 * self.blocked)
        frac = self.load_limit / 100 if self.supported else 1.0
        self.power = 0.4 * self.base_w + 0.6 * self.base_w * frac + 0.07 * (self.duty - 40)
        t_eq = self.ambient + (self.power + self.heat_w) / (5.3 + 6.8 * self.flow)
        self.temp += (t_eq - self.temp) * (-math.expm1(-dt / 10))
        rel = max(0.1, min(3.0, self.flow / (2.9 * 0.4)))
        rh_eq = 46 + 48 * self.rh_source * min(2.0, 1 / (1 + 0.9 * (rel - 1)))
        self.rh += (rh_eq - self.rh) * (-math.expm1(-dt / 4))

    def true_values(self):
        v = self.supply_v
        return dict(temperature_c=self.temp, humidity_rh_pct=self.rh, airflow_m_s=max(0.0, self.flow), voltage_v=v,
                    current_a=self.power / v, power_w=self.power, fan_rpm=round(self.rpm))

    # ---- SensorBus -----------------------------------------------------------------------------------------
    def read(self, now):
        self.advance(now)
        out = {}
        wave = math.sin(now / 11)
        noise = dict(temperature_c=0.012 * wave, humidity_rh_pct=0.22 * wave, voltage_v=0.02 * wave)   # real converters are never noise-free
        for k, v in self.true_values().items():
            v += noise.get(k, 0.0)
            mode = self.wires.get(k)
            if mode == "open":
                out[k] = None
            elif mode == "invalid":
                out[k] = -9999
            elif mode == "stuck":
                out[k] = self._stuck.setdefault(k, v)
            else:
                out[k] = round(v, 3)
        return out

    def fault(self, channel, mode):
        if mode is None:
            self.wires.pop(channel, None); self._stuck.pop(channel, None)
        else:
            self.wires[channel] = mode
