import unittest
from backend.config import load_config
from backend.service import Service
from backend.storage import Store

class FleetCase(unittest.TestCase):
    def setUp(self):
        self.t=1800000000.0
        self.c=load_config()
        self.db=Store(":memory:",self.c)
        self.addCleanup(self.db.close)
        self.s=Service(self.db,self.c,lambda:self.t)
        self.n=self.s.sims["sim-01"]
    def step(self,n=1):
        for _ in range(n):
            self.t+=1
            self.s.tick(self.t)
    def find(self,kind):
        return next((i for i in self.s.incidents(node="sim-01") if i["kind"]==kind),None)
