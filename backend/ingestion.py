from statistics import median
from .models import Telemetry

# Wire plausibility bounds for the prototype's units, separate from per-node operating policy.
RANGES={"temperature_c":(-40,125),"humidity_rh_pct":(0,100),"airflow_m_s":(0,120),
        "voltage_v":(0,80),"current_a":(0,200),"power_w":(0,16000),"fan_rpm":(0,40000)}

def normalize(msg: Telemetry, policy, previous):
    t=msg.timestamp.timestamp()
    raw=msg.sensors.model_dump()
    last=previous[-1] if previous else None
    quality, values, filtered, unchanged = {}, {}, {}, {}
    for name, (low,high) in RANGES.items():
        x=raw[name]
        if name in msg.health.unsupported:
            q="UNAVAILABLE"
        elif name in msg.health.sensor_faults or x is None:
            q="MISSING"
        elif type(x) not in (int,float) or not low<=x<=high:
            q="INVALID"
        else:
            q="GOOD"
        if last and q=="GOOD" and name=="temperature_c":
            prev=last["values"][name]
            if prev is not None and abs(x-prev)>policy.max_jump_c_per_s*max(0.5,t-last["t"]):
                q="JUMP"
        same = bool(last and last["raw_values"].get(name)==x)
        since=last["unchanged"].get(name,t) if same else t
        # Stable PWM/zero RPM are legitimate. Exact long-lived repeats on varying environmental channels are suspicious.
        if q=="GOOD" and name in ("temperature_c","humidity_rh_pct") and t-since>=policy.frozen_s:
            q="FROZEN"
        quality[name]=q
        unchanged[name]=since
        values[name]=x if q=="GOOD" else None
        history=[f["values"][name] for f in previous[-2:] if f["values"][name] is not None]
        filtered[name]=median(history+[x]) if q=="GOOD" else None
    jumps=[]
    if last:
        dt=max(0.5,t-last["t"])
        for key,limit in (("temperature_c",policy.max_jump_c_per_s),("humidity_rh_pct",15),("power_w",70),("fan_rpm",policy.rated_rpm*0.8)):
            a,b=raw[key],last["values"][key]
            if type(a) in (int,float) and b is not None and abs(a-b)>limit*dt:
                jumps.append(key)
    if len(jumps)>=3:
        for key in jumps:
            quality[key],values[key],filtered[key]="JUMP",None,None
    return dict(t=t,values=values,filtered=filtered,raw_values=raw,quality=quality,unchanged=unchanged,integrity_fault=jumps if len(jumps)>=3 else [],
                actuator=msg.actuator.model_dump(),states={},source=msg.source,sequence=msg.sequence,boot_id=msg.boot_id)
