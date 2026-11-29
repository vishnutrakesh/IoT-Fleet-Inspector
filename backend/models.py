from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt, StrictStr, model_validator
from .config import Strict

Sensor = Literal["temperature_c","humidity_rh_pct","airflow_m_s","voltage_v","current_a","power_w","fan_rpm"]
Source = Literal["simulated","physical"]
ControlMode = Literal["AUTO","MANUAL"]
# Preserve malformed scalar readings for audit while keeping healthy channels in the same message.
Scalar = StrictInt | float | StrictStr | StrictBool | None


class Sensors(Strict):
    temperature_c: Scalar = None
    humidity_rh_pct: Scalar = None
    airflow_m_s: Scalar = None
    voltage_v: Scalar = None
    current_a: Scalar = None
    power_w: Scalar = None
    fan_rpm: Scalar = None


class Actuator(Strict):
    fan_pwm_pct: StrictInt = Field(ge=0,le=100)
    mode: ControlMode
    local_override: str | None = Field(default=None,max_length=100)
    # Optional second actuator (load limit / load-shed output). Nodes without one omit both fields.
    load_limit_pct: StrictInt = Field(default=100,ge=0,le=100)
    load_supported: StrictBool = False


class Health(Strict):
    heartbeat: StrictBool
    sensor_faults: list[Sensor] = Field(default_factory=list,max_length=7)
    unsupported: list[Sensor] = Field(default_factory=list,max_length=7)

    @model_validator(mode="after")
    def required_sensors(self):
        if {"temperature_c","humidity_rh_pct"}.intersection(self.unsupported):
            raise ValueError("Temperature and humidity are required channels")
        return self


class Wire(Strict):
    schema_version: Literal["1.0"]
    node_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")


class Telemetry(Wire):
    source: Source
    timestamp: AwareDatetime
    boot_id: str = Field(min_length=1,max_length=64)
    sequence: StrictInt = Field(ge=0)
    sensors: Sensors
    actuator: Actuator
    health: Health


class FanCommand(Wire):
    command_id: UUID
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    action: Literal["SET_FAN_PWM"]
    target_pwm_pct: StrictInt = Field(ge=0,le=100)
    reason: str = Field(min_length=1,max_length=120)
    mode: ControlMode

    @model_validator(mode="after")
    def lifetime(self):
        span = (self.expires_at-self.issued_at).total_seconds()
        if not 0 < span <= 60:
            raise ValueError("Command lifetime must be in (0,60] seconds")
        return self


class LoadCommand(Wire):
    """Cap the controllable electrical load (workload throttle or load-shed output), in percent of full load."""
    command_id: UUID
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    action: Literal["SET_LOAD_LIMIT"]
    target_load_pct: StrictInt = Field(ge=0,le=100)
    reason: str = Field(min_length=1,max_length=120)
    mode: ControlMode

    @model_validator(mode="after")
    def lifetime(self):
        span = (self.expires_at-self.issued_at).total_seconds()
        if not 0 < span <= 60:
            raise ValueError("Command lifetime must be in (0,60] seconds")
        return self


class Ack(Wire):
    command_id: UUID
    timestamp: AwareDatetime
    accepted: StrictBool
    applied_pwm_pct: StrictInt = Field(ge=0,le=100)
    applied_load_pct: StrictInt | None = Field(default=None,ge=0,le=100)
    fan_rpm: float | None = Field(default=None,ge=0,le=40000)
    reason: str = Field(max_length=120)


class Status(Wire):
    online: StrictBool
    timestamp: AwareDatetime | None = None
