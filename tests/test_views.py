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
