import copy
import unittest
from backend.config import load_config
from backend.storage import Store
from backend.service import Service,FleetError

class Rig(unittest.TestCase):
    def setUp(self):
        self.t=1800000000.0
        self.c=load_config()
        self.db=Store(":memory:",self.c)
        self.addCleanup(self.db.close)
        self.s=Service(self.db,self.c,lambda:self.t)
        self.n=self.s.sims["sim-01"]
    def step(self,count=1):
        for _ in range(count):
            self.t+=1
            self.s.tick(self.t)
    def test_quality_keeps_other_channels(self):
        raw=self.n.step(1,self.t)
        raw["sensors"]["temperature_c"]="disconnected"
        self.s.ingest(raw,self.t)
        f=self.s.detail("sim-01")["latest"]
        self.assertIsNone(f["values"]["temperature_c"])
        self.assertEqual(f["quality"]["temperature_c"],"INVALID")
        self.assertGreater(f["values"]["power_w"],0)
    def test_duplicate_source_and_order(self):
        m=self.n.step(1,self.t)
        self.s.ingest(m,self.t)
        self.assertEqual(self.s.ingest(m,self.t)["result"],"duplicate")
        bad=copy.deepcopy(m)
        bad["source"]="physical"
        with self.assertRaises(FleetError):
            self.s.ingest(bad,self.t)
        bad=m|{"sequence":12}
        with self.assertRaises(FleetError):
            self.s.ingest(bad,self.t)
        with self.assertRaises(FleetError):
            self.s.ingest(m,self.t+20)
    def test_offline_masks_readings_and_keeps_history(self):
        self.step(3)
        self.n.inject("network",1)
        self.step(8)
        self.assertEqual(self.s.detail("sim-01")["health"],"STALE")
        self.step(6)
        self.assertIsNone(self.s.detail("sim-01")["latest"])
        self.assertEqual(len(self.s.history("sim-01",0,1e12,100)),3)
