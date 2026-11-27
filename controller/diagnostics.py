"""Control-system diagnostics: trends, actuator response checks, sensor plausibility, maintenance indicators.

Pure computation on observations; no I/O and no simulator access. Everything here is derived from the same
telemetry a physical node produces.
"""
from __future__ import annotations

from collections import deque


def slope(points):
    n = len(points)
    if n < 3:
        return None
    mt = sum(t for t, _ in points)/n
    mv = sum(v for _, v in points)/n
    var = sum((t-mt)**2 for t, _ in points)
    return sum((t-mt)*(v-mv) for t, v in points)/var if var else None


# key -> (direction toward the limit, min |slope| considered real, limit accessor)
def _limits(p):
    return {
        "temperature_c": ((+1, p.temp_warn, 0.01),),
        "humidity_rh_pct": ((+1, p.humidity_high, 0.05), (-1, p.humidity_low, 0.05)),
        "power_w": ((+1, p.power_warn, 0.05),),
        "current_a": ((+1, p.current_warn, 0.005),),
        "voltage_v": ((-1, p.voltage_low, 0.003), (+1, p.voltage_high, 0.003)),
        "airflow_m_s": ((-1, p.air_warn, 0.002),),
        "rpm_ratio": ((-1, p.rpm_ratio_warn, 0.001),),
    }


