from html import escape
import time
import streamlit as st
from .visuals import METRICS,badge,chart,metric,stamp,table,tiles

def inspect_node(k):
    st.session_state.navigation="Node details"
    st.session_state.node_selector=k

def overview(api):
    nodes=api.get("/nodes")
    enabled_ids={n["id"] for n in nodes}
    inc=[i for i in api.get("/incidents",status="open",limit=5000) if i["node"] in enabled_ids]
    live=[n["latest"] for n in nodes if n["latest"]]
    temps=[f["values"]["temperature_c"] for f in live if f["values"]["temperature_c"] is not None]
    watts=[f["values"]["power_w"] for f in live if f["values"]["power_w"] is not None]
    healthy=sum(n["health"]=="NORMAL" for n in nodes)
    tiles([("Nodes online",f"{len(live)} / {len(nodes)}",f"{healthy} healthy"),
           ("Active incidents",str(len(inc)),f"{sum(i['severity']=='CRITICAL' for i in inc)} critical"),
           ("Mean temperature",metric(sum(temps)/len(temps) if temps else None,"°C"),f"Peak {metric(max(temps) if temps else None,'°C')}"),
           ("Fleet power",metric(sum(watts) if watts else None,"W"),f"{len(watts)} reporting power")])
    with st.container(border=True):
        st.subheader("Fleet telemetry")
        col,period=st.columns([3,1])
        field=col.radio("Metric",["Temperature","Power","Airflow"],horizontal=True,label_visibility="collapsed",key="fleet_metric")
        minutes=period.selectbox("Time window",[2,10,30],format_func=lambda x:f"Last {x} min",label_visibility="collapsed",key="fleet_window")
        histories=[(n["name"],api.get(f"/nodes/{n['id']}/telemetry",start=time.time()-60*minutes,limit=4000)) for n in nodes]
        if any(frames for _,frames in histories):
            st.plotly_chart(chart(histories,{"Temperature":"temperature_c","Power":"power_w","Airflow":"airflow_m_s"}[field]),width="stretch",key="fleet_chart")
        else:
            st.info("Waiting for the first timestamped readings.")
    with st.container(border=True):
        st.subheader("Node inventory")
        for offset in range(0,len(nodes),3):
            cards=st.columns(3)
            for card,n in zip(cards,nodes[offset:offset+3]):
                with card.container(border=True):
                    st.markdown(f'**{escape(n["name"])}** &nbsp; {badge(n["health"])}',unsafe_allow_html=True)
                    st.caption(f'{n["id"]} · {n["source"]} · {n["location"]}')
                    vals=(n["latest"] or {}).get("values",{})
                    st.write(metric(vals.get("temperature_c"),"°C")+"  ·  "+metric(vals.get("power_w"),"W"))
                    st.button("Inspect node",key="inspect_"+n["id"],on_click=inspect_node,args=(n["id"],))
        rows=[]
        for n in nodes:
            f=n["latest"] or {}
            v=f.get("values",{})
            rows.append([f"<b>{escape(n['name'])}</b><br><span class='muted'>{escape(n['id'])} · {escape(n['source'])}</span>",
                         badge(n["health"]),metric(v.get("temperature_c"),"°C"),metric(v.get("humidity_rh_pct"),"%"),
                         metric(v.get("airflow_m_s"),"m/s",2),metric(v.get("power_w"),"W"),metric(v.get("fan_rpm"),"",0),
                         metric(f.get("actuator",{}).get("fan_pwm_pct"),"%",0),str(n["incidents"]),stamp(n["last_seen"])])
        with st.expander("All sensor readings"):
            table(["Node / source","Health","Temp.","Humidity","Airflow","Power","RPM","PWM","Incidents","Last reading"],rows)
        counts={s:sum(n["health"]==s for n in nodes) for s in ("NORMAL","WARNING","CRITICAL","RECOVERING","FAULT","STALE","OFFLINE","AWAITING")}
        st.caption(" · ".join(f"{s.title()} {v}" for s,v in counts.items() if v or s in ("NORMAL","WARNING","CRITICAL","OFFLINE")))
    left,right=st.columns(2)
    with left.container(border=True):
        st.subheader("Active incidents")
        minimums={n["id"]:n["settings"]["alert_minimum"] for n in nodes}
        visible=[i for i in inc if i["severity"]=="CRITICAL" or minimums.get(i["node"])!="CRITICAL"]
        if visible:
            for i in sorted(visible,key=lambda i:i["severity"]!="CRITICAL")[:5]:
                st.markdown(f"{badge(i['severity'])} &nbsp; {escape(i['diagnosis']['suspected_cause'])} · {escape(i['node'])}",unsafe_allow_html=True)
        else:
            st.caption("No active incidents match the node alert preferences.")
    with right.container(border=True):
        st.subheader("Recent activity")
        events=api.get("/events",limit=5)
        if events:
            table(["Time","Node","Event"],[[stamp(e["t"]),escape(e["node"] or "Fleet"),escape(e["type"].replace("_"," ").title())] for e in events])
        else:
            st.caption("Waiting for the first fleet event.")


