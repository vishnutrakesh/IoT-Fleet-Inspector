import streamlit as st
from .operations_ui import mutate

GROUPS={
    "Temperature and trend":{"setpoint_c":"Target (°C)","temp_warn":"Warning (°C)","temp_crit":"Critical (°C)","temp_hyst":"Recovery hysteresis (°C)","trend_window_s":"Trend window (s)","trend_c_per_s":"Trend threshold (°C/s)","max_jump_c_per_s":"Plausible temperature change (°C/s)"},
    "Humidity, airflow and power":{"humidity_low_crit":"Critical low (% RH)","humidity_low":"Warning low (% RH)","humidity_high":"Warning high (% RH)","humidity_high_crit":"Critical high (% RH)","humidity_hyst":"Humidity hysteresis (% RH)","air_warn":"Low airflow warning (m/s)","air_crit":"Low airflow critical (m/s)","air_hyst":"Airflow hysteresis (m/s)","power_warn":"Power warning (W)","power_crit":"Power critical (W)","power_hyst":"Power hysteresis (W)"},
    "Fan and actuator":{"rated_rpm":"Calibrated fan maximum (RPM)","rpm_ratio_warn":"Under-speed warning ratio","rpm_ratio_crit":"Under-speed critical ratio","rpm_hyst":"RPM ratio hysteresis","fan_settle_s":"Rotor settling (s)","pwm_min":"Minimum PWM (%)","pwm_idle":"Idle PWM (%)","pwm_fallback":"Fallback PWM (%)","pwm_max":"Maximum PWM (%)","ramp_per_s":"Maximum ramp (%/s)","gain":"Proportional gain (%/°C)"},
    "Automation, protection and recovery":{"temp_deadband_c":"Temperature dead-band (°C)","ki":"Integral gain","kd":"Derivative gain","temp_shutdown_c":"Safe-state trip temperature (°C)","shutdown_hold_s":"Trip hold time (s)","crit_hold_s":"Critical with max cooling before safe state (s)","sensor_loss_s":"Temperature sensor loss before fail-safe (s)","voltage_low_crit":"Voltage critical low (V)","voltage_low":"Voltage warning low (V)","voltage_high":"Voltage warning high (V)","voltage_high_crit":"Voltage critical high (V)","current_warn":"Current warning (A)","current_crit":"Current critical (A)","load_min_pct":"Lowest load limit (%)","load_fallback_pct":"Load limit without temperature sensor (%)","restore_hold_s":"Clear time before restoring (s)","restore_interval_s":"Restore step interval (s)","restore_step_pct":"Restore step (%)","stable_window_s":"Stability window (s)","vent_cap_pct":"Ventilation boost cap (%)","blocked_cap_pct":"Fan cap when intake restricted (%)","min_dwell_s":"Minimum dwell between reversals (s)","osc_reversals":"Oscillation reversal limit","cmd_deadband_pct":"Command dead-band (%)","manual_timeout_s":"Manual override timeout (s, 0 = never)"},
    "Detection, delivery and recovery":{"persistence":"Consecutive samples","verify_s":"Stable recovery window (s)","deadline_s":"Remediation deadline (s)","stale_s":"Stale after (s)","offline_s":"Offline after (s)","retry_s":"Retry interval (s)","max_retries":"Retry limit","cmd_ttl_s":"Command expiry (s)","frozen_s":"Frozen sensor interval (s)"}}

def settings(api,k):
    fleet=api.get("/fleet")
    with st.form("fleet_settings"):
        st.subheader("Fleet configuration")
        modes=["simulation","mixed","hardware"]
        mode=st.selectbox("Operating mode",modes,index=modes.index(fleet["operating_mode"]),format_func=str.title)
        a,b=st.columns(2)
        interval=a.number_input("Simulation sample interval (s)",.5,2.,float(fleet["sample_seconds"]),.1)
        ambient=b.number_input("Simulated ambient (°C)",5.,35.,float(fleet["ambient_c"]),.5)
        confirm=st.checkbox("Confirm fleet configuration")
        if st.form_submit_button("Save fleet configuration"):
            mutate(api,"/fleet",{"confirm":confirm,"values":{"operating_mode":mode,"sample_seconds":interval,"ambient_c":ambient}},"Fleet configuration saved")
    if not k:
        return
    p=api.get("/settings/"+k)
    st.subheader("Node policy")
    with st.form("policy_"+k):
        values={}
        for group,fields in GROUPS.items():
            with st.expander(group,expanded=group=="Temperature and trend"):
                cols=st.columns(2)
                for j,(field,label) in enumerate(fields.items()):
                    val=p[field]
                    values[field]=cols[j%2].number_input(label,value=val,step=1 if isinstance(val,int) else 0.01,key=f"policy_{k}_{field}")
        levels=["WARNING","CRITICAL"]
        values["alert_minimum"]=st.selectbox("Fleet alert feed minimum severity",levels,index=levels.index(p["alert_minimum"]))
        confirm=st.checkbox("Confirm threshold and control changes",key="policy_confirm_"+k)
        if st.form_submit_button("Save node policy",type="primary"):
            mutate(api,"/settings/"+k,{"values":values,"confirm":confirm},"Node policy saved")
