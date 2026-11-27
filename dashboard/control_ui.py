"""Control centre, diagnostics, mode indicator and the Reset Simulation control."""
from html import escape
import httpx
import streamlit as st
from .operations_ui import mutate, when
from .visuals import badge, metric, stamp, table, tiles

MODE_NOTE = {"simulation": ("SIMULATION", "#88adff", "All nodes are virtual. Faults can be injected and the simulation can be reset."),
             "mixed": ("MIXED", "#e4b57a", "Virtual and physical nodes run together. Reset Simulation touches only the virtual ones."),
             "hardware": ("HARDWARE", "#70dfb2", "Physical nodes only. Simulation tools are disabled; nothing here can reset hardware.")}


def mode_pill(mode):
    label, color, note = MODE_NOTE.get(mode, (mode.upper(), "#abc8d6", ""))
    st.markdown(f'<div class="modepill" style="border-color:{color};color:{color}" title="{escape(note)}"><i style="background:{color}"></i>{label} MODE</div>',
                unsafe_allow_html=True)
    st.caption(note)


def reset_simulation_control(api):
    """Always visible. Disabled (with the reason) in hardware mode. Never addresses hardware."""
    try:
        state = api.get("/simulation-reset")
    except (ValueError, httpx.HTTPError) as e:
        st.error(f"Reset unavailable · {e}")
        return
    st.markdown("**Simulation**")
    if not state["available"]:
        st.button("⟲ Reset Simulation", disabled=True, key="reset_sim_disabled", width="stretch")
        st.caption(state["reason"])
        return
    with st.expander("⟲ Reset Simulation", expanded=False):
        st.caption("Clears every injected fault, alert, simulated event/history, recovery state and controller memory of the virtual nodes, "
                   "and restarts them clean. Physical hardware is never contacted.")
        sure = st.checkbox("I understand this erases simulation history", key="reset_sim_confirm")
        if st.button("Reset Simulation now", type="primary", disabled=not sure, key="reset_sim_go", width="stretch"):
            result = api.post("/simulation/reset", {"confirm": True})
            st.session_state["reset_result"] = result
            st.session_state["notice"] = ("Simulation reset complete · " if result["ok"] else "Simulation reset finished with failed checks · ") + \
                f"{len(result['nodes'])} virtual node(s) restarted, hardware untouched" if result["hardware_isolated"] else "Simulation reset · hardware isolation check FAILED"
            st.rerun()
    last = state.get("last")
    if last:
        st.caption("Last reset · " + when(last["at"]))
    res = st.session_state.get("reset_result")
    if res:
        with st.expander("Reset verification", expanded=False):
            for c in res["checks"]:
                st.write(("✅ " if c["ok"] else "❌ ") + c["name"])


STATE_HELP = {"NOMINAL": "Everything is inside its normal band.", "CORRECTING": "A correction is actively running.",
              "RECOVERING": "Cause removed. Restoring settings step by step and watching for stability.",
              "STABILIZING": "Restoration finished. Confirming everything stays in range.",
              "EMERGENCY": "Independent protection is in command.", "FAILSAFE": "A sensor or link is lost: holding a safe configuration.",
              "SAFE_STATE": "Latched safe state: operator action is required to leave it.", "DEGRADED": "An actuator is not responding as expected.",
              "ALERT": "An abnormal condition has been detected."}


def _bar(label, value, note=""):
    st.progress(max(0.0, min(1.0, value)), text=label + (" · " + note if note else ""))


