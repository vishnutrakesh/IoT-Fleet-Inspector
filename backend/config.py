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

    @model_validator(mode="after")
    def ordered(self):
        relations = [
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
