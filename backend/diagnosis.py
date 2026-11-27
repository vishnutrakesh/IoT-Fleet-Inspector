"""Multi-sensor inference. This module has no access to the simulator or actuators."""
from .detection import LEVEL

def snapshot(f):
    return {k:f.get(k) for k in ("t","values","raw_values","filtered","quality","states","slope_c_s","rpm_ratio","actuator","source","sequence","boot_id")}

def assess(f,p):
    st=f["states"]
    v=f["values"]
    active=lambda k:st.get(k) in ("WARNING","CRITICAL")
    diagnoses={}
    def add(kind,level,cause,alt,confidence,fields,reason,action,human):
        fields=list(dict.fromkeys(fields))
        evidence=[f"{field} = {v[field]} ({f['quality'][field].lower()})" for field in fields]
        if "fan_rpm" in fields:
            evidence.append(f"Applied PWM {f['actuator']['fan_pwm_pct']}%, measured/expected RPM ratio {f['rpm_ratio']!s}")
        diagnoses[kind]=dict(kind=kind,suspected_cause=cause,ranked_causes=[
              {"cause":cause,"confidence":confidence},{"cause":alt,"confidence":max(0.1,round(confidence-0.35,2))}],
              evidence=evidence,confidence=confidence,severity=level,affected_parameters=fields,
              recommended_actions=[action],constraints=["Controllable actuators: fan PWM and, where fitted, the load limit. Local device protection stays authoritative."],
              requires_human=human,explanation=reason,measurements=snapshot(f))

    for k,q in f["quality"].items():
        if q not in ("GOOD","UNAVAILABLE"):
            add("sensor:"+k,"CRITICAL" if k=="temperature_c" else "WARNING",
                f"Unreliable {k} channel","Sensor, wiring or data conversion error",0.95,[k],
                f"The reading is marked {q.lower()}. Other channels retain their own quality states.",
                "Inspect the sensor and connector, then confirm fresh plausible readings.",True)
    if f.get("integrity_fault"):
        add("integrity","CRITICAL","Conflicting simultaneous sensor jumps","Node reset or acquisition error",0.55,
            f["integrity_fault"],"Multiple independent channels moved implausibly in one sample. Cause uncertain.",
            "Check node timestamps, power and sensor acquisition before adjusting controls.",True)
    if active("fan_rpm"):
        add("fan","CRITICAL" if st["fan_rpm"]=="CRITICAL" else "WARNING","Fan or drive under-speed",
            "Fan supply or tachometer fault",0.91,["fan_rpm","airflow_m_s","temperature_c"],
            "Measured RPM is below the calibrated response to applied PWM after spin-up.",
            "Inspect the fan, tachometer, driver and supply. Verify measured rotation.",True)
    elif active("airflow_m_s"):
        good_rpm=f["rpm_ratio"] is not None and f["rpm_ratio"]>=p.rpm_ratio_warn
        add("airflow",st["airflow_m_s"],"Likely intake or exhaust obstruction" if good_rpm else "Low airflow; cause uncertain",
            "Air velocity sensor or duct calibration error",0.88 if good_rpm else 0.52,["airflow_m_s","fan_rpm","temperature_c"],
            "Air velocity is low despite measured rotation." if good_rpm else "Air velocity is low and fan feedback is insufficient.",
            "Inspect the inlet, filter and exhaust. Confirm the air velocity sensor response.",True)
    if active("power_w"):
        add("power",st["power_w"],"Unusual electrical load","Power measurement offset",0.81,
            ["power_w","voltage_v","current_a","temperature_c"],"Electrical power exceeds the node's configured baseline or limit.",
            "Compare load history and current measurements. Investigate workload or supply.",True)
    if active("current_a"):
        add("current",st["current_a"],"Excess current draw","Current measurement offset",0.8,
            ["current_a","voltage_v","power_w"],"Measured current exceeds the node's configured limit.",
            "Throttle or shed the load, then inspect the supply, wiring and workload.",True)
    if active("voltage_v"):
        low=v["voltage_v"] is not None and v["voltage_v"]<(0.5*(p.voltage_nominal+p.voltage_low))
        side="below" if v["voltage_v"] is not None and v["voltage_v"]<p.voltage_nominal else "above"
        add("voltage",st["voltage_v"],f"Supply voltage {side} its operating band","Voltage sensing or divider error",0.82,
            ["voltage_v","current_a","power_w"],
            "Voltage sags under load, so reducing the load can help." if side=="below" else "An over-voltage cannot be corrected by the controller.",
            "Reduce the load while the supply is inspected." if side=="below" else "Isolate the supply and inspect the regulator.",True)
    if active("humidity_rh_pct"):
        add("humidity",st["humidity_rh_pct"],"Environmental humidity outside the operating band","Humidity sensor calibration error",
            0.85,["humidity_rh_pct","temperature_c"],"Relative humidity has persisted outside the configured range.",
            "Check ambient humidity and sensor placement. Correct the enclosure environment.",True)
    if active("temperature_c") or active("trend"):
        if active("fan_rpm"):
            cause,alt,score="Thermal rise with fan under-speed","Drive or supply fault",0.9
        elif active("airflow_m_s"):
            cause,alt,score="Thermal rise with restricted airflow","Airflow sensing fault",0.88
        elif active("power_w"):
            cause,alt,score="Heat associated with elevated electrical load","Insufficient cooling capacity",0.85
        elif active("temperature_c") and (v["airflow_m_s"] is None or v["fan_rpm"] is None):
            cause,alt,score="Overheating; cooling feedback incomplete","Increased heat generation",0.52
        elif active("temperature_c"):
            cause,alt,score="Heat load exceeds current cooling","Warm ambient air or an unsuitable setpoint",0.78
        else:
            cause,alt,score="Developing upward temperature trend","Rising ambient temperature or load",0.7
        level=st["temperature_c"] if active("temperature_c") else "WARNING"
        add("thermal",level,cause,alt,score,["temperature_c","airflow_m_s","fan_rpm","power_w"],
            "The temperature and cooling measurements are correlated with the recent slope and electrical load.",
            "Apply bounded cooling when permitted. Verify temperature, airflow and measured RPM.",score<0.6 or active("fan_rpm") or active("airflow_m_s"))
        if f["slope_c_s"] is not None:
            diagnoses["thermal"]["evidence"].append(f"Temperature trend {f['slope_c_s']:+.3f} °C/s")
    return diagnoses
