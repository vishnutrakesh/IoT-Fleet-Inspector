from datetime import datetime,timezone
from html import escape
import json
import time

import streamlit as st
from .visuals import METRICS,badge,chart,metric,stamp,table,tiles

def when(t):
    return datetime.fromtimestamp(t,timezone.utc).strftime("%d %b %Y · %H:%M:%S UTC") if t else "—"

def target(c):
    p=c["payload"]
    return p.get("target_pwm_pct",p.get("target_load_pct"))

def mutate(api,path,body,message):
    result=api.post(path,body)
    if isinstance(result,dict) and result.get("command_id"):
        message+=f" · {result['command_id'][:8]}"
    st.session_state["notice"]=message
    st.rerun()

@st.fragment(run_every="2s")
def sensor_strip(_api,k):
    from httpx import HTTPError
    try:
        n=_api.get(f"/nodes/{k}")
        f=n["latest"] or {}
        v=f.get("values",{})
        tiles([("Temperature",metric(v.get("temperature_c"),"°C"),n["freshness"]),
               ("Airflow",metric(v.get("airflow_m_s"),"m/s",2),n["source"].title()),
               ("Measured fan",metric(v.get("fan_rpm"),"RPM",0),stamp(n["last_seen"])),
               ("Applied PWM",metric(f.get("actuator",{}).get("fan_pwm_pct"),"%",0),n["mode"])])
        if n["override"]:
            st.warning(n["override"]+" · Local protection has priority.")
        incidents=_api.get("/incidents",node=k,status="open",limit=4)
        for i in incidents:
            st.caption(f"{i['severity']} · {i['diagnosis']['suspected_cause']} · {i['outcome'].replace('_',' ').lower()}")
    except (ValueError,HTTPError) as e:
        st.error(f"Live feedback unavailable · {e}")

def sim_panel(api,k):
    if not k:
        st.info("Enable simulation or mixed mode in Settings to use virtual servers.")
        return
    state=api.get("/simulation/"+k)
    path="/simulation/"+k
    sensor_strip(api,k)
    with st.container(border=True):
        st.subheader("Fault injection")
        kinds=state["catalog"]
        kind=st.selectbox("Fault",list(kinds),format_func=kinds.get,key=f"fault_{k}")
        with st.form(f"inject_{k}_{kind}"):
            sensor=st.selectbox("Affected sensor",[m for m in METRICS if m!="fan_pwm_pct"],format_func=lambda x:METRICS[x][0]) if kind.startswith("sensor_") else "temperature_c"
            severity=st.slider("Intensity (%)",1,100,100)
            if st.form_submit_button("Apply fault",type="primary"):
                mutate(api,path,dict(op="inject",kind=kind,severity=severity/100,sensor=sensor),"Fault applied")
        if state["faults"]:
            st.markdown("**Active faults**")
            for key,f in state["faults"].items():
                left,right=st.columns([4,1])
                left.write(f"{kinds[f['kind']]} · {f['severity']:.0%}"+(f" · {METRICS[f['sensor']][0]}" if f["kind"].startswith("sensor_") else ""))
                if right.button("Remove",key=f"remove_{k}_{key}"):
                    mutate(api,path,dict(op="remove",kind=f["kind"],sensor=f["sensor"]),"Fault removed")
        else:
            st.caption("No faults injected.")
    with st.container(border=True):
        st.subheader("Simulation runtime")
        a,b=st.columns(2)
        a.write("Running" if state["running"] else "Stopped")
        if b.button("Stop simulation" if state["running"] else "Start simulation"):
            mutate(api,path,{"op":"stop" if state["running"] else "start"},"Simulation state updated")
        confirm=st.checkbox("Clear injected faults and restart this virtual node in AUTO",key="reset_confirm_"+k)
        if st.button("Reset node",disabled=not confirm):
            mutate(api,path,dict(op="reset",confirm=confirm),"Virtual node restarted")

