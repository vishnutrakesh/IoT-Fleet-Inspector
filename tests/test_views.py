import os
import subprocess
import sys
import time
import unittest
import socket
from unittest.mock import patch
import httpx
from streamlit.testing.v1 import AppTest

class Views(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            port=s.getsockname()[1]
        cls.url=f"http://127.0.0.1:{port}"
        cls.env=patch.dict(os.environ,FLEET_API_URL=cls.url,FLEET_API_TOKEN="ui-integration",FLEET_DB=":memory:")
        cls.env.start()
        cls.process=subprocess.Popen([sys.executable,"-m","uvicorn","backend.api:create_app","--factory",
            "--port",str(port),"--log-level","error"])
        for _ in range(100):
            try:
                if httpx.get(cls.url+"/api/health",trust_env=False,timeout=1).is_success:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            cls.tearDownClass()
            raise RuntimeError("API startup failed")
    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        cls.process.wait(timeout=8)
        cls.env.stop()
    def test_overview_and_details(self):
        app=AppTest.from_file("dashboard/app.py",default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertIn("Node inventory",[h.value for h in app.subheader])
        app.radio(key="navigation").set_value("Node details").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertIn("Sensor history",[h.value for h in app.subheader])
        app.selectbox(key="node_selector").set_value("sim-03").run()
        self.assertFalse(app.exception)

    def post(self,path,body):
        r=httpx.post(self.url+"/api"+path,json=body,headers={"Authorization":"Bearer ui-integration"},trust_env=False,timeout=5)
        self.assertTrue(r.is_success,r.text)
        return r.json()

    def test_control_centre_diagnostics_and_reset_button(self):
        time.sleep(4)
        self.post("/simulation/sim-01",{"op":"inject","kind":"heat","severity":1})
        time.sleep(6)
        app=AppTest.from_file("dashboard/app.py",default_timeout=20).run()
        # the mode indicator and the reset control are on every page
        self.assertTrue(any("SIMULATION MODE" in m.value for m in app.markdown))
        self.assertTrue(any("Reset Simulation" in e.label for e in app.expander))
        app.radio(key="navigation").set_value("Control centre").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        subs=[h.value for h in app.subheader]
        for name in ("All monitored parameters","Recovery","Corrections being performed","Alerts"):
            self.assertIn(name,subs)
        app.radio(key="navigation").set_value("Diagnostics").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        app.radio(key="navigation").set_value("Fan control").run()
        self.assertFalse(app.exception)
        # reset: disabled until confirmed, then wipes the simulation and confirms visually
        go=app.button(key="reset_sim_go")
        self.assertTrue(go.disabled)
        app.checkbox(key="reset_sim_confirm").check().run()
        app.button(key="reset_sim_go").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Simulation reset complete" in x.value for x in app.success))
        r=httpx.get(self.url+"/api/simulation/sim-01",headers={"Authorization":"Bearer ui-integration"},trust_env=False).json()
        self.assertEqual(r["faults"],{})
        self.assertEqual(httpx.get(self.url+"/api/incidents",params={"node":"sim-01"},headers={"Authorization":"Bearer ui-integration"},trust_env=False).json(),[])

    def test_reset_button_is_disabled_in_hardware_mode(self):
        fleet=httpx.get(self.url+"/api/fleet",headers={"Authorization":"Bearer ui-integration"},trust_env=False).json()
        try:
            self.post("/fleet",{"values":fleet|{"operating_mode":"hardware"},"confirm":True})
            app=AppTest.from_file("dashboard/app.py",default_timeout=15).run()
            self.assertFalse(app.exception)
            self.assertTrue(app.button(key="reset_sim_disabled").disabled)
            self.assertTrue(any("HARDWARE MODE" in m.value for m in app.markdown))
        finally:
            self.post("/fleet",{"values":fleet,"confirm":True})
