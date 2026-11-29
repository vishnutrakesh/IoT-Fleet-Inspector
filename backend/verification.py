"""Verification requires fresh, contiguous observations after detection/action."""
from .diagnosis import snapshot

def condition(kind,f,p,baseline):
    v=f["values"]
    ratio=f["rpm_ratio"]
    if kind=="connectivity":
        return True,0.0,1.0,"Fresh sequenced telemetry returned"
    if kind.startswith("sensor:"):
        k=kind.split(":",1)[1]
        return (True if f["quality"][k]=="GOOD" else None),0.0,1.0,f"{k} quality is {f['quality'][k]}"
    if kind=="integrity":
        keys=baseline.get("quality",{})
        good=not f.get("integrity_fault") and all(f["quality"][k]=="GOOD" for k in keys if baseline["quality"][k]=="JUMP")
        return (True if good else None),0.0,1.0,"Independent channels must regain plausible values"
    if kind=="power":
        x=v["power_w"]
        return (None if x is None else x<=p.power_warn-p.power_hyst),x,p.power_hyst,"Power must return below its recovery limit"
    if kind=="current":
        x=v["current_a"]
        return (None if x is None else x<=p.current_warn-p.current_hyst),x,p.current_hyst,"Current must return below its recovery limit"
    if kind=="voltage":
        x=v["voltage_v"]
        distance=None if x is None else max(0,p.voltage_low+p.voltage_hyst-x,x-(p.voltage_high-p.voltage_hyst))
        return (None if x is None else distance<=0),distance,p.voltage_hyst,"Supply voltage must stay inside both recovery limits"
    if kind=="humidity":
        x=v["humidity_rh_pct"]
        distance=None if x is None else max(0,p.humidity_low+p.humidity_hyst-x,x-(p.humidity_high-p.humidity_hyst))
        return (None if x is None else distance<=0),distance,p.humidity_hyst,"Humidity must stay inside both recovery limits"
    needed=["fan_rpm","airflow_m_s"]+(["temperature_c"] if kind=="thermal" else [])
    if any(v[k] is None for k in needed) or ratio is None:
        return None,None,1.0,"Fresh measured fan RPM and airflow are required for cooling verification"
    rpm_ok=ratio>=p.rpm_ratio_warn+p.rpm_hyst
    air_ok=v["airflow_m_s"]>=p.air_warn+p.air_hyst
    if kind=="airflow":
        return air_ok and rpm_ok,-v["airflow_m_s"],p.air_hyst,"Verify measured air velocity and rotor response"
    if kind=="fan":
        return rpm_ok and air_ok,-ratio,p.rpm_hyst,"Verify measured RPM against applied PWM and confirm airflow"
    thermal_ok=v["temperature_c"]<=p.temp_warn-p.temp_hyst and f["filtered"]["temperature_c"]<=p.temp_warn-p.temp_hyst
    trend_ok=f["slope_c_s"] is not None and f["slope_c_s"]<p.trend_c_per_s
    power_was_high=baseline.get("states",{}).get("power_w") in ("WARNING","CRITICAL")
    if power_was_high and v["power_w"] is None:
        return None,None,p.temp_hyst,"Load-related overheating requires valid electrical feedback"
    load_ok=not power_was_high or v["power_w"]<=p.power_warn-p.power_hyst
    return thermal_ok and trend_ok and rpm_ok and air_ok and load_ok,v["temperature_c"],p.temp_hyst,"Verify temperature, trend, actual rotation, airflow and any implicated electrical load"


def inspect(inc,f,p,now,commands,contiguous):
    rec=inc["verification"].copy()
    window=rec["window_s"]
    if f is None:
        rec.update(stable_since=None,samples=0,last_sample=None,reason="No fresh telemetry",after=None)
        return "INCONCLUSIVE",rec
    good,distance,margin,reason=condition(inc["kind"],f,p,inc["baseline"])
    t=f["t"]
    previous=rec.get("last_sample")
    if not contiguous or previous is not None and t-previous>=p.stale_s:
        rec.update(stable_since=None,samples=0)
    rec.update(last_sample=t,after=snapshot(f),reason=reason)
    if distance is not None:
        rec["worst"]=max(distance,rec.get("worst",distance))
    if commands:
        cmd=commands[0]
        rec["last_command"]={"id":cmd["id"],"status":cmd["status"]}
        if cmd["status"]=="pending":
            good=None
            rec["reason"]="Waiting for command acknowledgement"
        elif cmd["status"] in ("expired","failed"):
            rec.update(stable_since=None,samples=0,reason="Actuator command failed or expired")
            return "UNRESOLVED",rec
        if t<=cmd["issued"]:
            good=None
    if good is True and t>inc["opened"]:
        rec["stable_since"]=t if rec.get("stable_since") is None else rec["stable_since"]
        rec["samples"]=rec.get("samples",0)+1
        if t-rec["stable_since"]>=window and rec["samples"]>=2:
            rec["reason"]=f"Stable for {t-rec['stable_since']:.1f} s across {rec['samples']} fresh samples. "+reason
            return "RECOVERED",rec
    else:
        rec.update(stable_since=None,samples=0)
    if good is None:
        rec["reason"]=rec["reason"] if commands and commands[0]["status"]=="pending" else "Insufficient valid evidence. "+reason
        return "INCONCLUSIVE",rec
    if now-inc["opened"]>=rec["deadline_s"]:
        if good or distance is not None and rec.get("worst",distance)-distance>=margin:
            return "PARTIALLY_RECOVERED",rec
        return "UNRESOLVED",rec
    return "OBSERVING",rec
