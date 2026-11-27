from datetime import datetime, timezone
from html import escape
import plotly.graph_objects as go
import streamlit as st

METRICS={"temperature_c":("Temperature","°C"),"humidity_rh_pct":("Humidity","% RH"),
         "airflow_m_s":("Airflow","m/s"),"power_w":("Power","W"),"fan_rpm":("Fan speed","RPM"),
         "fan_pwm_pct":("Fan command","%"),"voltage_v":("Bus voltage","V"),"current_a":("Current","A")}
COLORS=["#63d8b1","#88adff","#e4b57a","#c497ed","#65cedd"]
TINT={"NORMAL":"#70dfb2","RECOVERED":"#70dfb2","WARNING":"#efbf73","RECOVERING":"#88b8ff",
      "CRITICAL":"#ff9395","FAULT":"#eba1de","OFFLINE":"#aab5c0","STALE":"#efbf73","AWAITING":"#acb8c1",
      "NOMINAL":"#70dfb2","CORRECTING":"#efbf73","STABILIZING":"#88b8ff","ALERT":"#efbf73","DEGRADED":"#eba1de","EMERGENCY":"#ff9395",
      "FAILSAFE":"#ff9395","SAFE_STATE":"#ff9395","UNAVAILABLE":"#aab5c0","DISABLED":"#aab5c0","VERIFYING":"#88b8ff","EFFECTIVE":"#70dfb2",
      "INEFFECTIVE":"#ff9395","ACTIVE":"#efbf73"}

def stamp(t):
    return datetime.fromtimestamp(t,timezone.utc).strftime("%H:%M:%S UTC") if t is not None else "Awaiting data"

def badge(state):
    color=TINT.get(state,"#abc8d6")
    return f'<span class="tag" style="color:{color}"><i></i>{escape(str(state).replace("_"," ").title())}</span>'

def metric(v,unit="",digits=1):
    return "—" if v is None else f"{v:,.{digits}f} {unit}".strip()

def tiles(items):
    cells=[]
    for title,value,note in items:
        cells.append(f'<div class="kpi"><div class="ey">{escape(title)}</div><strong>{escape(value)}</strong><small>{escape(note)}</small></div>')
    st.markdown('<div class="tiles">'+"".join(cells)+'</div>',unsafe_allow_html=True)

def table(headers,rows):
    cols="".join(f"<th>{escape(h)}</th>" for h in headers)
    body="".join("<tr>"+"".join(f"<td>{x}</td>" for x in r)+"</tr>" for r in rows)
    st.markdown(f'<div class="gridwrap"><table class="grid"><thead><tr>{cols}</tr></thead><tbody>{body}</tbody></table></div>',unsafe_allow_html=True)

def chart(series,field,height=255):
    fig=go.Figure()
    unit=METRICS[field][1]
    for i,(name,frames) in enumerate(series):
        xs,ys=[],[]
        previous=None
        for f in frames:
            if previous is not None and f["t"]-previous>3:
                xs.append(datetime.fromtimestamp(previous+0.01,timezone.utc))
                ys.append(None)
            xs.append(datetime.fromtimestamp(f["t"],timezone.utc))
            ys.append(f["actuator"]["fan_pwm_pct"] if field=="fan_pwm_pct" else f["values"].get(field))
            previous=f["t"]
        fig.add_scatter(x=xs,y=ys,name=name,mode="lines+markers" if len(frames)<3 else "lines",connectgaps=False,
                        line={"width":2.3,"color":COLORS[i%len(COLORS)]},
                        hovertemplate="%{x|%H:%M:%S} UTC<br>%{y:.2f} "+unit+"<extra>%{fullData.name}</extra>")
    fig.update_layout(height=height,margin=dict(l=7,r=14,t=15,b=5),paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",font=dict(color="#aabcc2",size=12),hovermode="x unified",
        legend=dict(orientation="h",y=-0.2),uirevision=field,showlegend=len(series)>1,
        xaxis=dict(showgrid=False,tickformat="%H:%M:%S",title=None),
        yaxis=dict(gridcolor="#2a363e",zeroline=False,title=unit))
    return fig
