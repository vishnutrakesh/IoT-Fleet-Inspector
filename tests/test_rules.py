import unittest
from backend.config import load_config
from backend.ingestion import normalize
from backend.detection import evaluate
from backend.diagnosis import assess
from backend.models import Telemetry
from simulator.node import VirtualNode

class Rules(unittest.TestCase):
    def setUp(self):
        c=load_config()
        self.p=c.policy
        self.n=VirtualNode(c.nodes[0],self.p,21)
        self.history=[]
    def feed(self,**values):
        m=self.n.step(1,1800000000+len(self.history))
        m["sensors"].update(values)
        f=normalize(Telemetry.model_validate(m),self.p,self.history)
        evaluate(f,self.history,self.p)
        self.history.append(f)
        return assess(f,self.p)
    def test_persistence_hysteresis_critical(self):
        for _ in range(2):
            self.assertNotIn("thermal",self.feed(temperature_c=28.5))
        self.assertIn("thermal",self.feed(temperature_c=28.5))
        for _ in range(4):
            self.assertIn("thermal",self.feed(temperature_c=27.7))
        for _ in range(4):
            r=self.feed(temperature_c=27.0)
        self.assertNotIn("thermal",r)
        self.assertEqual(self.feed(temperature_c=32.0)["thermal"]["severity"],"CRITICAL")
    def test_airflow_and_fan_distinguished(self):
        for _ in range(12):
            r=self.feed(airflow_m_s=.1,fan_rpm=1590)
        self.assertIn("obstruction",r["airflow"]["suspected_cause"])
        for _ in range(8):
            r=self.feed(airflow_m_s=.05,fan_rpm=0)
        self.assertIn("fan",r)
    def test_independent_humidity_power_and_early_trend(self):
        for i in range(15):
            r=self.feed(temperature_c=24+i*.12,humidity_rh_pct=77,power_w=100)
        self.assertTrue({"thermal","humidity","power"}<=r.keys())
        self.assertLess(r["thermal"]["measurements"]["values"]["temperature_c"],self.p.temp_warn)
    def test_high_heat_with_normal_cooling_and_with_power(self):
        for i in range(6):
            r=self.feed(temperature_c=30.0)
        self.assertIn("current cooling",r["thermal"]["suspected_cause"])
        for i in range(6):
            r=self.feed(temperature_c=30.0,power_w=100)
        self.assertIn("electrical",r["thermal"]["suspected_cause"])
