"""Automation behaviour: per-parameter correction, no side-problems, no oscillation, recovery, safety independence."""
import tempfile
import unittest
from pathlib import Path

from backend.config import load_config
from backend.service import Service, FleetError
from backend.storage import Store
from controller.pid import PID
from controller.supervisor import Supervisor
from tests.harness import FleetCase
from tools.scenario_run import run


class Pid(unittest.TestCase):
    def test_conditional_integration_prevents_windup(self):
        pid = PID(12, .35, 10, 58)
        for _ in range(300):
            pid.update(10, 1)                         # long saturation against the actuator limit
        self.assertLessEqual(pid.integral, 58)
        out = [pid.update(-2, 1) for _ in range(40)]  # integrator must unwind promptly once the error reverses
        self.assertEqual(out[-1], 0)
        self.assertEqual(pid.integral, 0)

    def test_bumpless_track_and_reset(self):
        pid = PID(12, .35, 10, 58)
        pid.track(20, 0.5)
        self.assertAlmostEqual(pid.update(0.5, 1e-3), 20 + .35 * .5 * 1e-3, places=1)
        pid.reset()
        self.assertEqual((pid.integral, pid.d_filtered), (0, 0))

    def test_derivative_never_fights_a_falling_temperature(self):
        pid = PID(12, 0, 10, 58)
        self.assertEqual(pid.update(-0.5, 1, d_meas=-0.3), 0)


class Scenarios(unittest.TestCase):
    """Every fault the simulator can produce, injected for 90 s then removed, against the whole stack."""
    CASES = [("heat", 1), ("early_trend", 1), ("blockage", 1), ("fan_failure", 1), ("degradation", 1), ("power", 1),
             ("humidity_high", 1), ("humidity_low", 1), ("undervoltage", 1), ("ambient_rise", 1), ("failed_cooling", 1),
             ("sensor_disconnect", 1), ("sensor_invalid", 1), ("network", 1)]

    def test_every_fault_is_corrected_without_side_effects_and_fully_restored(self):
        for fault, sev in self.CASES:
            with self.subTest(fault=fault):
                r = run(fault, sev, 90, 260)
                a = r["after"]
                p = load_config().policy
                self.assertEqual(a["state"], "NOMINAL")
                self.assertEqual(a["health"], "NORMAL")
                self.assertEqual(a["pwm"], r["baseline_pwm"], "fan returns to its baseline")
                self.assertEqual(a["load"], 100, "load limit fully restored")
                self.assertIsNone(a["override"])
                self.assertEqual(r["open_incidents"], 0)
                # no correction may create a new problem
                self.assertLess(r["peaks"]["temp"], p.temp_shutdown_c)
                if fault != "power":                  # the power fault itself injects the over-draw; every other fault must not cause one
                    self.assertLess(r["peaks"]["power"], p.power_crit)
                self.assertGreater(r["peaks"]["v_min"], p.voltage_low_crit)
                self.assertLess(r["peaks"]["v_max"], p.voltage_high_crit)
                # stable control: a few reversals at most
                self.assertLessEqual(r["fan_reversals"], 4)
                self.assertTrue(all(k != "failed" for k in r["commands"]) or r["commands"].get("failed", 0) <= 3)

    def test_thermal_faults_stay_below_critical_unless_cooling_is_physically_insufficient(self):
        p = load_config().policy
        for fault in ("heat", "early_trend", "blockage", "fan_failure", "degradation"):
            with self.subTest(fault=fault):
                self.assertLess(run(fault, 1, 90, 5)["peaks"]["temp"], p.temp_crit + 1.0)

    def test_humidity_correction_does_not_overheat_or_overdraw(self):
        r = run("humidity_high", 1, 90, 200)
        p = load_config().policy
        self.assertLess(r["peaks"]["temp"], p.temp_warn)          # ventilation must not cause a thermal problem
        self.assertLess(r["peaks"]["power"], p.power_warn)        # nor an electrical one

    def test_overvoltage_latches_safe_state_and_needs_operator_clear(self):
        r = run("overvoltage", 1, 60, 120)
        self.assertEqual(r["after"]["state"], "SAFE_STATE")
        self.assertEqual((r["after"]["pwm"], r["after"]["load"]), (100, 0))