def node_detail(api,k):
    n=api.get(f"/nodes/{k}")
    f=n["latest"] or {}
    st.markdown(f'{badge(n["health"])} &nbsp; {escape(n["location"])} · {escape(n["source"].title())} · {n["mode"]} · Last reading {stamp(n["last_seen"])}',unsafe_allow_html=True)
    if n["freshness"]!="LIVE":
        st.warning(f'{n["freshness"]} · Current readings unavailable. Historical readings retain their original timestamps.')
    v=f.get("values",{})
    tiles([(METRICS[m][0],metric(v.get(m),METRICS[m][1],2 if m=="airflow_m_s" else 1),
            f.get("quality",{}).get(m,n["freshness"]).title()) for m in ("temperature_c","humidity_rh_pct","airflow_m_s","power_w")])
    if n["override"]:
        st.warning(n["override"])
    left,right=st.columns(2)
    left.metric("Measured fan speed",metric(v.get("fan_rpm"),"RPM",0))
    right.metric("Applied PWM",metric(f.get("actuator",{}).get("fan_pwm_pct"),"%",0))
    with st.container(border=True):
        st.subheader("Sensor history")
        a,b=st.columns([3,1])
        field=a.selectbox("Sensor",list(METRICS),format_func=lambda x:METRICS[x][0],key=f"field_{k}")
        minutes=b.selectbox("Time window",[2,10,30,60],format_func=lambda x:f"Last {x} min",key=f"window_{k}")
        history=api.get(f"/nodes/{k}/telemetry",start=time.time()-minutes*60,limit=5000)
        if history:
            st.plotly_chart(chart([(n["name"],history)],field),width="stretch",key=f"node_chart_{k}")
        else:
            st.caption("No readings in this window.")
    with st.expander("Sensor quality and filtered readings"):
        rows=[[name,metric(v.get(m),unit,2),metric(f.get("filtered",{}).get(m),unit,2),
               escape(f.get("quality",{}).get(m,n["freshness"])),escape(f.get("states",{}).get(m,n["health"]))]
              for m,(name,unit) in METRICS.items() if m!="fan_pwm_pct"]
        table(["Sensor","Raw valid value","Median","Quality","State"],rows)
    with st.container(border=True):
        st.subheader("Health timeline")
        events=[ev for ev in api.get("/events",node=k,limit=200) if ev["type"].startswith("NODE_")]
        if events:
            table(["UTC","State"],[[stamp(ev["t"]),badge(ev["type"].removeprefix("NODE_"))] for ev in events[:15]])
        else:
            st.caption("No recorded state changes.")
    open_items=api.get("/incidents",node=k,status="open")
    st.subheader("Active alerts")
    if not open_items:
        st.caption("No active alerts for this node.")
    for incident in open_items:
        st.write(incident["severity"]+" · "+incident["diagnosis"]["suspected_cause"])

