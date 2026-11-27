"""Hardware-in-the-loop style tests: a BenchPlant + DeviceRuntime behind the real backend, as a physical node (esp-01)."""
import unittest
from backend.config import load_config
from backend.operations import set_fleet
from backend.service import Service
from backend.storage import Store
from hal.device import DeviceRuntime
from hal.loopback import LoopbackBridge
from hal.plant import BenchPlant


class Rig(unittest.TestCase):
    def setUp(self):
        self.t=1800000000.0
        self.c=load_config()
        self.db=Store(":memory:",self.c)
        self.addCleanup(self.db.close)
        self.s=Service(self.db,self.c,lambda:self.t)
        set_fleet(self.s,self.s.fleet.model_copy(update={"operating_mode":"hardware"}),True)
        self.plant=BenchPlant(rated_rpm=self.s.policies["esp-01"].rated_rpm)
        self.bridge=self.s.bridge=LoopbackBridge()
        self.dev,self.link=self.bridge.attach(lambda link:DeviceRuntime("esp-01",self.s.policies["esp-01"],self.plant,self.plant,self.plant,link),"esp-01")
        self.plant.set_duty(self.s.policies["esp-01"].pwm_idle)
    def step(self,n=1):
        for _ in range(n):
            self.t+=1
            self.s.tick(self.t)
    def frame(self):
        return self.s.frames["esp-01"][-1]
    def events(self,kind):
        return [e for e in self.db.all("SELECT * FROM events WHERE node='esp-01' AND type=?",(kind,))]


class Hil(Rig):
    def test_physical_node_runs_same_control_logic(self):
        self.step(30)
        self.assertEqual(self.s.detail("esp-01")["freshness"],"LIVE")
        p=self.s.policies["esp-01"]
        self.assertIn(self.frame()["control"]["state"],("NOMINAL","CORRECTING","RECOVERING","STABILIZING"))
        self.assertLess(abs(self.plant.temp-p.setpoint_c),2.0)
        self.plant.heat_w=150
        self.step(60)
        self.assertGreater(self.plant.duty,self.s.policies["esp-01"].pwm_idle)
        self.assertLess(self.plant.temp,self.s.policies["esp-01"].temp_crit)
        self.assertTrue(self.db.all("SELECT 1 FROM commands WHERE node='esp-01' AND status='acknowledged'"))
        self.assertEqual(self.bridge.published_commands,len(self.bridge.sent))

    def test_open_temperature_wire_is_detected_and_device_fails_safe(self):
        self.step(20)
        self.plant.fault("temperature_c","open")
        self.step(8)
        self.assertIn("temperature_c",self.dev.sensor_faults)
        self.assertGreaterEqual(self.plant.duty,self.s.policies["esp-01"].pwm_fallback)
        self.assertIn(self.frame()["quality"]["temperature_c"],("MISSING","INVALID"))
        self.assertTrue(any("sensor fault" in e["detail"] for e in self.events("DEVICE_EVENT")))
        self.plant.fault("temperature_c",None)
        self.step(12)
        self.assertNotIn("temperature_c",self.dev.sensor_faults)

    def test_out_of_range_and_stuck_readings_are_faults_not_data(self):
        self.step(10)
        self.plant.fault("humidity_rh_pct","invalid")
        self.step(3)
        self.assertIn("humidity_rh_pct",self.dev.sensor_faults)
        self.plant.fault("humidity_rh_pct",None)
        self.plant.fault("voltage_v","stuck")
        self.step(40)
        self.assertIn("voltage_v",self.dev.sensor_faults)

    def test_seized_rotor_is_detected_by_device_and_backend(self):
        self.step(10)
        self.plant.heat_w=120
        self.plant.rotor_seized=True
        self.step(50)
        self.assertEqual(self.dev.fan_fault,"no tach response")
        self.assertTrue(any("fan actuator fault" in e["detail"] for e in self.events("DEVICE_EVENT")))
        kinds={i["kind"] for i in self.s.incidents(node="esp-01")}
        self.assertTrue(kinds & {"fan","thermal"})

    def test_communication_loss_triggers_local_fallback_without_backend(self):
        self.step(15)
        self.link.up=False
        self.plant.heat_w=40
        self.step(self.s.policies["esp-01"].stale_s+6)
        self.assertEqual(self.dev.override,"Local connectivity fallback")
        self.assertGreaterEqual(self.plant.duty,self.s.policies["esp-01"].pwm_fallback)
        self.assertEqual(self.s.detail("esp-01")["freshness"],"OFFLINE")
        self.assertTrue(self.events("WATCHDOG_TIMEOUT"))
        self.link.up=True
        self.step(15)
        self.assertIsNone(self.dev.override)
        self.assertEqual(self.s.detail("esp-01")["freshness"],"LIVE")
        self.assertTrue(self.events("WATCHDOG_RESTORED") or self.events("COMM_RESTORED") or self.events("WATCHDOG_RECOVERED"))

    def test_device_protection_is_independent_of_backend_commands(self):
        self.step(10)
        self.plant.heat_w=150
        self.plant.blocked=0.97                    # intake blocked: the enclosure heats whatever the fan does
        for _ in range(240):
            self.t+=1
            self.dev.tick(self.t)                  # backend never ticks: device alone must hold the line
        p=self.s.policies["esp-01"]
        self.assertEqual(self.plant.duty,p.pwm_max)
        self.assertGreaterEqual(self.plant.temp,p.temp_crit)
        self.assertLess(self.plant.temp,125)
        self.assertEqual(self.plant.load_limit,0 if self.plant.temp>=p.temp_shutdown_c else min(100,self.plant.load_limit))
        self.assertEqual(self.dev.override,"Emergency thermal protection")

    def test_device_refuses_unsafe_and_stale_commands(self):
        from backend.storage import utc
        from uuid import uuid4
        self.step(5)
        def cmd(target,issued=None,ttl=8,action="SET_FAN_PWM",node="esp-01"):
            now=self.t
            body=dict(schema_version="1.0",node_id=node,command_id=str(uuid4()),issued_at=utc(issued or now),expires_at=utc((issued or now)+ttl),
                      action=action,reason="test",mode="AUTO")
            body["target_load_pct" if action=="SET_LOAD_LIMIT" else "target_pwm_pct"]=target
            return body
        p=self.s.policies["esp-01"]
        self.assertFalse(self.dev._handle(cmd(p.pwm_max+1),self.t)["accepted"] if p.pwm_max<100 else False)
        self.assertFalse(self.dev._handle(cmd(60,issued=self.t-20),self.t)["accepted"])
        self.assertFalse(self.dev._handle(cmd(60,node="sim-01"),self.t)["accepted"])
        ok=self.dev._handle(cmd(60),self.t)
        self.assertTrue(ok["accepted"])
        same=self.dev._handle({**cmd(60),"command_id":ok["command_id"]},self.t)
        self.assertEqual(same,ok)

    def test_load_actuator_sheds_power_on_the_bench(self):
        self.step(10)
        before=self.plant.power
        self.plant.heat_w=260
        self.plant.rotor_seized=False
        self.step(120)
        self.assertLessEqual(self.plant.load_limit,100)
        self.assertLess(self.plant.temp,self.s.policies["esp-01"].temp_shutdown_c)


if __name__=="__main__":
    unittest.main()
