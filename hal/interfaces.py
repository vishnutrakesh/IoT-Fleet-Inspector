"""Driver interfaces. Implement these for real hardware (ADC/I2C/tach counter/LEDC PWM/MQTT); the device loop is unchanged."""
from typing import Protocol


class SensorBus(Protocol):
    def read(self, now: float) -> dict:
        """Raw channel readings keyed by wire name (temperature_c, humidity_rh_pct, airflow_m_s, voltage_v,
        current_a, power_w, fan_rpm). A channel that cannot be read returns None (disconnected) - never a made-up value."""


class FanDriver(Protocol):
    duty: int                         # last duty written (0-100 %)
    def set_duty(self, pct: int) -> None: ...
    def tach_rpm(self, now: float) -> float: ...


class LoadDriver(Protocol):
    supported: bool
    limit: int                        # applied load limit (0-100 %)
    def set_limit(self, pct: int) -> None: ...


class Link(Protocol):
    def poll_command(self) -> dict | None: ...
    def send_ack(self, ack: dict) -> None: ...
    def send_telemetry(self, msg: dict) -> bool: ...
    def connected(self) -> bool: ...
    last_rx: float | None            # time of the last message received from the backend (beacon or command)
