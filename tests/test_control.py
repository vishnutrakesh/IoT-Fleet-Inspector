from uuid import uuid4
from backend.service import FleetError
from backend.models import FanCommand
from backend.storage import utc
from tests.harness import FleetCase

class Control(FleetCase):
    def test_automatic_response_and_manual_hold(self):
        self.step(10)
        self.n.inject("heat",1)
        self.step(7)
        cmds=self.s.commands.list("sim-01")
        self.assertTrue(any(c["status"]=="acknowledged" and c["payload"].get("target_pwm_pct",0)>42 for c in cmds))
        self.n.faults.clear()
        self.step(25)
        self.s.set_mode("sim-01","MANUAL",True)
        self.assertEqual(self.s.manual_fan("sim-01",55,True)["status"],"acknowledged")
        self.step(8)
        self.assertEqual(self.n.pwm,55)
        with self.assertRaises(FleetError):
            self.s.manual_fan("sim-01",10,True)
    def test_emergency_overrides_manual_and_restores_it(self):
        self.step(5)
        self.s.set_mode("sim-01","MANUAL",True)
        self.s.manual_fan("sim-01",40,True)
        self.n.inject("failed_cooling",1)
        self.step(35)
        self.assertEqual(self.n.pwm,self.c.policy.pwm_max)
        self.assertTrue(self.s.detail("sim-01")["override"])
        with self.assertRaises(FleetError):
            self.s.manual_fan("sim-01",40,True)
        self.n.faults.clear()
        self.step(65)
        self.assertEqual(self.n.pwm,40)
    def test_device_expiry_wrong_target_and_deduplication(self):
        kw=dict(schema_version="1.0",command_id=uuid4(),node_id="sim-01",issued_at=utc(self.t),expires_at=utc(self.t+5),
                action="SET_FAN_PWM",target_pwm_pct=65,reason="test",mode="AUTO")
        cmd=FanCommand(**kw)
        a=self.n.apply(cmd,self.t)
        self.assertEqual(a,self.n.apply(cmd,self.t+1))
        self.assertFalse(self.n.apply(cmd,self.t+6)["accepted"])
        self.assertFalse(self.n.apply(FanCommand(**(kw|{"node_id":"sim-02"})),self.t)["accepted"])
    def test_limited_retries_expire(self):
        self.step(3)
        self.n.inject("network",1)
        key=self.s.commands.issue("sim-01",58,"manual test","AUTO",self.t)
        self.step(13)
        row=self.db.one("SELECT status,attempts FROM commands WHERE id=?",(key,))
        self.assertEqual(row,{"status":"expired","attempts":1+self.c.policy.max_retries})
    def test_humidity_is_now_corrected_through_ventilation(self):
        # Intentionally replaces "humidity alone has no fan action": ventilation now dilutes humid air.
        self.step(10)
        self.n.inject("humidity_high",1)
        self.step(30)
        cmds=self.s.commands.list("sim-01")
        self.assertTrue(cmds)
        self.assertTrue(all(c["payload"]["action"]=="SET_FAN_PWM" for c in cmds))
        self.assertTrue(any("Ventilation" in c["payload"]["reason"] for c in cmds))
        self.assertLess(self.s.frames["sim-01"][-1]["values"]["humidity_rh_pct"],self.c.policy.humidity_high_crit)
