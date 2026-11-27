import csv
import io
import json
from .storage import utc

def row(values):
    buf=io.StringIO(newline="")
    safe=[("'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v) for v in values]
    csv.writer(buf).writerow(safe)
    return buf.getvalue()

def incident_csv(items):
    yield row(["incident_id","node","detected_utc","last_detected_utc","severity","kind","likely_cause",
               "confidence","status","outcome","requires_human","acknowledged_utc","closed_utc","closure_note","verification_reason"])
    for i in items:
        d=i["diagnosis"]
        yield row([i["id"],i["node"],utc(i["opened"]),utc(i["last_seen"]),i["severity"],i["kind"],d["suspected_cause"],
                   d["confidence"],i["status"],i["outcome"],d["requires_human"] or i["status"]=="ESCALATED",
                   utc(i["ack"]) if i["ack"] else "",utc(i["closed"]) if i["closed"] else "",i["note"],i["verification"].get("reason","")])

def telemetry_csv(db,k,start,end):
    from .models import Sensors
    fields=list(Sensors.model_fields)
    yield row(["node","source","timestamp_utc","boot_id","sequence","node_health","pwm_pct","mode"]+
              [f"{m}_{suffix}" for m in fields for suffix in ("raw","filtered","quality","state")])
    ceiling=db.one("SELECT MAX(id) AS m FROM telemetry")["m"] or 0
    last=0
    while True:
        batch=db.all("""SELECT id,frame FROM telemetry WHERE node=? AND id>? AND id<=? AND t BETWEEN ? AND ?
                        ORDER BY id LIMIT 500""",(k,last,ceiling,start,end))
        if not batch:
            break
        for r in batch:
            f=json.loads(r["frame"])
            vals=[k,f["source"],utc(f["t"]),f["boot_id"],f["sequence"],f["health"],f["actuator"]["fan_pwm_pct"],f["actuator"]["mode"]]
            for m in fields:
                vals.extend([f["raw_values"].get(m),f["filtered"].get(m),f["quality"].get(m),f["states"].get(m)])
            yield row(vals)
        last=batch[-1]["id"]
