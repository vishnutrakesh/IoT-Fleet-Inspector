import hmac
import os
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from typing import Literal
from .models import Sensor
from .config import Fleet
from . import operations,reports
from .config import ROOT, load_config, local_token
from .service import FleetError, Service
from .models import Telemetry,ControlMode
from .config import Strict
from pydantic import Field,StrictInt
from .transport import configured

class ModeChange(Strict):
    mode: ControlMode
    confirm: bool

class SimChange(Strict):
    op: Literal["inject","remove","start","stop","reset"]
    kind: str|None = None
    severity: float = Field(default=1,gt=0,le=1)
    sensor: Sensor = "temperature_c"
    confirm: bool = False

class PolicyChange(Strict):
    values: dict
    confirm: bool

class FleetChange(Strict):
    values: Fleet
    confirm: bool

class Operator(Strict):
    note: str = Field(default='',max_length=1000)
    confirm: bool = False

class FanChange(Strict):
    pwm: StrictInt = Field(ge=0,le=100)
    confirm: bool
from .storage import Store


def create_app(config=None,path=None,token=None,background=True):
    config=config or load_config()
    secret=token or local_token()
    @asynccontextmanager
    async def lifespan(app):
        db=Store(path or os.getenv("FLEET_DB",ROOT/"data/fleet.sqlite3"),config)
        app.state.service=Service(db,config)
        if background:
            app.state.service.bridge=configured()
            app.state.service.start()
        try:
            yield
        finally:
            app.state.service.shutdown()
            db.close()
    app=FastAPI(title="Fleet Inspector",version="1.0",lifespan=lifespan)
    def service():
        return app.state.service
    def auth(authorization:str=Header(default="")):
        if not hmac.compare_digest(authorization.encode(),f"Bearer {secret}".encode()):
            raise HTTPException(401,"Valid operator token required")
    router=APIRouter(prefix="/api",dependencies=[Depends(auth)])
    @app.exception_handler(FleetError)
    async def problem(request, exc):
        parts=request.url.path.strip("/").split("/")
        if request.method=="POST":
            k=parts[2] if len(parts)>2 and parts[2] in service().defs else None
            service().db.event(service().clock(),"OPERATION_REJECTED",{"path":request.url.path,"reason":str(exc)},k)
        return JSONResponse({"detail":str(exc)},status_code=exc.status)
    @app.get("/api/health")
    def health():
        s=service()
        return {"backend":"degraded" if s.last_error else "online","database":"online" if s.db.one("SELECT 1") else "unavailable",
                "mqtt":s.bridge.status if s.bridge else "not configured","simulation_transport":"mqtt" if s.bridge and s.bridge.sim_online else "local",
                "operating_mode":s.fleet.operating_mode}
    @router.get("/registry")
    def registry():
        return [dict(id=n.id,name=n.name,source=n.source) for n in service().defs.values()]
    @router.get("/nodes")
    def nodes():
        s=service()
        return [s.detail(k) for k in s.defs if s.enabled(k)]
    @router.get("/nodes/{k}")
    def node(k:str):
        return service().detail(k)
    @router.get("/nodes/{k}/telemetry")
    def history(k:str,start:float=0,end:float=1e12,limit:int=Query(300,ge=1,le=5000)):
        if start>end:
            raise HTTPException(422,"Start must be before end")
        return service().history(k,start,end,limit)
    @router.post("/nodes/{k}/telemetry")
    def ingest(k:str,body:Telemetry):
        return service().ingest(body.model_dump(),topic_node=k)
    @router.post("/nodes/{k}/mode")
    def set_mode(k:str,body:ModeChange):
        return service().set_mode(k,body.mode,body.confirm)
    @router.post("/nodes/{k}/fan")
    def fan(k:str,body:FanChange):
        return service().manual_fan(k,body.pwm,body.confirm)
    @router.get("/nodes/{k}/commands")
    def commands(k:str,limit:int=Query(50,ge=1,le=500)):
        service().row(k)
        return service().commands.list(k,limit)
    @router.get("/events")
    def events(node:str|None=None,limit:int=Query(60,ge=1,le=500)):
        import json
        rows=service().db.all("SELECT * FROM events WHERE (? IS NULL OR node=?) ORDER BY id DESC LIMIT ?",(node,node,limit))
        return [r|{"detail":json.loads(r["detail"])} for r in rows]
    @router.get("/incidents")
    def incidents(node:str|None=None,severity:str|None=None,outcome:str|None=None,
                  status:str|None=None,start:float=0,end:float=1e12,limit:int=Query(300,ge=1,le=5000)):
        return service().incidents(node,severity,outcome,status,start,end,limit)
    @router.get("/incidents/{item_id}")
    def incident(item_id:str):
        return service().logbook.item(item_id)
    @router.post("/incidents/{item_id}/acknowledge")
    def acknowledge(item_id:str,body:Operator):
        return service().logbook.operator(item_id,"acknowledge",body.note,body.confirm)
    @router.post("/incidents/{item_id}/close")
    def close(item_id:str,body:Operator):
        return service().logbook.operator(item_id,"close",body.note,body.confirm)
    @router.get("/simulation/{k}")
    def sim(k:str):
        with service().db.lock:
            return operations.simulation(service(),k)
    @router.post("/simulation/{k}")
    def simulate(k:str,body:SimChange):
        return operations.simulate(service(),k,body.op,body.kind,body.severity,body.sensor,body.confirm)
    @router.get("/settings/{k}")
    def settings(k:str):
        service().row(k)
        return service().policies[k].model_dump()
    @router.post("/settings/{k}")
    def update_settings(k:str,body:PolicyChange):
        return operations.set_settings(service(),k,body.values,body.confirm)
    @router.get("/fleet")
    def fleet():
        return service().fleet.model_dump()
    @router.post("/fleet")
    def update_fleet(body:FleetChange):
        return operations.set_fleet(service(),body.values,body.confirm)
    @router.get("/reports/incidents")
    def export_incidents(node:str|None=None,severity:str|None=None,outcome:str|None=None,status:str|None=None,start:float=0,end:float=1e12):
        if start>end:
            raise HTTPException(422,"Start must be before end")
        items=service().incidents(node,severity,outcome,status,start,end,-1)
        return StreamingResponse(reports.incident_csv(items),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=incidents.csv"})
    @router.get("/reports/incidents/{item_id}")
    def export_incident(item_id:str):
        return JSONResponse(service().logbook.item(item_id),headers={"Content-Disposition":f"attachment; filename={item_id}.json"})
    @router.get("/reports/telemetry/{k}")
    def export_telemetry(k:str,start:float=0,end:float=1e12):
        service().row(k)
        if start>end:
            raise HTTPException(422,"Start must be before end")
        return StreamingResponse(reports.telemetry_csv(service().db,k,start,end),media_type="text/csv",
                                 headers={"Content-Disposition":f"attachment; filename={k}-telemetry.csv"})
    app.include_router(router)
    return app
