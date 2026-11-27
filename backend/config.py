from __future__ import annotations

import os
import secrets
import tomllib
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[1]
Mode = Literal["simulation", "hardware", "mixed"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Policy(Strict):
    setpoint_c: float = Field(gt=-20, lt=75)
    temp_warn: float = Field(gt=-20, lt=80)
    temp_crit: float = Field(gt=-20, le=85)
    temp_hyst: float = Field(gt=0, le=15)
    humidity_low_crit: float = Field(ge=0, le=100)
    humidity_low: float = Field(ge=0, le=100)
    humidity_high: float = Field(ge=0, le=100)
    humidity_high_crit: float = Field(ge=0, le=100)
    humidity_hyst: float = Field(gt=0, le=20)
    power_warn: float = Field(gt=0)
    power_crit: float = Field(gt=0)
    power_hyst: float = Field(gt=0)
    air_warn: float = Field(gt=0)
    air_crit: float = Field(ge=0)
    air_hyst: float = Field(gt=0)
    rpm_ratio_warn: float = Field(gt=0, lt=1)
    rpm_ratio_crit: float = Field(gt=0, lt=1)
    rpm_hyst: float = Field(gt=0, lt=1)
    rated_rpm: int = Field(ge=100, le=40000)
    pwm_min: int = Field(ge=1, le=100)
    pwm_idle: int = Field(ge=1, le=100)
    pwm_fallback: int = Field(ge=1, le=100)
    pwm_max: int = Field(ge=1, le=100)
    gain: float = Field(gt=0, le=100)
    ramp_per_s: float = Field(gt=0, le=100)
    persistence: int = Field(ge=1, le=60)
    trend_window_s: int = Field(ge=3, le=120)
    trend_c_per_s: float = Field(gt=0, le=5)
    stale_s: int = Field(ge=2, le=300)
    offline_s: int = Field(ge=3, le=1800)
    verify_s: int = Field(ge=2, le=3600)
    deadline_s: int = Field(ge=3, le=86400)
    cmd_ttl_s: int = Field(ge=2, le=60)
    retry_s: int = Field(ge=1, le=30)
    max_retries: int = Field(ge=0, le=5)
    fan_settle_s: int = Field(ge=1, le=30)
    max_jump_c_per_s: float = Field(gt=0, le=50)
    frozen_s: int = Field(ge=10, le=1800)
    alert_minimum: Literal["WARNING", "CRITICAL"]

    # ---- Automation layer. Every field has a default so policies stored by earlier versions still load. ----
    temp_deadband_c: float = Field(default=0.3, ge=0, le=3)          # no thermal correction inside +/- this band of the setpoint
    temp_shutdown_c: float = Field(default=45.0, gt=0, le=100)       # independent hard trip (safe state)
    shutdown_hold_s: int = Field(default=6, ge=1, le=120)            # time above temp_shutdown_c before the trip
    crit_hold_s: int = Field(default=90, ge=10, le=3600)             # critical temperature with max cooling AND min load before safe state
    sensor_loss_s: int = Field(default=45, ge=5, le=3600)            # continuous loss of the temperature sensor before fail-safe
    voltage_nominal: float = Field(default=12.0, gt=0, le=60)
    voltage_low_crit: float = Field(default=10.2, ge=0, le=60)
    voltage_low: float = Field(default=11.0, ge=0, le=60)
    voltage_high: float = Field(default=13.0, ge=0, le=80)
    voltage_high_crit: float = Field(default=13.8, ge=0, le=80)
    voltage_hyst: float = Field(default=0.15, gt=0, le=5)
    current_warn: float = Field(default=7.5, gt=0)
    current_crit: float = Field(default=10.0, gt=0)
    current_hyst: float = Field(default=0.4, gt=0)
    ki: float = Field(default=0.35, ge=0, le=50)                     # integral gain, %/(degC*s). Kp is `gain`.
    kd: float = Field(default=10.0, ge=0, le=500)                    # derivative gain on measurement, %*s/degC
    load_min_pct: int = Field(default=20, ge=0, le=100)              # lowest load limit the optimiser may request
    load_fallback_pct: int = Field(default=60, ge=0, le=100)         # load limit while temperature is not measurable
    restore_hold_s: int = Field(default=10, ge=1, le=600)            # condition must stay clear this long before restoration starts
    restore_interval_s: int = Field(default=4, ge=1, le=120)         # time between restoration steps (also the probe window)
    restore_step_pct: int = Field(default=10, ge=1, le=50)           # load-limit increase per restoration step
    stable_window_s: int = Field(default=15, ge=1, le=900)           # everything in range this long before recovery is complete
    vent_gain: float = Field(default=6.0, ge=0, le=50)               # extra PWM % per %RH above the humidity recovery limit
    vent_cap_pct: int = Field(default=85, ge=1, le=100)              # ventilation boost never exceeds this
    vent_verify_s: int = Field(default=60, ge=5, le=1800)            # ventilation boost is abandoned if it does not help within this time
    blocked_cap_pct: int = Field(default=75, ge=1, le=100)           # fan cap when the intake is restricted but the rotor turns
    fan_w_per_pct: float = Field(default=0.1, ge=0, le=10)           # estimated electrical power per % PWM (dependency guard)
    min_dwell_s: int = Field(default=4, ge=0, le=60)                 # minimum time between opposite-direction fan changes
    osc_window_s: int = Field(default=30, ge=5, le=600)
    osc_reversals: int = Field(default=4, ge=2, le=20)
    cmd_deadband_pct: int = Field(default=2, ge=1, le=20)            # smaller fan changes are not sent
    manual_timeout_s: int = Field(default=900, ge=0, le=86400)       # manual override reverts to AUTO after this (0 = never)
    predict_window_s: int = Field(default=20, ge=5, le=300)
    predict_horizon_s: int = Field(default=120, ge=10, le=3600)

    @model_validator(mode="after")
    def ordered(self):
        relations = [
            (self.temp_crit < self.temp_shutdown_c, "shutdown temperature"),
            (self.voltage_low_crit < self.voltage_low < self.voltage_nominal < self.voltage_high < self.voltage_high_crit
             and 2*self.voltage_hyst < self.voltage_nominal-self.voltage_low and 2*self.voltage_hyst < self.voltage_high-self.voltage_nominal, "voltage bands"),
            (self.current_hyst < self.current_warn < self.current_crit, "current limits"),
            (self.pwm_min <= self.vent_cap_pct and self.pwm_min <= self.blocked_cap_pct, "ventilation caps"),
            (self.load_min_pct <= self.load_fallback_pct, "load bounds"),
            (self.setpoint_c < self.temp_warn < self.temp_crit and self.temp_hyst < self.temp_crit-self.setpoint_c, "temperature bands"),
            (self.humidity_low_crit < self.humidity_low < self.humidity_high < self.humidity_high_crit and 2*self.humidity_hyst < self.humidity_high-self.humidity_low, "humidity bands"),
            (self.air_crit < self.air_warn and self.power_hyst < self.power_warn < self.power_crit, "airflow/power limits"),
            (self.rpm_ratio_crit < self.rpm_ratio_warn < 1-self.rpm_hyst, "RPM tolerance"),
            (self.pwm_min <= self.pwm_idle <= self.pwm_fallback <= self.pwm_max, "PWM bounds"),
            (self.stale_s < self.offline_s and self.verify_s < self.deadline_s and self.retry_s < self.cmd_ttl_s, "time windows"),
        ]
        for valid, field in relations:
            if not valid:
                raise ValueError(f"Invalid ordering for {field}")
        return self


class Node(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    name: str = Field(min_length=1, max_length=80)
    location: str = Field(max_length=100)
    source: Literal["simulated", "physical"]
    base_w: float = Field(default=54, gt=0, le=500)


class Fleet(Strict):
    operating_mode: Mode
    sample_seconds: float = Field(ge=0.5, le=2)
    ambient_c: float = Field(ge=5, le=35)


class Config(Strict):
    fleet: Fleet
    nodes: list[Node] = Field(min_length=1)
    policy: Policy

    @model_validator(mode="after")
    def unique_nodes(self):
        if len({n.id for n in self.nodes}) != len(self.nodes):
            raise ValueError("Duplicate node identity")
        return self


def load_config(path=None):
    with Path(path or os.getenv("FLEET_CONFIG", ROOT / "config/fleet.toml")).open("rb") as f:
        return Config.model_validate(tomllib.load(f))


def local_token():
    if token := os.getenv("FLEET_API_TOKEN"):
        return token
    path = Path(os.getenv("FLEET_TOKEN_FILE", ROOT / "data/api.token"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(secrets.token_urlsafe(36))
        except FileExistsError:
            pass
    token = path.read_text().strip()
    if not token:
        raise RuntimeError("Local API token file is empty")
    return token
