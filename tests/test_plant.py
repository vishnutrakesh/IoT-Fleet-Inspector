import unittest
from backend.config import load_config
from simulator.node import VirtualNode

class Plant(unittest.TestCase):
    def setUp(self):
        self.c=load_config()
        self.n=VirtualNode(self.c.nodes[0],self.c.policy,21)
    def test_response_has_inertia(self):
        cold=self.n.temperature
        self.n.inject("heat",0.75)
        a=self.n.step(1,100)["sensors"]["temperature_c"]
        b=self.n.step(1,101)["sensors"]["temperature_c"]
        self.assertLess(cold,a)
        self.assertLess(a,b)
        self.assertLess(b-a,2)
        self.n.requested=95
        self.n.step(1,102)
        self.assertLess(self.n.rpm,self.c.policy.rated_rpm*.95)
    def test_blockage_vs_fan(self):
        self.n.inject("blockage",1)
        s=self.n.step(1,100)["sensors"]
        self.assertLess(s["airflow_m_s"],0.1)
        self.assertGreater(s["fan_rpm"],1300)
        self.n.inject("fan_failure",1)
        for t in range(20):
            s=self.n.step(1,101+t)["sensors"]
        self.assertLess(s["fan_rpm"],3)
    def test_disconnect_and_network(self):
        self.n.inject("sensor_disconnect",1,"humidity_rh_pct")
        self.assertIsNone(self.n.step(1,100)["sensors"]["humidity_rh_pct"])
        self.n.inject("network",1)
        self.assertIsNone(self.n.step(1,101))
        self.assertGreaterEqual(self.n.pwm,self.c.policy.pwm_fallback)
    def test_independent_nodes_and_repeatable_traces(self):
        clone=VirtualNode(self.c.nodes[0],self.c.policy,21)
        self.assertEqual(self.n.step(1,10)["sensors"],clone.step(1,10)["sensors"])
        self.n.inject("power",1)
        self.assertGreater(self.n.step(1,11)["sensors"]["power_w"],clone.step(1,11)["sensors"]["power_w"]+80)