def fan_panel(api,k):
    if st.button("Refresh control state"):
        st.rerun()
    n=api.get(f"/nodes/{k}")
    sensor_strip(api,k)
    with st.container(border=True):
        st.subheader("Control authority")
        st.write("Current mode · **"+n["mode"]+"**")
        mode="MANUAL" if n["mode"]=="AUTO" else "AUTO"
        confirm=st.checkbox("Confirm transfer of control",key="mode_confirm_"+k)
        if st.button("Switch to "+mode,disabled=not confirm or n["freshness"]!="LIVE"):
            mutate(api,f"/nodes/{k}/mode",{"mode":mode,"confirm":confirm},"Control mode updated")
    if n["mode"]=="MANUAL":
        with st.form("fan_"+k):
            p=n["settings"]
            duty=st.slider("Manual fan PWM (%)",p["pwm_min"],p["pwm_max"],n["manual_pwm"] or p["pwm_idle"])
            confirm=st.checkbox("Confirm manual fan setpoint")
            if st.form_submit_button("Apply fan command",disabled=n["freshness"]!="LIVE" or bool(n["override"])):
                mutate(api,f"/nodes/{k}/fan",dict(pwm=duty,confirm=confirm),"Manual command submitted")
        if (n["latest"] or {}).get("actuator",{}).get("load_supported"):
            with st.form("load_"+k):
                load=st.slider("Manual load limit (%)",p["load_min_pct"],100,(n["latest"]["actuator"]["load_limit_pct"] or 100))
                confirm=st.checkbox("Confirm manual load limit")
                if st.form_submit_button("Apply load limit",disabled=n["freshness"]!="LIVE" or bool(n["override"])):
                    mutate(api,f"/nodes/{k}/load",dict(pct=load,confirm=confirm),"Manual load limit submitted")
        st.caption(f"Safety limits still apply in manual mode: the fan cannot go below {p['pwm_min']}% or above {p['pwm_max']}%, "
                   f"the load limit not below {p['load_min_pct']}%, emergency protection overrides manual commands, and manual control reverts to AUTO after "
                   +(f"{p['manual_timeout_s']//60} min." if p["manual_timeout_s"] else "never (timeout disabled)."))
    @st.fragment(run_every="3s")
    def ledger():
        import httpx
        try:
            commands=api.get(f"/nodes/{k}/commands",limit=15)
            st.subheader("Command acknowledgements")
            if commands:
                table(["Issued","Actuator","Target","Reason","Status","Attempts","Applied / RPM at ack"],[[stamp(c["issued"]),"Load" if c["payload"]["action"]=="SET_LOAD_LIMIT" else "Fan",f"{target(c)}%",escape(c["payload"]["reason"]),
                    badge(c["status"]),str(c["attempts"]),f"{metric((c['ack'] or {}).get('applied_pwm_pct'),'%',0)} / {metric((c['ack'] or {}).get('fan_rpm'),'RPM',0)}"] for c in commands])
            else:
                st.caption("No commands have been issued.")
        except (ValueError,httpx.HTTPError) as e:
            st.error(str(e))
    ledger()

def diagnosis(api,k):
    items=api.get("/incidents",node=k,limit=100)
    if not items:
        st.info("No diagnoses recorded for this node.")
        return
    key=st.selectbox("Diagnosis", [i["id"] for i in items],format_func={i["id"]:f"{i['kind'].title()} · {i['id']} · {when(i['opened'])}" for i in items}.get,key="diagnosis_key")
    i=api.get("/incidents/"+key)
    d=i["diagnosis"]
    with st.container(border=True):
        st.markdown(badge(i["severity"])+" &nbsp; "+escape(i["node"])+" · "+escape(i["status"].title()),unsafe_allow_html=True)
        st.subheader(d["suspected_cause"])
        st.write(d["explanation"])
        st.caption(f"Rule confidence {d['confidence']:.0%} · Human intervention "+("required" if d["requires_human"] or i["status"]=="ESCALATED" else "not currently required"))
        table(["Ranked explanation","Rule confidence"],[[escape(r["cause"]),f"{r['confidence']:.0%}"] for r in d["ranked_causes"]])
        st.markdown("**Measured evidence**")
        for ev in d["evidence"]:
            st.text(ev)
        st.markdown("**Recommended response**")
        st.write(" ".join(d["recommended_actions"]))
    st.subheader("Actions and verification")
    for c in i["commands"]:
        st.caption(f"{stamp(c['issued'])} · {'load limit' if c['payload']['action']=='SET_LOAD_LIMIT' else 'fan'} · {c['payload']['reason']} · {target(c)}% · {c['status']}")
    if not i["commands"]:
        st.caption("No commands attached to this incident.")
    st.write(i["outcome"].replace("_"," ").title()+" · "+i["verification"].get("reason","Awaiting the next observation."))

