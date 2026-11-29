"""PID regulator with anti-windup, filtered derivative-on-measurement and bumpless transfer.

The regulator produces a *correction above a baseline* (percentage points). The caller adds the baseline and
applies slew limits, so the integrator can never wind up against an actuator limit that the caller enforces.
"""
from __future__ import annotations


class PID:
    def __init__(self, kp: float, ki: float, kd: float, out_max: float, i_max: float | None = None, d_alpha: float = 0.5):
        self.kp, self.ki, self.kd = kp, ki, kd
        self.out_max = out_max
        self.i_max = out_max if i_max is None else i_max
        self.d_alpha = d_alpha
        self.reset()

    def reset(self):
        """Clear every internal state variable (integrator, derivative filter, last terms)."""
        self.integral = 0.0
        self.d_filtered = 0.0
        self.terms = dict(p=0.0, i=0.0, d=0.0, out=0.0, saturated=False)

    def configure(self, kp=None, ki=None, kd=None, out_max=None):
        if kp is not None:
            self.kp = kp
        if ki is not None:
            self.ki = ki
        if kd is not None:
            self.kd = kd
        if out_max is not None:
            self.out_max = self.i_max = out_max

    def update(self, error: float, dt: float, d_meas: float | None = None) -> float:
        """error = measurement - setpoint (positive means too hot). Returns a correction in [0, out_max]."""
        dt = max(1e-3, dt)
        p = self.kp*error
        d_raw = self.kd*(d_meas or 0.0)
        self.d_filtered += self.d_alpha*(d_raw-self.d_filtered)
        d = max(0.0, self.d_filtered) if error > -1.0 else 0.0     # only anticipate rises; never fight a falling temperature
        unsat = p+self.integral+d
        saturated_high = unsat >= self.out_max and error > 0
        if not saturated_high:                          # conditional integration: no windup against the upper limit
            self.integral += self.ki*error*dt           # (a negative error is allowed through so the integrator unwinds)
        self.integral = min(self.i_max, max(0.0, self.integral))
        out = min(self.out_max, max(0.0, p+self.integral+d))
        self.terms = dict(p=p, i=self.integral, d=d, out=out, saturated=saturated_high or out >= self.out_max)
        return out

    def track(self, correction: float, error: float = 0.0):
        """Bumpless transfer: make the next output equal ``correction`` (used while the loop is not in command)."""
        self.integral = min(self.i_max, max(0.0, correction-self.kp*error))
        self.d_filtered = 0.0
        self.terms = dict(p=self.kp*error, i=self.integral, d=0.0, out=correction, saturated=False)