def control_center(api, k):
    c = api.get(f"/nodes/{k}/control")
    if not c.get("enabled", True):
        st.info("This node is not active in the current operating mode.")
        return
    st.markdown(f'<div class="phase"><span class="ey">Control state</span> {badge(c["state"])} &nbsp; '
                f'<span class="muted">{escape(STATE_HELP.get(c["state"], ""))}</span></div>', unsafe_allow_html=True)
    if "parameters" not in c or not c["parameters"]:
        st.info("Waiting for the first live reading from this node.")
        return
    mode = c["mode"]
    tiles([("Control mode", mode, c["source"].title()),
           ("Fan", f'{c["fan"]["now"]}%', f'baseline {c["fan"]["baseline"]}% · target {c["fan"]["target"] if c["fan"]["target"] is not None else "—"}%'),
           ("Load limit", f'{c["load"]["now"]}%' if c["load"]["supported"] else "n/a", f'baseline {c["load"]["baseline"]}%' if c["load"]["supported"] else "no load actuator"),
           ("Command delivery", metric(c["delivery"]["success_pct"], "%", 0), f'{c["delivery"]["acknowledged"]}/{c["delivery"]["commands"]} acked, 10 min')])
    if c["safety"].get("latched"):
        st.error("SAFE STATE LATCHED · " + str(c["safety"]["latched"]) + ". Outputs are held safe until an operator clears it after inspection.")
        with st.form("clear_safe_" + k):
            note = st.text_input("Inspection note")
            ok = st.checkbox("I inspected the equipment and want to leave the safe state")
            if st.form_submit_button("Clear safe state"):
                mutate(api, f"/nodes/{k}/safe-state/clear", {"confirm": ok, "note": note}, "Safe state cleared")
    elif c["safety"].get("label"):
        st.warning(c["safety"]["label"] + " · independent protection has priority over every other control.")
    if c.get("damped"):
        st.info("Oscillation guard active: the controller detected repeated reversals and is moving more slowly.")
    left = st.container()                    # the parameter table needs the full width
    with left.container(border=True):
        st.subheader("All monitored parameters")
        rows = []
        for p in c["parameters"]:
            val = metric(p["value"], p["unit"], p["digits"]) if p["value"] is not None else "—"
            if p["kind"] == "actuator":
                sp = f'baseline {p["setpoint"]}' if p["setpoint"] else "—"
            else:
                sp = escape(str(p["setpoint"] or "—"))
            fixes = "; ".join(escape(x["action"]) for x in p["corrections"]) or ("—" if not p["adjusted"] else "adjusted")
            rows.append([escape(p["label"]) + (" 🛡" if p["safety_critical"] else ""), val, badge(p["state"]), sp,
                         escape(str(p["optimal"] or "—")), "● yes" if p["adjusted"] else "no", fixes,
                         escape(p["quality"].title())])
        table(["Parameter", "Current", "State", "Setpoint / baseline", "Normal range", "Adjusted", "Correction in progress", "Sensor"], rows)
        st.caption("🛡 safety-critical channel. Ranges come from this node's policy, so they change when thresholds are edited in Settings.")
    rec, orig = st.columns(2)
    with rec.container(border=True):
        st.subheader("Recovery")
        r = c["recovery"]
        if r["phase"] in ("NOMINAL",):
            st.success("Nothing to recover. Settings are at their normal values.")
        else:
            _bar("Recovery progress", r.get("progress", 0.0), r["phase"].title())
            _bar("Stability window", r.get("stable_fraction", 0.0), "everything in range")
            for name, v in r["ceilings"].items():
                if v["limit"] < 100:
                    st.caption(f'{name.title()} limit {v["limit"]}% → restoring' + (" (probing)" if v["probing"] else "") +
                               (f' · {v["restore_failures"]} failed restore(s)' if v["restore_failures"] else ""))
    with orig.container(border=True):
        st.subheader("Original setpoint vs current")
        table(["", "Original", "Now"],
              [["Temperature target", f'{c["policy_setpoint_c"]:.1f} °C', metric(next((p["value"] for p in c["parameters"] if p["key"] == "temperature_c"), None), "°C")],
               ["Fan", f'{c["fan"]["baseline"]}%', f'{c["fan"]["now"]}%'],
               ["Load limit", f'{c["load"]["baseline"]}%', f'{c["load"]["now"]}%' if c["load"]["supported"] else "n/a"]])
    a, b = st.columns(2)
    with a.container(border=True):
        st.subheader("Corrections being performed")
        if c["corrections"]:
            table(["Correction", "Parameter", "Action", "Status"],
                  [[escape(x["id"].replace("_", " ")), escape(x["parameter"]), escape(x["action"]), badge(x["status"].upper())] for x in c["corrections"]])
        else:
            st.caption("No active corrections.")
        if c["causes"]:
            st.markdown("**Root cause(s)**")
            for x in c["causes"]:
                st.write(f'• {x["cause"]} → _{x["action"]}_')
    with b.container(border=True):
        st.subheader("Alerts")
        items = api.get("/incidents", node=k, status="open", limit=10)
        if not items:
            st.caption("No open alerts.")
        for i in items:
            st.markdown(badge(i["severity"]) + " " + escape(i["diagnosis"]["suspected_cause"]), unsafe_allow_html=True)
    st.subheader("Recent control activity")
    ev = api.get("/events", node=k, limit=40)
    prefixes = ("CONTROL_", "LOAD_SHED", "RESTORE_", "RECOVERY_", "SAFETY_", "SAFE_STATE_", "CORRECTION_", "CONFLICT_", "OSCILLATION_",
                "WATCHDOG_", "ACTUATOR_", "SENSOR_INCONSISTENT", "MANUAL_EXPIRED", "SIMULATION_RESET")
    interesting = [e for e in ev if e["type"].startswith(prefixes)]
    if interesting:
        table(["Time", "Event", "Detail"], [[stamp(e["t"]), escape(e["type"].replace("_", " ").title()),
              escape(", ".join(f"{a}={b}" for a, b in list(e["detail"].items())[:4]) if isinstance(e["detail"], dict) else "")] for e in interesting[:14]])
    else:
        st.caption("No control activity yet.")