def incident_centre(api):
    group=st.radio("Incident status",["Open","Closed","All"],horizontal=True,key="incident_status")
    items=api.get("/incidents",status=None if group=="All" else group.lower(),limit=500)
    if not items:
        st.info(f"No {group.lower() if group!='All' else 'recorded'} incidents.")
        return
    labels={i["id"]:f"{i['id']} · {i['node']} · {i['kind']} · {i['severity']}" for i in items}
    key=st.selectbox("Incident",list(labels),format_func=labels.get,key="centre_incident")
    i=api.get("/incidents/"+key)
    st.subheader(i["diagnosis"]["suspected_cause"])
    tiles([("Severity",i["severity"].title(),i["node"]),("Detected",stamp(i["opened"]),when(i["opened"]).split(" · ")[0]),
           ("Verification",i["outcome"].replace("_"," ").title(),f"{i['verification']['window_s']} s stable window")])
    st.write(i["verification"].get("reason","Awaiting observations"))
    st.caption(f"Status {i['status']} · Last detected {when(i['last_seen'])} · Acknowledged {when(i['ack'])}")
    if i["note"]:
        st.write(i["note"])
    with st.expander("Incident timeline",expanded=True):
        table(["Time","Event","Command"],[[stamp(e["t"]),escape(e["type"].replace("_"," ").title()),escape((e["command"] or "—")[:8])] for e in i["timeline"]])
    with st.expander("Evidence, measured response and verification"):
        st.json({"at_detection":i["baseline"],"diagnosis":i["diagnosis"],"verification":i["verification"],"commands":i["commands"]},expanded=False)
    if i["closed"] is None:
        with st.form("incident_actions_"+key):
            note=st.text_input("Operator note")
            confirm=st.checkbox("Confirm manual closure with this note")
            a,b=st.columns(2)
            if a.form_submit_button("Acknowledge",disabled=i["ack"] is not None):
                mutate(api,f"/incidents/{key}/acknowledge",{"note":note},"Acknowledgement recorded")
            if b.form_submit_button("Close incident"):
                mutate(api,f"/incidents/{key}/close",{"note":note,"confirm":confirm},"Manual closure recorded")
    st.download_button("Download full incident JSON",json.dumps(i,indent=2),file_name=key+".json",mime="application/json")

def reports_page(api):
    nodes=api.get("/registry")
    a,b,c=st.columns(3)
    node=a.selectbox("Node",["All"]+[n["id"] for n in nodes])
    sev=b.selectbox("Severity",["All","WARNING","CRITICAL"])
    result=c.selectbox("Verification",["All","OBSERVING","RECOVERED","PARTIALLY_RECOVERED","UNRESOLVED","INCONCLUSIVE"])
    period=st.selectbox("Detected within",["Last hour","Last 24 hours","Last 7 days","All time"])
    secs={"Last hour":3600,"Last 24 hours":86400,"Last 7 days":604800}
    start=time.time()-secs[period] if period in secs else 0
    args={k:v for k,v in {"node":node,"severity":sev,"outcome":result}.items() if v!="All"}|{"start":start}
    items=api.get("/incidents",**args,limit=500)
    if items:
        table(["Incident","Node","Detected (UTC)","Severity","Outcome"],[[escape(i["id"]),escape(i["node"]),when(i["opened"]),badge(i["severity"]),badge(i["outcome"])] for i in items])
        st.caption(f"Showing {len(items)} matches, up to 500. CSV includes all matches.")
    else:
        st.caption("No incidents match these filters.")
    csv=api.request("GET","/reports/incidents",params=args).content
    st.download_button("Download incident CSV",csv,file_name="incidents.csv",mime="text/csv")
    st.subheader("Telemetry export")
    k=st.selectbox("Export readings for",[n["id"] for n in nodes],key="reports_node")
    if k:
        if st.button("Prepare telemetry CSV"):
            data=api.request("GET","/reports/telemetry/"+k,params={"start":start}).content
            st.session_state["telemetry_export"]=(k,period,data)
        saved=st.session_state.get("telemetry_export")
        if saved and saved[:2]==(k,period):
            st.download_button("Download telemetry CSV",saved[2],file_name=k+"-telemetry.csv",mime="text/csv")
