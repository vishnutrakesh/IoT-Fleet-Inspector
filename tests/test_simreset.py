import unittest
from fastapi.testclient import TestClient
from backend import simreset
from backend.api import create_app
from backend.operations import set_fleet
from backend.service import FleetError
from simulator.node import VirtualNode
from tests.harness import FleetCase


def trace(case,n):
    out=[]
    for _ in range(n):
        case.step(1)
        f=case.s.frames["sim-01"][-1]
        out.append((f["values"],f["actuator"]["fan_pwm_pct"],f["actuator"]["load_limit_pct"],f["control"]["state"],f["health"]))
    return out


class Reset(FleetCase):
    def stress(self):
        self.step(20)
        self.n.inject("failed_cooling",1)
        self.n.inject("humidity_high",1)
        self.step(40)
        self.s.set_mode("sim-01","MANUAL",True) if self.s.detail("sim-01")["freshness"]=="LIVE" else None

    def test_requires_confirmation(self):
        with self.assertRaises(FleetError):
            simreset.reset_simulation(self.s,False)

    def test_everything_simulated_is_cleared(self):
        self.stress()
        self.assertTrue(self.s.incidents(node="sim-01"))
        r=simreset.reset_simulation(self.s,True)
        self.assertTrue(r["ok"],[c for c in r["checks"] if not c["ok"]])
        for k in ("sim-01","sim-02","sim-03"):
            self.assertEqual(self.s.sims[k].faults,{})
            self.assertEqual(self.s.incidents(node=k),[])
            self.assertEqual(self.s.commands.list(k),[])
            self.assertEqual(self.s.supervisors[k].phase,"NOMINAL")
            self.assertEqual(self.s.supervisors[k].pid.integral,0.0)
            self.assertEqual(len(self.s.frames[k]),0)
        self.assertEqual(self.s.row("sim-01")["mode"],"AUTO")
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM telemetry WHERE node='sim-01'")["n"],0)
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM events WHERE type='SIMULATION_RESET'")["n"],1)

    def test_reset_run_equals_fresh_run(self):
        fresh=FleetCase("setUp"); fresh.setUp(); self.addCleanup(fresh.doCleanups)
        a=trace(fresh,45)
        self.stress()
        simreset.reset_simulation(self.s,True)
        self.t=fresh.t-45                      # same clock phase as the fresh run
        b=trace(self,45)
        self.assertEqual(a,b)

    def test_latched_safe_state_is_cleared_and_not_restored_after_restart(self):
        self.step(10)
        self.n.inject("failed_cooling",1)
        self.n.inject("heat",1)
        self.step(90)
        simreset.reset_simulation(self.s,True)
        self.assertFalse(self.s.supervisors["sim-01"].safety.latched)
        self.assertIsNone(self.db.one("SELECT 1 FROM meta WHERE key='safe:sim-01'"))
        self.assertIsNone(self.db.one("SELECT 1 FROM meta WHERE key='sim:sim-01'"))

    def test_hardware_mode_refuses_and_changes_nothing(self):
        self.step(10)
        set_fleet(self.s,self.s.fleet.model_copy(update={"operating_mode":"hardware"}),True)
        before=self.db.one("SELECT count(*) AS n FROM telemetry")["n"]
        self.assertFalse(simreset.available(self.s)[0])
        with self.assertRaises(FleetError) as e:
            simreset.reset_simulation(self.s,True)
        self.assertEqual(e.exception.status,409)
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM telemetry")["n"],before)
        self.assertTrue(self.s.sims["sim-01"].elapsed>0)

    def test_mixed_mode_resets_only_simulated_nodes_and_never_commands_hardware(self):
        set_fleet(self.s,self.s.fleet.model_copy(update={"operating_mode":"mixed"}),True)
        self.step(10)
        msg=self.n.step(1,self.t)|{"node_id":"esp-01","source":"physical","boot_id":"bench-1"}
        self.s.ingest(msg,self.t)
        hw_sup=self.s.supervisors["esp-01"]
        hw_sup.pid.integral=3.5                 # an operating hardware controller state that must survive
        hw_cmds=self.db.one("SELECT count(*) AS n FROM commands WHERE node='esp-01'")["n"]
        hw_frames=len(self.s.frames["esp-01"])
        class Spy:                              # a bridge that records any attempt to talk to a device
            sim_online=False; status="spy"; published_commands=0
            def __init__(s): s.sent=[]
            def publish_command(s,k,d): s.sent.append((k,d)); s.published_commands+=1
            def purge_sim(s,svc,k): return 0
        spy=self.s.bridge=Spy()
        r=simreset.reset_simulation(self.s,True)
        self.assertTrue(r["ok"] and r["hardware_isolated"])
        self.assertEqual(spy.sent,[])
        self.assertEqual(r["nodes"],["sim-01","sim-02","sim-03"])
        self.assertEqual(hw_sup.pid.integral,3.5)
        self.assertIs(self.s.supervisors["esp-01"],hw_sup)
        self.assertEqual(len(self.s.frames["esp-01"]),hw_frames)
        self.assertEqual(self.db.one("SELECT count(*) AS n FROM commands WHERE node='esp-01'")["n"],hw_cmds)
        self.assertEqual(self.s.detail("esp-01")["freshness"],"LIVE")
        self.s.bridge=None


class ResetApi(unittest.TestCase):
    def setUp(self):
        self.app=create_app(path=":memory:",token="demo",background=False)
        self.client=TestClient(self.app,headers={"Authorization":"Bearer demo"})
        self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.s=self.app.state.service
        self.t=self.s.clock()
        self.s.clock=lambda:self.t
        for _ in range(8):
            self.t+=1; self.s.tick(self.t)

    def test_endpoint_not_shadowed_and_reports_state(self):
        self.client.post("/api/simulation/sim-01",json={"op":"inject","kind":"heat","severity":1})
        self.assertEqual(self.client.post("/api/simulation/reset",json={}).status_code,422)
        r=self.client.post("/api/simulation/reset",json={"confirm":True})
        self.assertEqual(r.status_code,200,r.text)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(self.client.get("/api/simulation/sim-01").json()["faults"],{})
        st=self.client.get("/api/simulation-reset").json()
        self.assertTrue(st["available"])
        self.assertEqual(st["last"]["nodes"],["sim-01","sim-02","sim-03"])
        self.assertTrue(self.client.get("/api/health").json()["simulation_reset"]["available"])

    def test_disabled_in_hardware_mode(self):
        fleet=self.client.get("/api/fleet").json()
        self.client.post("/api/fleet",json={"values":fleet|{"operating_mode":"hardware"},"confirm":True})
        r=self.client.post("/api/simulation/reset",json={"confirm":True})
        self.assertEqual(r.status_code,409)
        self.assertFalse(self.client.get("/api/simulation-reset").json()["available"])

if __name__=="__main__":
    unittest.main()