def diagnostics_page(api, k):
    c = api.get(f"/nodes/{k}/control")
    if not c.get("parameters"):
        st.info("Waiting for the first live reading from this node.")
        return
    d = c["diagnostics"]
    t1, t2, t3, t4 = st.tabs(["Trends & prediction", "Control diagnostics", "Predictive maintenance", "Performance"])
    with t1:
        rows = []
        for name, v in d["trends"].items():
            eta = v.get("eta_s")
            rows.append([escape(name), metric(v["value"], "", 2), metric(v["slope"], "/s", 3),
                         (f"{eta:.0f} s to limit" if eta else "—"), "⚠ rising toward limit" if v["flag"] else "stable"])
        table(["Channel", "Value", "Slope", "Prediction", "Assessment"], rows)
    with t2:
        pid = d["pid"]
        tiles([("PID output", f'{pid["out"]}%', "saturated" if pid["saturated"] else "linear"),
               ("P / I / D", f'{pid["p"]:.0f} / {pid["i"]:.1f} / {pid["d"]:.1f}', f'Kp {pid["kp"]} · Ki {pid["ki"]} · Kd {pid["kd"]}'),
               ("Oscillation", f'{d["oscillation"]["reversals_recent"]} / {d["oscillation"]["limit"]}', f'reversals in {d["oscillation"]["window_s"]} s'),
               ("Conflicts resolved", str(d["conflicts"]["total"]), (str(d["conflicts"]["last"]["dropped"]) + " yielded") if d["conflicts"]["last"] else "none")])
        fr, lr = d["fan_response"], d["load_response"]
        st.write(f'**Fan actuator response** · {fr["status"]}   **Load actuator response** · {lr["status"]}   '
                 f'**Power plausibility (V×I)** · {"consistent" if d["plausibility"]["power_vi_consistent"] else "INCONSISTENT"} '
                 f'({d["plausibility"]["deviation_pct"]:.1f}% deviation)')
        w = d["watchdog"]
        st.write(f'**Watchdog** · last frame {stamp(w["last_frame"])} · timeout {w["timeout_s"]} s · losses {w["losses"]}' + (" · LOST" if w["lost_since"] else ""))
        if d["sensor_quality"]:
            st.warning("Sensor quality: " + ", ".join(f"{a} {b}" for a, b in d["sensor_quality"].items()))
    with t3:
        m = c["maintenance"]
        tiles([("Fan efficiency", metric(m["fan_efficiency_pct"], "%", 0), m["fan_status"]), ("Airflow path", metric(m["airflow_path_pct"], "%", 0), m["airflow_status"]),
               ("Mean fan duty", metric(m["mean_fan_duty_pct"], "%", 0), "this session")])
        st.caption(m["note"])
    with t4:
        pf = c["performance"]
        st.json(pf, expanded=True)
