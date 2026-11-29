"""Before/after validation: runs identical fault scenarios against the original code base and this one.

    python -m tools.validate --baseline /path/to/original --out docs/validation.md

Each scenario: 20 s healthy, fault for 90 s, fault removed, 260 s recovery. Outputs a Markdown report.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = [("heat", 1, "temperature_c"), ("early_trend", 1, "temperature_c"), ("blockage", 1, "temperature_c"), ("fan_failure", 1, "temperature_c"),
         ("degradation", 1, "temperature_c"), ("power", 1, "temperature_c"), ("humidity_high", 1, "temperature_c"),
         ("humidity_low", 1, "temperature_c"), ("undervoltage", 1, "temperature_c"), ("overvoltage", 1, "temperature_c"),
         ("ambient_rise", 1, "temperature_c"), ("failed_cooling", 1, "temperature_c"), ("sensor_disconnect", 1, "temperature_c"),
         ("network", 1, "temperature_c")]


def one(root, fault, sev, sensor, hold=90, recover=260):
    env = dict(os.environ, PYTHONPATH=str(root))
    p = subprocess.run([sys.executable, str(ROOT / "tools/scenario_run.py"), fault, str(sev), str(hold), str(recover), sensor],
                       cwd=root, env=env, capture_output=True, text=True, timeout=300)
    if p.returncode:
        err = p.stderr.strip().splitlines()[-1] if p.stderr.strip() else "failed"
        return dict(error="fault not supported" if "Unknown fault" in err else err[:80])
    return json.loads(p.stdout.strip().splitlines()[-1])


def cell(r):
    if "error" in r:
        return "n/a · " + r["error"]
    a = r["after"]
    unresolved = sum(1 for k, o, s in r["incidents"] if o in ("UNRESOLVED", "INCONCLUSIVE", "PARTIALLY_RECOVERED"))
    return (f"T≤{r['peaks']['temp']} °C ({r['seconds_above_temp_warn']} s > warn) · RH {r['peaks']['rh_min']}–{r['peaks']['rh_max']} ({r['seconds_rh_out_of_band']} s out of band) · P≤{r['peaks']['power']} W · "
            f"end fan {a['pwm']}% load {a['load']}% · {a.get('state') or a['health']} · reversals {r['fan_reversals']} · unresolved {unresolved}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs/validation_scenarios.md"))
    args = ap.parse_args()
    rows = []
    t0 = time.time()
    for fault, sev, sensor in CASES:
        old, new = one(Path(args.baseline), fault, sev, sensor), one(ROOT, fault, sev, sensor)
        rows.append((fault, old, new))
        print(fault, "done", flush=True)
    lines = ["# Before / after scenario comparison", "",
             "Identical scenarios (20 s healthy · fault for 90 s · fault removed · 260 s recovery) run against the original code base and this one.",
             "Peaks are over the whole run. `reversals` counts fan direction changes (a stability measure).", "",
             "| Fault | Original | Now |", "| --- | --- | --- |"]
    for fault, old, new in rows:
        lines.append(f"| {fault} | {cell(old)} | {cell(new)} |")
    lines += ["", f"Generated in {time.time()-t0:.0f} s by `python -m tools.validate`."]
    Path(args.out).write_text("\n".join(lines) + "\n")
    print("wrote", args.out)
    # machine-readable copy for the test-suite summary
    Path(args.out).with_suffix(".json").write_text(json.dumps([dict(fault=f, original=o, now=n) for f, o, n in rows], default=list, indent=1))


if __name__ == "__main__":
    main()
