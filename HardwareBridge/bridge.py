"""Arduino Uno <-> Fleet Inspector HTTP bridge; no MQTT broker required.

Run in a SEPARATE folder from Fleet Inspector. The backend needs the tiny
POST /api/nodes/{id}/command_ack endpoint supplied in backend_patch/.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import time
from uuid import uuid4

import requests

UNSUPPORTED = ["airflow_m_s", "voltage_v", "current_a", "power_w", "fan_rpm"]


def valid_float(value: str) -> float | None:
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def parse_measurement(line: str) -> dict | None:
    """Read T,t1,h1,t2,h2,pwm,watchdog without guessing missing measurements."""
    fields = line.strip().split(",")
    if len(fields) != 7 or fields[0] != "T":
        return None
    try:
        pwm = int(fields[5])
        watchdog = int(fields[6])
    except ValueError:
        return None
    if not 0 <= pwm <= 100 or watchdog not in (0, 1):
        return None
    return {
        "temp1": valid_float(fields[1]),
        "rh1": valid_float(fields[2]),
        "temp2": valid_float(fields[3]),
        "rh2": valid_float(fields[4]),
        "pwm": pwm,
        "watchdog": bool(watchdog),
    }


def make_telemetry(m: dict, node: str, boot_id: str, seq: int, mode: str) -> dict:
    """One controllable physical node; two probes are fused into its channels.

    Use the hotter working probe as the temperature relevant for protection,
    and the average RH of working probes for environmental monitoring.
    Each DHT22 counts as usable only if BOTH temperature and RH are valid.
    If neither is usable, the backend receives None and flags sensor loss.
    """
    probes = [(m["temp1"], m["rh1"]), (m["temp2"], m["rh2"])]
    good = [(t, h) for t, h in probes if t is not None and h is not None]
    temp = max((t for t, _ in good), default=None)
    humidity = sum(h for _, h in good) / len(good) if good else None
    sensors = {
        "temperature_c": temp,
        "humidity_rh_pct": humidity,
        "airflow_m_s": None,
        "voltage_v": None,
        "current_a": None,
        "power_w": None,
        "fan_rpm": None,
    }
    missing = [] if good else ["temperature_c", "humidity_rh_pct"]
    return {
        "schema_version": "1.0",
        "node_id": node,
        "source": "physical",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "boot_id": boot_id,
        "sequence": seq,
        "sensors": sensors,
        "actuator": {
            "fan_pwm_pct": m["pwm"],
            "mode": mode,
            "local_override": "Serial/backend watchdog fallback" if m["watchdog"] else None,
            "load_limit_pct": 100,
            "load_supported": False,
        },
        "health": {
            "heartbeat": True,
            "sensor_faults": missing,
            "unsupported": UNSUPPORTED,
        },
    }


class FleetApi:
    def __init__(self, base: str, token: str, timeout: float = 1.5):
        self.base = base.rstrip("/")
        self.session = requests.Session()
        self.session.trust_env = False  # Use direct loopback connection, not HTTP_PROXY.
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        self.timeout = timeout
        self.last_ok = 0.0

    def call(self, method: str, path: str, *, json_data=None):
        response = self.session.request(method, self.base + "/api" + path,
                                        json=json_data, timeout=self.timeout)
        response.raise_for_status()
        self.last_ok = time.monotonic()
        return response.json()

    def get(self, path: str):
        return self.call("GET", path)

    def post(self, path: str, body: dict):
        return self.call("POST", path, json_data=body)


def load_token(args) -> str:
    if args.token:
        return args.token
    if os.environ.get("FLEET_API_TOKEN"):
        return os.environ["FLEET_API_TOKEN"]
    if args.token_file:
        return Path(args.token_file).read_text(encoding="utf-8").strip()
    raise SystemExit("Provide --token-file <Fleet Inspector>/data/api.token or FLEET_API_TOKEN")


def send_to_uno(port, line: str):
    port.write((line + "\n").encode("ascii"))
    port.flush()


def run(args) -> None:
    import serial  # pyserial; imported here so pure functions can be unit-tested independently.

    api = FleetApi(args.api, load_token(args))
    registered = {x["id"]: x for x in api.get("/registry")}
    if args.node not in registered:
        raise SystemExit(f"Node {args.node!r} is not registered; add a physical node in config/fleet.toml and restart the backend")
    if registered[args.node]["source"] != "physical":
        raise SystemExit("Selected node is not a physical node")
    if args.enable_mixed:
        fleet = api.get("/fleet")
        if fleet["operating_mode"] == "simulation":
            api.post("/fleet", {"values": fleet | {"operating_mode": "mixed"}, "confirm": True})
            print("Enabled mixed fleet mode (persisted in backend database).", flush=True)
    detail = api.get(f"/nodes/{args.node}")
    if not detail["enabled"]:
        raise SystemExit("Physical node is DISABLED. Set fleet operating_mode to 'mixed' or 'hardware' in Settings, or use --enable-mixed")

    boot_id = "uno-" + uuid4().hex[:20]
    seq = 0
    current_mode = detail["mode"]
    delivered: dict[str, float] = {}
    last_heartbeat = last_poll = last_health_check = 0.0
    backend_loop_healthy = False

    print(f"Serial {args.port} @ 115200 -> {args.api}, physical node {args.node}", flush=True)
    with serial.Serial(args.port, 115200, timeout=0.10, write_timeout=0.8) as port:
        # Opening the serial port resets most Arduino Uno boards.
        time.sleep(2.0)
        port.reset_input_buffer()
        while True:
            now = time.monotonic()
            # The heartbeat requires a running backend CONTROL LOOP, not just an open HTTP port.
            if now - last_health_check >= 1.5:
                last_health_check = now
                try:
                    health = api.get("/health")
                    tick = health.get("watchdog", {}).get("last_tick")
                    backend_loop_healthy = (
                        health.get("backend") == "online"
                        and isinstance(tick, (int, float))
                        and 0 <= time.time() - tick < 5.0
                    )
                except requests.RequestException:
                    backend_loop_healthy = False
            if now - last_heartbeat >= 1.0:
                if backend_loop_healthy and now - api.last_ok < 3.0:
                    send_to_uno(port, "H")
                last_heartbeat = now

            if now - last_poll >= 0.4:
                last_poll = now
                try:
                    commands = api.get(f"/nodes/{args.node}/commands?limit=15")
                    active = set()
                    for item in reversed(commands):
                        if item["status"] != "pending":
                            continue
                        p = item["payload"]
                        if p["action"] != "SET_FAN_PWM":
                            print("Unsupported LOAD command ignored: no load actuator", flush=True)
                            continue
                        cmd_id = str(p["command_id"])
                        active.add(cmd_id)
                        if now - delivered.get(cmd_id, -1e6) >= 1.2:
                            target = int(p["target_pwm_pct"])
                            send_to_uno(port, f"F,{cmd_id},{target}")
                            delivered[cmd_id] = now
                            current_mode = p["mode"]
                            print(f"BACKEND -> UNO | fan={target}% | command={cmd_id[:8]}", flush=True)
                    delivered = {k: t for k, t in delivered.items() if k in active}
                except requests.RequestException as exc:
                    print(f"Backend command poll unavailable: {exc}", flush=True)

            line = port.readline().decode("ascii", errors="replace").strip()
            if not line:
                continue
            if line == "B,READY":
                print("Arduino rebooted. Waiting for fresh readings.", flush=True)
                # Don't reuse command IDs across an MCU restart without sending again.
                delivered.clear()
                continue
            if line.startswith("A,"):
                pieces = line.split(",")
                if len(pieces) != 4:
                    print(f"Bad Arduino acknowledgement: {line}", flush=True)
                    continue
                _, command_id, applied_str, accepted_str = pieces
                try:
                    from uuid import UUID
                    UUID(command_id)
                    applied = int(applied_str)
                    accepted = accepted_str == "1"
                    if accepted_str not in ("0", "1") or not 0 <= applied <= 100:
                        raise ValueError("invalid acknowledgement")
                except ValueError:
                    print(f"Bad Arduino acknowledgement: {line}", flush=True)
                    continue
                ack = {
                    "schema_version": "1.0",
                    "node_id": args.node,
                    "command_id": command_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "accepted": accepted,
                    "applied_pwm_pct": applied,
                    "fan_rpm": None,  # No tachometer. Never invent measured fan RPM.
                    "reason": "Applied to PWM pin; no tachometer feedback" if accepted else "Arduino rejected command",
                }
                try:
                    outcome = api.post(f"/nodes/{args.node}/command_ack", ack)
                    print(f"UNO -> BACKEND | PWM={applied}% | {outcome['status']}", flush=True)
                except requests.RequestException as exc:
                    print(f"Unable to report Arduino ACK: {exc}", flush=True)
                continue
            m = parse_measurement(line)
            if m is None:
                print(f"Unexpected serial data: {line[:120]}", flush=True)
                continue
            seq += 1
            working = sum(1 for i in (1, 2) if m[f"temp{i}"] is not None and m[f"rh{i}"] is not None)
            print(f"DHT1 {m['temp1']} C / {m['rh1']} %RH | DHT2 {m['temp2']} C / {m['rh2']} %RH"
                  f" | valid={working}/2 | applied PWM={m['pwm']}%"
                  f"{' [LOCAL FALLBACK]' if m['watchdog'] else ''}", flush=True)
            try:
                # Get the backend's actual mode, so changing MANUAL/AUTO in the UI remains supported.
                detail = api.get(f"/nodes/{args.node}")
                current_mode = detail["mode"]
                payload = make_telemetry(m, args.node, boot_id, seq, current_mode)
                result = api.post(f"/nodes/{args.node}/telemetry", payload)
                print(f"Telemetry: {result['result']} (sequence {seq})", flush=True)
            except requests.RequestException as exc:
                print(f"Telemetry POST failed: {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, help="Uno serial port, e.g. COM4")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--node", default="esp-01", help="Existing registered physical node")
    parser.add_argument("--token-file", help="Path to the Fleet Inspector data/api.token file")
    parser.add_argument("--token", help="Alternatively pass a token directly (prefer --token-file)")
    parser.add_argument("--enable-mixed", action="store_true", help="Change simulation fleet mode to mixed via existing backend API")
    args = parser.parse_args()
    try:
        run(args)
    except KeyboardInterrupt:
        print("Bridge stopped. The Uno will switch to local fallback fan after its watchdog timeout.")


if __name__ == "__main__":
    main()
