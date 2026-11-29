import csv
import io
import json
import unittest
from fastapi.testclient import TestClient
from backend.api import create_app

class Operations(unittest.TestCase):
    def setUp(self):
        self.app=create_app(path=":memory:",token="demo",background=False)
        self.client=TestClient(self.app,headers={"Authorization":"Bearer demo"})
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.s=self.app.state.service
        self.t=self.s.clock()
        self.s.clock=lambda:self.t
        self.step(4)
    def step(self,count):
        for _ in range(count):
            self.t+=1
            self.s.tick(self.t)
    def post(self,path,data):
        r=self.client.post("/api"+path,json=data)
        self.assertEqual(r.status_code,200,r.text)
        return r.json()
    def test_simulation_controls_are_real(self):
        k="/simulation/sim-01"
        self.post(k,{"op":"inject","kind":"blockage","severity":.95})
        self.post(k,{"op":"inject","kind":"humidity_high"})
        self.step(20)
        incidents=self.client.get("/api/incidents",params={"node":"sim-01"}).json()
        self.assertTrue({"airflow","humidity"}<={i["kind"] for i in incidents})
        self.post(k,{"op":"remove","kind":"blockage"})
        self.post(k,{"op":"stop"})
        last=self.s.detail("sim-01")["last_seen"]
        self.step(15)
        self.assertEqual(self.s.detail("sim-01")["last_seen"],last)
        self.post(k,{"op":"start"})
        self.post(k,{"op":"reset","confirm":True})
        self.step(1)
        self.assertEqual(self.client.get("/api"+k).json()["faults"],{})
        self.assertTrue(self.s.incidents(node="sim-01"))
    def test_policies_mixed_mode_physical_source_and_filters(self):
        policy=self.post("/settings/sim-01",{"confirm":True,"values":{"persistence":4}})
        self.assertEqual(policy["persistence"],4)
        self.assertEqual(self.client.post("/api/settings/sim-01",json={"confirm":True,"values":{"pwm_max":10}}).status_code,422)
        fleet=self.client.get("/api/fleet").json()
        self.post("/fleet",{"values":fleet|{"operating_mode":"mixed"},"confirm":True})
        self.assertEqual(len(self.client.get("/api/nodes").json()),4)
        self.assertIsNone(self.s.detail("esp-01")["latest"])
        self.assertEqual(self.client.post("/api/simulation/esp-01",json={"op":"inject","kind":"power"}).status_code,422)
        self.post("/fleet",{"values":fleet|{"operating_mode":"hardware"},"confirm":True})
        self.assertEqual([n["id"] for n in self.client.get("/api/nodes").json()],["esp-01"])
        self.assertIsNone(self.s.detail("sim-01")["latest"])
    def test_reports_and_operator_workflow(self):
        self.post("/simulation/sim-01",{"op":"inject","kind":"failed_cooling","severity":1})
        self.step(70)
        i=self.client.get("/api/incidents",params={"severity":"CRITICAL","outcome":"UNRESOLVED"}).json()[0]
        self.post("/incidents/"+i["id"]+"/acknowledge",{"note":"Bench inspection"})
        detail=self.client.get("/api/reports/incidents/"+i["id"]).json()
        self.assertTrue(detail["timeline"])
        self.assertTrue(detail["commands"])
        self.assertTrue(detail["ack"])
        text=self.client.get("/api/reports/incidents",params={"outcome":"UNRESOLVED"}).text
        self.assertIn(i["id"],text)
        rows=list(csv.DictReader(io.StringIO(self.client.get("/api/reports/telemetry/sim-01").text)))
        self.assertEqual(len(rows),74)
        self.assertTrue(all(r["source"]=="simulated" for r in rows))
        self.assertGreater(max(float(r["temperature_c_raw"]) for r in rows),32)
