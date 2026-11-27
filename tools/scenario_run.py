"""Run one fault scenario against whichever codebase is on sys.path and print a JSON metrics line.

Usage: python tools/scenario_run.py FAULT [SEVERITY] [HOLD_S] [RECOVER_S] [SENSOR]
Works with the original code base too (it only uses the public Service / VirtualNode surface), which is how
tools/validate.py produces its before/after comparison.
"""
import json
import sys

from backend.config import load_config
from backend.service import Service
from backend.storage import Store


def run(fault, sev=1.0, hold=90, recover=240, sensor="temperature_c"):
    t = [1800000000.0]
    cfg = load_config()
    db = Store(":memory:", cfg)
    s = Service(db, cfg, lambda: t[0])
    n = s.sims["sim-01"]
    p = s.policies["sim-01"]

    def step(k):
        for _ in range(k):
            t[0] += 1
            s.tick(t[0])
            f = s.frames["sim-01"][-1] if s.frames["sim-01"] else None
            if f:
                v = f["values"]
                m["maxT"] = max(m["maxT"], v.get("temperature_c") or 0)
                if (v.get("temperature_c") or 0) > p.temp_warn:
                    m["above_warn"] += 1
                if (v.get("humidity_rh_pct") or 0) > p.humidity_high or (v.get("humidity_rh_pct") if v.get("humidity_rh_pct") is not None else 50) < p.humidity_low:
                    m["rh_out"] += 1
                m["maxRH"] = max(m["maxRH"], v.get("humidity_rh_pct") or 0)
                m["minRH"] = min(m["minRH"], v.get("humidity_rh_pct") if v.get("humidity_rh_pct") is not None else 100)
                m["maxW"] = max(m["maxW"], v.get("power_w") or 0)
                m["maxA"] = max(m["maxA"], v.get("current_a") or 0)
                if v.get("voltage_v") is not None:
                    m["minV"] = min(m["minV"], v["voltage_v"])
                    m["maxV"] = max(m["maxV"], v["voltage_v"])
                pwm = f["actuator"]["fan_pwm_pct"]
                if m["lastpwm"] is not None and pwm != m["lastpwm"]:
                    d = 1 if pwm > m["lastpwm"] else -1
                    if m["dir"] and d != m["dir"]:
                        m["reversals"] += 1
                    m["dir"] = d
                    m["moves"] += 1
                m["lastpwm"] = pwm
                m["health"].add(f["health"])

    m = dict(above_warn=0, rh_out=0, maxT=0, maxRH=0, minRH=100, maxW=0, maxA=0, minV=99, maxV=0, lastpwm=None, dir=0, reversals=0, moves=0, health=set())
    step(20)
    base_pwm = s.frames["sim-01"][-1]["actuator"]["fan_pwm_pct"]
    n.inject(fault, sev, sensor)
    step(hold)
    f = s.frames["sim-01"][-1]
    during = dict(temp=f["values"].get("temperature_c"), pwm=f["actuator"]["fan_pwm_pct"], load=f["actuator"].get("load_limit_pct", 100),
                  health=f["health"], state=(f.get("control") or {}).get("state"))
    n.faults.clear()
    step(recover)
    f = s.frames["sim-01"][-1]
    inc = s.incidents(node="sim-01")
    cmds = db.all("SELECT status,count(*) AS n FROM commands WHERE node='sim-01' GROUP BY status")
    out = dict(fault=fault, severity=sev, baseline_pwm=base_pwm, during=during,
               after=dict(temp=f["values"].get("temperature_c"), pwm=f["actuator"]["fan_pwm_pct"], load=f["actuator"].get("load_limit_pct", 100),
                          health=f["health"], state=(f.get("control") or {}).get("state"), override=f.get("override")),
               seconds_above_temp_warn=m["above_warn"], seconds_rh_out_of_band=m["rh_out"],
               peaks=dict(temp=round(m["maxT"], 2), rh_max=round(m["maxRH"], 1), rh_min=round(m["minRH"], 1), power=round(m["maxW"], 1),
                          current=round(m["maxA"], 2), v_min=round(m["minV"], 2), v_max=round(m["maxV"], 2)),
               fan_moves=m["moves"], fan_reversals=m["reversals"],
               incidents=[(i["kind"], i["outcome"], i["severity"]) for i in inc], open_incidents=sum(i["closed"] is None for i in inc),
               commands={c["status"]: c["n"] for c in cmds}, fault_closed=True)
    db.close()
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    print(json.dumps(run(a[0], float(a[1]) if len(a) > 1 else 1.0, int(a[2]) if len(a) > 2 else 90,
                         int(a[3]) if len(a) > 3 else 240, a[4] if len(a) > 4 else "temperature_c"), default=list))
