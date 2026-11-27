"""Replay all ten scenarios through the production ingestion, control and verification code."""
import argparse
import json
from pathlib import Path
import time
import tomllib
from backend.config import ROOT,load_config
from backend.operations import simulate
from backend.reports import incident_csv,telemetry_csv
from backend.service import Service
from backend.storage import Store

def replay(out):
    out.mkdir(parents=True,exist_ok=True)
    with (ROOT/"config/scenarios.toml").open("rb") as f:
        scenarios=tomllib.load(f)["scenario"]
    rows=[]
    base=int(time.time())-200
    for sc in scenarios:
        cfg=load_config()
        db=Store(":memory:",cfg)
        now=base
        svc=Service(db,cfg,lambda:now)
        try:
            for _ in range(12):
                now+=1
                svc.tick(now)
            for f in sc["faults"]:
                simulate(svc,f["node"],"inject",f["kind"],f["severity"],f.get("sensor","temperature_c"),True)
            for _ in range(sc["duration"]):
                now+=1
                svc.tick(now)
            incidents=svc.incidents(limit=-1)
            summary=[dict(node=i["node"],kind=i["kind"],outcome=i["outcome"],status=i["status"]) for i in incidents]
            rows.append(dict(scenario=sc["id"],title=sc["title"],source="simulated",duration_s=sc["duration"],incidents=summary))
            print(f"{sc['id']:>3}  {sc['title']:<38} "+" | ".join(f"{i['node']} {i['kind']} {i['outcome']}" for i in summary))
            if sc["id"] in ("S1","S8"):
                candidates=[i for i in incidents if i["kind"]=="thermal"]
                chosen=min(candidates,key=lambda i:i["opened"])
                detail=svc.logbook.item(chosen["id"])
                (out/f"{sc['id']}-incident.json").write_text(json.dumps(detail,indent=2),encoding="utf-8")
                (out/f"{sc['id']}-incidents.csv").write_text("".join(incident_csv(incidents)),encoding="utf-8")
            if sc["id"]=="S1":
                (out/"S1-telemetry.csv").write_text("".join(telemetry_csv(db,"sim-01",base,now)),encoding="utf-8")
        finally:
            db.close()
    (out/"scenario-results.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
    return rows

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=ROOT/"data/demo-reports")
    replay(p.parse_args().out)