class Behaviour(FleetCase):
    def hot(self, *faults, steps=60):
        self.step(15)
        for f in faults:
            self.n.inject(f, 1)
        self.step(steps)
        return self.s.frames["sim-01"][-1]

    def test_dependency_thermal_outranks_ventilation(self):
        f = self.hot("heat", "humidity_high", steps=60)
        self.assertLess(f["values"]["temperature_c"], self.c.policy.temp_crit + 1.5)
        self.assertGreater(f["actuator"]["fan_pwm_pct"], self.c.policy.pwm_idle)

    def test_ineffective_ventilation_is_abandoned_and_retry_does_not_crash(self):
        # Regression: re-entering the humidity branch after an abandoned boost used to raise TypeError.
        self.step(10)
        real = self.n.step
        def source_the_fan_cannot_influence(dt, now, link=True):
            raw = real(dt, now, link)
            if raw:
                raw["sensors"]["humidity_rh_pct"] = 80.0
            return raw
        self.n.step = source_the_fan_cannot_influence
        self.step(460)
        kinds = [e["type"] for e in self.db.all("SELECT type FROM events WHERE node='sim-01'")]
        self.assertIn("CORRECTION_INEFFECTIVE", kinds)
        self.assertIsNone(self.s.last_error)

    def test_independent_safety_layer_overrides_a_misbehaving_controller(self):
        sup = self.s.supervisors["sim-01"]
        original = sup._fan
        def broken(*a, **k):                      # a controller bug that demands minimum cooling at any temperature
            t, reason, limit = original(*a, **k)
            return self.c.policy.pwm_min, "broken controller", limit
        sup._fan = broken
        f = self.hot("failed_cooling", steps=45)
        self.assertGreaterEqual(f["values"]["temperature_c"], self.c.policy.temp_crit)
        self.assertEqual(f["actuator"]["fan_pwm_pct"], self.c.policy.pwm_max)
        self.assertEqual(f["actuator"]["local_override"], "Emergency thermal protection")

    def test_stuck_load_actuator_is_detected_and_escalates_to_safe_state(self):
        self.step(15)
        self.n.inject("load_stuck", 1)
        self.n.inject("failed_cooling", 1)
        self.step(130)
        kinds = [e["type"] for e in self.db.all("SELECT type FROM events WHERE node='sim-01'")]
        self.assertIn("ACTUATOR_FAULT", kinds)
        self.assertIn("SAFE_STATE_ENTERED", kinds)
        self.assertTrue(self.s.supervisors["sim-01"].safety.latched)

    def test_stuck_fan_is_detected_and_load_shedding_compensates(self):
        f = self.hot("fan_stuck", "heat", steps=150)
        self.assertLess(f["values"]["temperature_c"], self.c.policy.temp_warn + 1)
        self.assertLess(f["actuator"]["load_limit_pct"], 100)
        self.assertTrue(any(i["kind"] == "fan" for i in self.s.incidents(node="sim-01")))

    def test_temperature_sensor_loss_goes_failsafe_then_recovers(self):
        self.step(15)
        self.n.inject("sensor_disconnect", 1, "temperature_c")
        self.step(self.c.policy.sensor_loss_s + 10)
        f = self.s.frames["sim-01"][-1]
        self.assertEqual(f["control"]["state"], "FAILSAFE")
        self.assertGreaterEqual(f["actuator"]["fan_pwm_pct"], self.c.policy.pwm_fallback)
        self.assertLessEqual(f["actuator"]["load_limit_pct"], self.c.policy.load_fallback_pct)
        self.n.faults.clear()
        self.step(400)                           # restoration is deliberately gradual
        self.assertEqual(self.s.frames["sim-01"][-1]["control"]["state"], "NOMINAL")

    def test_trend_prediction_flags_before_the_warning_limit(self):
        self.step(15)
        self.n.inject("early_trend", 1)
        flagged = None
        for i in range(60):
            self.step(1)
            snap = self.s.control("sim-01")
            if snap.get("diagnostics", {}).get("trends", {}).get("temperature_c", {}).get("flag"):
                flagged = self.s.frames["sim-01"][-1]["values"]["temperature_c"]
                break
        self.assertIsNotNone(flagged)
        self.assertLess(flagged, self.c.policy.temp_crit)

    def test_recovery_is_gradual_not_a_blind_restore(self):
        self.hot("heat", steps=30)
        self.n.faults.clear()
        loads, fans = [], []
        for _ in range(150):
            self.step(1)
            a = self.s.frames["sim-01"][-1]["actuator"]
            loads.append(a["load_limit_pct"]); fans.append(a["fan_pwm_pct"])
        steps = [b - a for a, b in zip(loads, loads[1:]) if b != a]
        self.assertTrue(all(0 < x <= self.c.policy.restore_step_pct for x in steps if x > 0))
        self.assertLessEqual(max(abs(b - a) for a, b in zip(fans, fans[1:])), self.c.policy.ramp_per_s * self.c.fleet.sample_seconds + 2)

    def test_manual_override_reverts_after_timeout_and_is_overridden_by_emergency(self):
        self.step(8)
        self.s.set_mode("sim-01", "MANUAL", True)
        self.s.manual_fan("sim-01", 50, True)
        self.step(self.c.policy.manual_timeout_s + 5)
        self.assertEqual(self.s.row("sim-01")["mode"], "AUTO")
        with self.assertRaises(FleetError):
            self.s.manual_load("sim-01", 5, True)       # below the safe minimum is refused
        self.s.set_mode("sim-01", "MANUAL", True)
        self.s.manual_load("sim-01", 70, True)
        self.step(10)
        self.assertEqual(self.n.load, 70)

    def test_control_diagnostics_expose_everything_the_ui_needs(self):
        self.hot("heat", steps=25)
        c = self.s.control("sim-01")
        for key in ("state", "parameters", "corrections", "recovery", "diagnostics", "maintenance", "performance", "delivery", "safety", "fan", "load"):
            self.assertIn(key, c)
        self.assertEqual({p["key"] for p in c["parameters"]},
                         {"temperature_c", "humidity_rh_pct", "airflow_m_s", "fan_rpm", "voltage_v", "current_a", "power_w", "fan_pwm_pct", "load_limit_pct"})
        self.assertTrue(any(p["adjusted"] for p in c["parameters"]))


