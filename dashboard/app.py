from pathlib import Path
import httpx
import streamlit as st
from dashboard.client import Api
from dashboard.pages_ui import overview,node_detail
from dashboard.operations_ui import sim_panel,fan_panel,diagnosis,incident_centre,reports_page
from dashboard.settings_ui import settings
from dashboard.control_ui import control_center,diagnostics_page,mode_pill,reset_simulation_control

st.set_page_config(page_title="Fleet Inspector",page_icon="◈",layout="wide",initial_sidebar_state="expanded")
st.markdown("<style>"+Path(__file__).with_name("style.css").read_text()+"</style>",unsafe_allow_html=True)
@st.cache_resource
def connection():
    return Api()
api=connection()
with st.sidebar:
    st.markdown('<div class="brand"><span class="mark"><b></b><b></b><b></b></span>Fleet Inspector</div>',unsafe_allow_html=True)
    page=st.radio("Workspace",["Fleet overview","Control centre","Node details","AI diagnosis","Diagnostics","Incident centre","Fan control","Simulation control","History and reports","Settings"],key="navigation")
    st.divider()
    @st.fragment(run_every="5s")
    def connection_status():
        try:
            h=api.get("/health")
            st.caption("CONNECTION")
            mode_pill(h["operating_mode"])
            st.caption(f"Backend {h['backend']} · SQLite {h['database']}  \nMQTT {h['mqtt']} · Simulation via {h['simulation_transport']}")
        except (ValueError,httpx.HTTPError) as e:
            st.error(f"Backend unavailable · {e}")
    connection_status()
    st.divider()
    reset_simulation_control(api)
st.title(page)
node_id=None
if "notice" in st.session_state:
    st.success(st.session_state.pop("notice"))
if page in ("Control centre","Node details","AI diagnosis","Diagnostics","Fan control","Simulation control","Settings"):
    try:
        options=api.get("/nodes")
        if page=="Simulation control":
            options=[n for n in options if n["source"]=="simulated"]
        labels={n["id"]:f"{n['name']} · {n['id']} · {n['source']}" for n in options}
        node_id=st.selectbox("Server node",list(labels),format_func=labels.get,key="node_selector") if labels else None
    except (ValueError,httpx.HTTPError) as exc:
        st.error(str(exc))
        st.stop()
@st.fragment(run_every="3s")
def live():
    try:
        if page=='Fleet overview':
            overview(api)
        elif page=="Node details" and node_id:
            node_detail(api,node_id)
        elif page=="AI diagnosis" and node_id:
            diagnosis(api,node_id)
        elif page=="Control centre" and node_id:
            control_center(api,node_id)
        elif page=="Diagnostics" and node_id:
            diagnostics_page(api,node_id)
    except (ValueError,httpx.HTTPError) as e:
        st.error(f"Cannot load current fleet data · {e}")
if page in ("Fleet overview","Control centre","Node details","AI diagnosis","Diagnostics"):
    live()
else:
    try:
        if page=="Simulation control":
            sim_panel(api,node_id)
        elif page=="Fan control" and node_id:
            fan_panel(api,node_id)
        elif page=="Incident centre":
            if st.button("Refresh incidents"):
                st.rerun()
            incident_centre(api)
        elif page=="History and reports":
            reports_page(api)
        elif page=="Settings":
            settings(api,node_id)
    except (ValueError,httpx.HTTPError) as exc:
        st.error(f"Operation could not be completed · {exc}")