class Diagnostics:
    def __init__(self, policy):
        self.p = policy
        self.reset()

    def reset(self):
        self.hist = deque(maxlen=600)
        self.pwm_hist = deque(maxlen=700)
        self.trends = {}
        # fan response verification
        self.fan_last = None
        self.fan_step = None
        self.fan_settled = None
        self.fan_response = dict(status="UNKNOWN", t=None)
        # load response verification
        self.load_last = None
        self.load_step = None
        self.load_response = dict(status="UNKNOWN", t=None)
        # plausibility
        self._pv_bad = 0
        self.plausibility = dict(power_vi_consistent=None, deviation_pct=None)
        # maintenance indicators
        self.base = dict(fan=[], air=[])
        self.baseline = dict(fan=None, air=None)
        self.ewma = dict(fan=None, air=None)
        # performance
        self.perf = deque(maxlen=600)
        self.counters = dict(commands=0, saturated=0, samples=0)
        self.latency_ms = deque(maxlen=120)

    def set_policy(self, p):
        self.p = p

    # ---------------------------------------------------------------------------------------------------
    def update(self, obs, healthy: bool, settled_pwm: bool):
        p, t = self.p, obs.t
        flt = dict(obs.f)
        flt["rpm_ratio"] = obs.rpm_ratio
        self.hist.append((t, flt))
        self.pwm_hist.append((t, obs.pwm))
        events = []
        self._trends(t, flt)
        events += self._fan_response(obs)
        events += self._load_response(obs)
        events += self._plausibility(obs)
        self._indicators(obs, healthy, settled_pwm)
        self._performance(obs)
        return events

    # -- trends --------------------------------------------------------------------------------------------
    def _trends(self, t, flt):
        p = self.p
        out = {}
        for key, rules in _limits(p).items():
            pts = [(a, f[key]) for a, f in self.hist if t-a <= p.predict_window_s and f.get(key) is not None]
            if len(pts) < 5 or pts[-1][0]-pts[0][0] < 0.6*p.predict_window_s:
                continue
            m = slope(pts)
            val = pts[-1][1]
            if m is None:
                continue
            entry = dict(slope=m, value=val, eta_s=None, flag=False, limit=None)
            for direction, limit, noise in rules:
                moving = m*direction >= noise
                inside = (val < limit) if direction > 0 else (val > limit)
                if moving and inside:
                    eta = (limit-val)/m
                    if eta <= p.predict_horizon_s and (entry["eta_s"] is None or eta < entry["eta_s"]):
                        entry.update(eta_s=eta, flag=True, limit=limit)
            out[key] = entry
        self.trends = out

    # -- actuator response -----------------------------------------------------------------------------------
    def _fan_response(self, obs):
        p, ev = self.p, []
        rpm = obs.v.get("fan_rpm")
        if rpm is None:
            self.fan_step = None
            self.fan_last = obs.pwm
            return ev
        if self.fan_last is None:
            self.fan_last = obs.pwm
            self.fan_settled = (obs.pwm, rpm, obs.t)
        if obs.pwm != self.fan_last:
            if self.fan_step is None:                          # a new step starts from the last settled operating point
                ref = self.fan_settled or (self.fan_last, rpm, obs.t)
                self.fan_step = dict(t=obs.t, frm=ref[0], rpm0=ref[1])
            self.fan_step["t"], self.fan_step["to"] = obs.t, obs.pwm
            self.fan_last = obs.pwm
            return ev
        if self.fan_step and obs.t-self.fan_step["t"] >= p.fan_settle_s+2:
            s = self.fan_step
            self.fan_step = None
            expected = p.rated_rpm*(s["to"]-s["frm"])/100
            if abs(expected) >= 0.1*p.rated_rpm and obs.local != "Emergency thermal protection":
                got = rpm-s["rpm0"]
                ratio = got/expected
                status = "OK" if 0.4 <= ratio <= 1.8 else "NO_RESPONSE"
                new = dict(status=status, t=obs.t, expected_rpm_change=round(expected), observed_rpm_change=round(got))
                if status != self.fan_response.get("status"):
                    ev.append(dict(type="ACTUATOR_RESPONSE_" + status, detail=dict(actuator="fan", **new)))
                self.fan_response = new
            self.fan_settled = (obs.pwm, rpm, obs.t)
        elif self.fan_step is None:
            self.fan_settled = (obs.pwm, rpm, obs.t)
        return ev

    def _load_response(self, obs):
        p, ev = self.p, []
        if not obs.load_supported:
            return ev
        power = obs.f.get("power_w")
        if power is None:
            self.load_step = None
            self.load_last = obs.load
            return ev
        if self.load_last is None:
            self.load_last = obs.load
        if obs.load != self.load_last:
            if self.load_step is None:
                self.load_step = dict(t=obs.t, frm=self.load_last, p0=self.hist[-2][1].get("power_w") if len(self.hist) > 1 else power)
            self.load_step.update(t=obs.t, to=obs.load)
            self.load_last = obs.load
            return ev
        if self.load_step and obs.t-self.load_step["t"] >= 3:
            s = self.load_step
            self.load_step = None
            if abs(s["to"]-s["frm"]) >= 15 and s["p0"] and s["frm"] > 0:
                ratio = s["to"]/s["frm"]
                moved = (1-power/s["p0"])                    # fractional power drop (negative = rise)
                need = 0.3*(1-ratio)
                ok = moved >= need if ratio < 1 else moved <= need
                new = dict(status="OK" if ok else "NO_RESPONSE", t=obs.t, load_from=s["frm"], load_to=s["to"],
                           power_change_pct=round(-100*moved, 1))
                if new["status"] != self.load_response.get("status"):
                    ev.append(dict(type="ACTUATOR_RESPONSE_" + new["status"], detail=dict(actuator="load", **new)))
                self.load_response = new
        return ev

    # -- sensor plausibility -----------------------------------------------------------------------------------
    def _plausibility(self, obs):
        v, ev = obs.v, []
        pw, vo, cu = v.get("power_w"), v.get("voltage_v"), v.get("current_a")
        if None in (pw, vo, cu) or pw < 5:
            self.plausibility = dict(power_vi_consistent=None, deviation_pct=None)
            self._pv_bad = 0
            return ev
        dev = abs(pw-vo*cu)/pw
        self._pv_bad = self._pv_bad+1 if dev > 0.15 else 0
        was = self.plausibility["power_vi_consistent"]
        ok = self._pv_bad < 5
        self.plausibility = dict(power_vi_consistent=ok, deviation_pct=round(100*dev, 1))
        if was is not False and not ok:
            ev.append(dict(type="SENSOR_INCONSISTENT", detail=dict(check="power ≈ voltage × current", deviation_pct=round(100*dev, 1))))
        return ev

    # -- predictive maintenance ------------------------------------------------------------------------------
    def _indicators(self, obs, healthy, settled):
        rpm, air = obs.v.get("fan_rpm"), obs.v.get("airflow_m_s")
        if not (healthy and settled and rpm is not None and obs.rpm_ratio is not None and rpm > 0.2*self.p.rated_rpm):
            return
        samples = {"fan": obs.rpm_ratio}
        if air is not None:
            samples["air"] = air/(rpm/self.p.rated_rpm)
        for k, x in samples.items():
            if self.baseline[k] is None:
                self.base[k].append(x)
                if len(self.base[k]) >= 20:
                    self.baseline[k] = sum(self.base[k])/len(self.base[k])
                    self.ewma[k] = self.baseline[k]
            else:
                self.ewma[k] += 0.05*(x-self.ewma[k])

    def maintenance(self):
        def pct(k):
            return None if self.baseline[k] in (None, 0) else 100*self.ewma[k]/self.baseline[k]
        def level(x):
            return "LEARNING" if x is None else "OK" if x >= 90 else "ADVISE" if x >= 75 else "SERVICE"
        fan, air = pct("fan"), pct("air")
        pwm = [x for _, x in self.pwm_hist]
        duty = sum(pwm)/len(pwm) if pwm else None
        return dict(
            fan_efficiency_pct=fan, fan_status=level(fan),
            airflow_path_pct=air, airflow_status=level(air),
            mean_fan_duty_pct=duty,
            note="Indicators compare slow averages with the first healthy readings of this session. They are advisory, not a substitute for inspection.")

    # -- performance -----------------------------------------------------------------------------------------
    def _performance(self, obs):
        self.counters["samples"] += 1
        if obs.pwm >= self.p.pwm_max-1:
            self.counters["saturated"] += 1
        T = obs.f.get("temperature_c")
        err = abs(T-self.p.setpoint_c) if T is not None else None
        normal = all(s in ("NORMAL", "UNAVAILABLE") for s in obs.st.values())
        self.perf.append((obs.t, err, normal))

    def note_command(self):
        self.counters["commands"] += 1

    def record_latency(self, ms):
        self.latency_ms.append(ms)

    def performance(self, now):
        window = [x for x in self.perf if now-x[0] <= 600]
        errs = [e for _, e, _ in window if e is not None]
        n = len(window)
        lat = list(self.latency_ms)
        return dict(
            window_s=round(window[-1][0]-window[0][0]) if n > 1 else 0,
            mean_temp_error_c=sum(errs)/len(errs) if errs else None,
            time_in_normal_pct=100*sum(1 for _, _, ok in window if ok)/n if n else None,
            fan_saturation_pct=100*self.counters["saturated"]/max(1, self.counters["samples"]),
            fan_commands=self.counters["commands"],
            loop_ms_mean=sum(lat)/len(lat) if lat else None,
            loop_ms_max=max(lat) if lat else None)