class Persistence(unittest.TestCase):
    def test_latched_safe_state_survives_restart_and_requires_operator(self):
        with tempfile.TemporaryDirectory() as d:
            c = load_config()
            t = [1800000000.0]
            db = Store(Path(d) / "x.sqlite3", c)
            s = Service(db, c, lambda: t[0])
            s.sims["sim-01"].inject("overvoltage", 1)
            for _ in range(30):
                t[0] += 1; s.tick(t[0])
            self.assertTrue(s.supervisors["sim-01"].safety.latched)
            db.close()
            db = Store(Path(d) / "x.sqlite3", c)
            s2 = Service(db, c, lambda: t[0])
            self.addCleanup(db.close)
            self.assertTrue(s2.supervisors["sim-01"].safety.latched)
            s2.sims["sim-01"].faults.clear()
            for _ in range(40):
                t[0] += 1; s2.tick(t[0])
            self.assertTrue(s2.supervisors["sim-01"].safety.latched, "never auto-clears")
            self.assertTrue(s2.clear_safe_state("sim-01", True, "inspected")["cleared"])
            self.assertFalse(s2.supervisors["sim-01"].safety.latched)


if __name__ == "__main__":
    unittest.main()


class Docs(unittest.TestCase):
    def test_readme_parameter_tables_match_the_code(self):
        from tools import build_docs
        self.assertTrue(build_docs.main(check=True), "run: python -m tools.build_docs")
