"""Optional Chromium smoke test. Run with python -m tests.browser_check [--screenshots DIRECTORY]."""
import argparse
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from backend.config import ROOT,load_config
from backend.operations import simulate
from backend.service import Service
from backend.storage import Store

def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]

def test_browser(out=None):
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory() as d:
        api_port,ui_port=free_port(),free_port()
        dbpath=Path(d)/"browser.sqlite3"
        config=load_config()
        db=Store(dbpath,config)
        now=int(time.time())-112
        svc=Service(db,config,lambda:now)
        for i in range(110):
            now+=1
            if i==25:
                simulate(svc,"sim-01","inject","heat",1,"temperature_c",True)
            if i==70:
                simulate(svc,"sim-02","inject","blockage",.91,"temperature_c",True)
            if i==88:
                simulate(svc,"sim-03","inject","humidity_high",.62,"temperature_c",True)
            svc.tick(now)
        db.close()
        env=dict(os.environ,FLEET_DB=str(dbpath),FLEET_API_PORT=str(api_port),FLEET_UI_PORT=str(ui_port),
                 FLEET_API_TOKEN=secrets.token_urlsafe(24))
        env.pop("FLEET_MQTT_HOST",None)
        proc=subprocess.Popen([sys.executable,"run.py"],cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        url=f"http://127.0.0.1:{ui_port}"
        try:
            for _ in range(120):
                try:
                    if httpx.get(url+"/_stcore/health",trust_env=False,timeout=.5).is_success:
                        break
                except httpx.HTTPError:
                    time.sleep(.1)
            with sync_playwright() as pw:
                extra=os.getenv("FLEET_BROWSER_EXECUTABLE")
                b=pw.chromium.launch(executable_path=extra or None,args=["--no-sandbox","--disable-dev-shm-usage","--no-zygote","--single-process","--disable-gpu"])
                page=b.new_page(viewport={"width":1500,"height":1080},device_scale_factor=1)
                page.goto(url)
                page.get_by_text("Node inventory",exact=True).wait_for(timeout=30000)
                page.get_by_text("sim-03 · simulated · Rack B · 01",exact=True).wait_for()
                page.locator(".js-plotly-plot").first.wait_for()
                if out:
                    out.mkdir(parents=True,exist_ok=True)
                    page.screenshot(path=str(out/"fleet-overview.png"),animations="disabled")
                def navigate(name):
                    page.get_by_test_id("stSidebar").get_by_text(name,exact=True).click()
                    page.get_by_role("heading",name=name,exact=True).wait_for()
                    assert not page.get_by_test_id("stException").count()
                navigate("Incident centre")
                page.get_by_text("Incident timeline",exact=True).wait_for()
                if out:
                    page.screenshot(path=str(out/"incident-centre.png"),animations="disabled")
                navigate("Simulation control")
                page.get_by_role("button",name="Apply fault",exact=True).click()
                page.get_by_text("Fault applied",exact=True).wait_for()
                page.get_by_role("button",name="Remove",exact=True).first.click()
                page.get_by_text("Fault removed",exact=True).wait_for()
                page.get_by_role("button",name="Stop simulation",exact=True).click()
                page.get_by_role("button",name="Start simulation",exact=True).click()
                page.get_by_role("button",name="Stop simulation",exact=True).wait_for()
                page.get_by_text("Clear injected faults and restart this virtual node in AUTO",exact=True).click()
                page.get_by_role("button",name="Reset node",exact=True).click()
                page.get_by_text("Virtual node restarted",exact=True).wait_for()
                navigate("Fan control")
                page.get_by_text("Confirm transfer of control",exact=True).click()
                page.get_by_role("button",name="Switch to MANUAL",exact=True).click()
                page.get_by_text("Manual fan PWM (%)",exact=True).wait_for()
                page.get_by_text("Confirm manual fan setpoint",exact=True).click()
                page.get_by_role("button",name="Apply fan command",exact=True).click()
                page.get_by_text("Manual command submitted",exact=False).first.wait_for()
                navigate("AI diagnosis")
                page.get_by_text("Measured evidence",exact=True).wait_for()
                navigate("History and reports")
                page.get_by_text("Prepare telemetry CSV",exact=True).click()
                page.get_by_text("Download telemetry CSV",exact=True).wait_for()
                navigate("Settings")
                page.get_by_text("Save node policy",exact=True).wait_for()
                navigate("Control centre")
                page.get_by_text("All monitored parameters",exact=True).wait_for()
                page.get_by_text("Corrections being performed",exact=True).wait_for()
                if out:
                    page.screenshot(path=str(out/"control-centre.png"),animations="disabled")
                navigate("Diagnostics")
                page.get_by_text("Trends & prediction",exact=True).wait_for()
                assert page.get_by_text("SIMULATION MODE",exact=False).count()
                page.get_by_text("Reset Simulation",exact=False).first.click()
                page.get_by_text("I understand this erases simulation history",exact=True).click()
                page.get_by_role("button",name="Reset Simulation now",exact=True).click()
                page.get_by_text("Simulation reset complete",exact=False).first.wait_for()
                if out:
                    page.screenshot(path=str(out/"reset-simulation.png"),animations="disabled")
                navigate("Fleet overview")
                page.set_viewport_size({"width":390,"height":820})
                page.get_by_text("Node inventory",exact=True).wait_for()
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 3")
                assert not page.get_by_test_id("stException").count()
                b.close()
                print("PASS: live fleet, charts, incident history, inject/remove, stop/start, manual fan, diagnosis, control centre, diagnostics, Reset Simulation, export, settings and mobile overflow")
        finally:
            proc.terminate()
            proc.wait(timeout=15)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--screenshots",type=Path)
    test_browser(p.parse_args().screenshots)
