"""Per-channel persistence, hysteresis, trend and measured actuator feedback."""
LEVEL={"NORMAL":0,"WARNING":1,"CRITICAL":2}

def bounded(x,warn,crit,hyst,old,low=False):
    if low:
        x,warn,crit=-x,-warn,-crit
    if x>=crit or old=="CRITICAL" and x>crit-hyst:
        return "CRITICAL"
    if x>=warn or old in ("CRITICAL","WARNING") and x>warn-hyst:
        return "WARNING"
    return "NORMAL"

def slope(points):
    n=len(points)
    mean_t=sum(t for t,_ in points)/n
    mean_v=sum(v for _,v in points)/n
    variance=sum((t-mean_t)**2 for t,_ in points)
    return sum((t-mean_t)*(v-mean_v) for t,v in points)/variance if variance else 0.0

def evaluate(f,recent,p):
    last=recent[-1] if recent else {}
    old=last.get("states",{})
    previous_candidates=last.get("candidates",{})
    v,raw=f["filtered"],f["values"]
    states,candidates={},{}
    def apply(name,signal,urgent=False):
        before=old.get(name,"NORMAL")
        if before not in LEVEL:
            before="NORMAL"
        previous=previous_candidates.get(name,["NORMAL",0])
        count=previous[1]+1 if previous[0]==signal else 1
        candidates[name]=[signal,count]
        states[name]=signal if urgent or signal=="NORMAL" or count>=p.persistence else before

    for key in raw:
        if f["quality"][key]!="GOOD":
            states[key]="UNAVAILABLE" if f["quality"][key]=="UNAVAILABLE" else "FAULT"
    for key,w,c,h,low in [("temperature_c",p.temp_warn,p.temp_crit,p.temp_hyst,False),
                          ("airflow_m_s",p.air_warn,p.air_crit,p.air_hyst,True),
                          ("power_w",p.power_warn,p.power_crit,p.power_hyst,False),
                          ("current_a",p.current_warn,p.current_crit,p.current_hyst,False)]:
        if key in states:
            continue
        hard=not low and raw[key]>=c
        apply(key,"CRITICAL" if hard else bounded(v[key],w,c,h,old.get(key),low),hard)
    name="humidity_rh_pct"
    if name not in states:
        high=v[name]>=(p.humidity_low+p.humidity_high)/2
        w,c=(p.humidity_high,p.humidity_high_crit) if high else (p.humidity_low,p.humidity_low_crit)
        apply(name,bounded(v[name],w,c,p.humidity_hyst,old.get(name),not high))
    name="voltage_v"
    if name not in states:
        high=v[name]>=p.voltage_nominal
        w,c=(p.voltage_high,p.voltage_high_crit) if high else (p.voltage_low,p.voltage_low_crit)
        apply(name,bounded(v[name],w,c,p.voltage_hyst,old.get(name),not high),raw[name]>=p.voltage_high_crit or raw[name]<=p.voltage_low_crit)
    pwm=f["actuator"]["fan_pwm_pct"]
    expected=p.rated_rpm*pwm/100
    f["rpm_ratio"]=raw["fan_rpm"]/expected if raw["fan_rpm"] is not None and expected>0 else None
    changes=f["t"] if last.get("actuator",{}).get("fan_pwm_pct",pwm)!=pwm else last.get("pwm_since",f["t"])
    f["pwm_since"]=changes
    if "fan_rpm" not in states and f["rpm_ratio"] is not None:
        if f["t"]-changes<p.fan_settle_s:
            states["fan_rpm"]=old.get("fan_rpm","NORMAL")
        else:
            apply("fan_rpm",bounded(f["rpm_ratio"],p.rpm_ratio_warn,p.rpm_ratio_crit,p.rpm_hyst,old.get("fan_rpm"),True))
    for name in raw:
        states.setdefault(name,"NORMAL")
    points=[]
    for a in reversed(recent+[f]):
        if f["t"]-a["t"]>p.trend_window_s or a["values"]["temperature_c"] is None:
            break
        points.append((a["t"],a["values"]["temperature_c"]))
    rate=slope(points) if len(points)>=3 and points[0][0]-points[-1][0]>=p.trend_window_s*0.7 else None
    f["slope_c_s"]=rate
    apply("trend","WARNING" if rate is not None and rate>=p.trend_c_per_s else "NORMAL")
    f["states"],f["candidates"]=states,candidates
    return states
