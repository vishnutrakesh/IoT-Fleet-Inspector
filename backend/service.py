import json
import logging
import time
from collections import deque
from threading import Event, Thread

from .config import Fleet, Policy
from .ingestion import normalize
from .detection import evaluate
from .diagnosis import assess
from .control import Commands,manual_step
from .incidents import Incidents
from .models import Telemetry
from .storage import pack
from simulator.node import VirtualNode
from controller.supervisor import Supervisor,observe

# Which incident a control event belongs to (for the incident timeline).
EVENT_INCIDENT={"temperature_c":"thermal","humidity_rh_pct":"humidity","airflow_m_s":"airflow","fan_rpm":"fan",
                "power_w":"power","current_a":"current","voltage_v":"voltage","thermal":"thermal","power":"power","voltage":"voltage"}

log=logging.getLogger("fleet")


class FleetError(Exception):
    def __init__(self, message, status=409):
        self.status=status
        super().__init__(message)


class Service:
    def __init__(self, db, config, clock=time.time):
        self.db,self.config,self.clock=db,config,clock
        self.fleet=Fleet.model_validate_json(db.one("SELECT value FROM meta WHERE key='fleet'")["value"])
        self.defs={n.id:n for n in config.nodes}
        self.policies={k:Policy.model_validate_json(self.row(k)["settings"]) for k in self.defs}
        self.sims={k:VirtualNode(n,self.policies[k],self.fleet.ambient_c) for k,n in self.defs.items() if n.source=="simulated"}
        for k,sim in self.sims.items():
            plant=db.one("SELECT value FROM meta WHERE key=?",("plant:"+k,))
            if plant:
                sim.restore(json.loads(plant["value"]))
                continue
            saved=db.one("SELECT value FROM meta WHERE key=?",("sim:"+k,))
            if saved:
                cfg=json.loads(saved["value"])
                sim.running=cfg["running"]
                for fault in cfg["faults"]:
                    sim.inject(fault["kind"],fault["severity"],fault["sensor"])
        self.supervisors={k:Supervisor(k,self.policies[k]) for k in self.defs}
        self._latched={}
        for k,sup in self.supervisors.items():              # a latched safe state survives a restart
            saved=db.one("SELECT value FROM meta WHERE key=?",("safe:"+k,))
            if saved:
                rec=json.loads(saved["value"])
                sup.safety.restore_latch(rec["reason"],rec["since"])
                self._latched[k]=rec["reason"]
        self.frames={}
        for k in self.defs:
            rows=db.all("SELECT frame FROM telemetry WHERE node=? ORDER BY id DESC LIMIT 260",(k,))
            self.frames[k]=deque((json.loads(x["frame"]) for x in reversed(rows)),maxlen=260)
        self.stop=Event()
        self.thread=None
        self.bridge=None
        self.commands=Commands(self)
        self.logbook=Incidents(self)
        self.disconnected=set()
        self.started=clock()
        self.last_error=None
        self.last_tick=None

    def row(self,k):
        r=self.db.one("SELECT * FROM nodes WHERE id=?",(k,))
        if not r or k not in self.defs:
            raise FleetError("Unknown node",404)
        return r

    def enabled(self,k):
        return self.fleet.operating_mode=="mixed" or (self.defs[k].source=="simulated")== (self.fleet.operating_mode=="simulation")

    def start(self):
        self.thread=Thread(target=self._loop,name="fleet-clock",daemon=True)
        self.thread.start()

    def _loop(self):
        prev=self.clock()-self.fleet.sample_seconds
        while not self.stop.is_set():
            now=self.clock()
            try:
                self.tick(now,max(0.05,min(now-prev,5)))
                self.last_error=None
            except Exception as exc:
                self.last_error=str(exc)
                log.exception("Fleet tick failed")
            prev=now
            self.stop.wait(self.fleet.sample_seconds)

    def shutdown(self):
        self.stop.set()
        if self.thread:
            self.thread.join()
        if self.bridge:
            self.bridge.close()

    def tick(self,now,dt=1):
        self.last_tick=now
        with self.db.lock:
            if self.bridge:
                self.bridge.drain(self,now)
            for k,sim in self.sims.items():
                if not self.enabled(k):
                    continue
                raw=sim.step(dt,now)
                if raw:
                    if not self.bridge or not self.bridge.send_sim(k,"telemetry",raw):
                        self.ingest(raw,now,k)
                self.save_plant(k)
            self.maintenance(now)

    def save_plant(self,k):
        self.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        ("plant:"+k,pack(self.sims[k].checkpoint())))

    def maintenance(self,now):
        self.commands.advance(now)
        for k in self.defs:
            if not self.enabled(k):
                continue
            r=self.row(k)
            status=self.freshness(r,now)
            if status in ("STALE","OFFLINE") and r["health"]!=status:
                self.db.execute("UPDATE nodes SET health=? WHERE id=?",(status,k))
                self.db.event(now,"NODE_"+status,{"last_seen":r["last_seen"]},k)
                for e in self.supervisors[k].comm_lost(now):
                    self.db.event(now,e["type"],e["detail"],k)
                self.commands.feedback(k,None,now)
                if status=="OFFLINE":
                    self.logbook.offline(k,now)
                else:
                    self.logbook.verify(k,None,now,False)

    def freshness(self,row,now):
        p=self.policies[row["id"]]
        if row["id"] in self.disconnected:
            return "OFFLINE"
        if row["last_seen"] is None:
            return "OFFLINE" if now-self.started>=p.offline_s else "AWAITING"
        age=now-row["last_seen"]
        return "OFFLINE" if age>=p.offline_s else "STALE" if age>=p.stale_s else "LIVE"

    def ingest(self,payload,now=None,topic_node=None):
        msg=Telemetry.model_validate(payload)
        now=self.clock() if now is None else now
        k=msg.node_id
        with self.db.tx():
            row=self.row(k)
            if topic_node and k!=topic_node or msg.source!=row["source"] or not self.enabled(k):
                raise FleetError("Node identity, source or operating mode mismatch",422)
            t=msg.timestamp.timestamp()
            if now-t>=self.policies[k].stale_s or t>now+2:
                raise FleetError("Outside live telemetry time window",422)
            prior=self.frames[k]
            if self.db.one("SELECT 1 FROM telemetry WHERE node=? AND boot=? AND seq=?",(k,msg.boot_id,msg.sequence)):
                return {"result":"duplicate"}
            if prior and (t<=prior[-1]["t"] or (msg.boot_id==prior[-1]["boot_id"] and msg.sequence<=prior[-1]["sequence"])):
                raise FleetError("Out-of-order telemetry",422)
            if prior and msg.boot_id!=prior[-1]["boot_id"] and self.db.one("SELECT 1 FROM telemetry WHERE node=? AND boot=?",(k,msg.boot_id)):
                raise FleetError("Superseded boot session",422)
            contiguous=bool(prior and msg.boot_id==prior[-1]["boot_id"] and t-prior[-1]["t"]<self.policies[k].stale_s)
            recent=list(prior) if contiguous else []
            frame=normalize(msg,self.policies[k],recent)
            self.process(k,frame,recent,row,now)
            self.db.execute("INSERT INTO telemetry(node,t,received,boot,seq,raw,frame) VALUES(?,?,?,?,?,?,?)",
                            (k,t,now,msg.boot_id,msg.sequence,msg.model_dump_json(),pack(frame)))
            self.db.execute("UPDATE nodes SET last_seen=?,heartbeat=CASE WHEN ? THEN ? ELSE heartbeat END,health=?,override=? WHERE id=?",
                            (t,msg.health.heartbeat,now,frame["health"],frame.get("override"),k))
            if not contiguous:
                prior.clear()
            prior.append(frame)
            self.disconnected.discard(k)
            return {"result":"accepted","sequence":msg.sequence}

    def process(self,k,frame,recent,row,now):
        p=self.policies[k]
        evaluate(frame,recent,p)
        diagnoses=assess(frame,p)
        frame["diagnoses"]=[d["suspected_cause"] for d in diagnoses.values()]
        if any(d["severity"]=="CRITICAL" and not d["kind"].startswith("sensor:") for d in diagnoses.values()):
            frame["health"]="CRITICAL"
        elif any(state=="FAULT" for state in frame["states"].values()):
            frame["health"]="FAULT"
        else:
            frame["health"]="WARNING" if diagnoses else "NORMAL"
        ids=self.logbook.observe(k,diagnoses,frame,now)
        thermal=self.db.one("SELECT id FROM incidents WHERE node=? AND kind='thermal' AND closed IS NULL",(k,))
        sup=self.supervisors[k]
        obs=observe(frame,row,bool(thermal))
        for e in sup.comm_restored(now,obs):
            self.db.event(now,e["type"],e["detail"],k)
        started=time.perf_counter()
        d=sup.decide(obs)
        sup.diag.record_latency((time.perf_counter()-started)*1000)
        frame["control"]=d.compact()
        self.record_control_events(k,d,ids,now)
        self.persist_latch(k,now)
        target,reason,safety=d.fan_pwm,d.fan_reason,d.fan_safety
        frame["override"]=d.label or frame["actuator"]["local_override"]
        current=frame["actuator"]["fan_pwm_pct"]
        if frame["override"]!=row["override"]:
            self.db.event(now,"SAFETY_OVERRIDE" if frame["override"] else "SAFETY_CLEARED",{"reason":frame["override"]},k)
        if d.revert_manual:
            self.db.execute("UPDATE nodes SET mode='AUTO',manual_pwm=NULL,manual_load=NULL WHERE id=?",(k,))
            self.db.event(now,"MODE_CHANGED",{"mode":"AUTO","reason":"Manual override expired"},k)
            self.commands.issue(k,current,"Manual override expired","AUTO",now,priority=True)
            row=dict(row,mode="AUTO",manual_pwm=None,manual_load=None)
        if d.fan_send or row["mode"]!=frame["actuator"]["mode"] or safety and reason!=row["override"]:
            repeat_failure=self.repeat_failure(k,"SET_FAN_PWM",target,reason)
            protection_cleared=bool(row["override"] and not frame["override"])
            if not repeat_failure or protection_cleared:
                incident=ids.get("sensor:temperature_c") if reason=="Temperature sensor fallback" else None
                incident=incident or (thermal["id"] if thermal else None)
                self.commands.issue(k,target,reason,row["mode"],now,incident,priority=safety)
        if d.load_send and not self.repeat_failure(k,"SET_LOAD_LIMIT",d.load_pct,d.load_reason):
            incident=ids.get(d.load_incident_kind) if d.load_incident_kind else None
            self.commands.issue(k,d.load_pct,d.load_reason,row["mode"],now,incident or (thermal["id"] if thermal and d.load_reason else None),
                                priority=d.load_safety,action="SET_LOAD_LIMIT")
        self.commands.feedback(k,frame,now)
        self.logbook.verify(k,frame,now,bool(recent))
        if frame["health"]=="NORMAL" and self.db.one("SELECT 1 FROM incidents WHERE node=? AND closed IS NULL",(k,)):
            frame["health"]="RECOVERING"
        if frame["health"]!=row["health"]:
            self.db.event(now,"NODE_"+frame["health"],{"previous":row["health"]},k)

    def repeat_failure(self,k,action,target,reason):
        """Do not hammer a device with the identical command that just failed (e.g. refused by local protection)."""
        latest=self.db.one("SELECT * FROM commands WHERE node=? AND json_extract(payload,'$.action')=? ORDER BY issued DESC,rowid DESC LIMIT 1",(k,action))
        if not latest or latest["status"] not in ("failed","expired"):
            return False
        body=json.loads(latest["payload"])
        return body.get("target_pwm_pct",body.get("target_load_pct"))==target and body["reason"]==reason

    def record_control_events(self,k,decision,ids,now):
        for e in decision.events:
            d=e["detail"]
            kind=EVENT_INCIDENT.get(d.get("parameter") or d.get("ceiling") or "")
            self.db.event(now,e["type"],d,k,ids.get(kind) if kind else None)

    def persist_latch(self,k,now):
        reason=self.supervisors[k].safety.latched
        if reason==self._latched.get(k):
            return
        if reason:
            self.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            ("safe:"+k,pack({"reason":reason,"since":now})))
            self._latched[k]=reason
        else:
            self.db.execute("DELETE FROM meta WHERE key=?",("safe:"+k,))
            self._latched.pop(k,None)

    def clear_safe_state(self,k,confirmed,note=""):
        with self.db.tx():
            n=self.detail(k)
            if not confirmed or not n["enabled"] or n["freshness"]!="LIVE":
                raise FleetError("Clearing the safe state requires confirmation and a live, enabled node")
            sup=self.supervisors[k]
            if not sup.safety.latched:
                raise FleetError("No safe state is latched on this node")
            ok,why=sup.clear_safe_state()
            if not ok:
                raise FleetError("Safe state not cleared: "+why)
            self.persist_latch(k,self.clock())
            self.db.event(self.clock(),"SAFE_STATE_CLEARED",{"note":note,"detail":why},k)
            return {"cleared":True,"detail":why}

    def control(self,k):
        """Supervisor snapshot plus delivery statistics for the dashboard."""
        with self.db.lock:
            self.row(k)
            now=self.clock()
            snap=self.supervisors[k].snapshot(now)
            stats=self.db.all("SELECT status,count(*) AS n FROM commands WHERE node=? AND issued>? GROUP BY status",(k,now-600))
            total=sum(x["n"] for x in stats)
            ok=sum(x["n"] for x in stats if x["status"]=="acknowledged")
            snap["delivery"]=dict(window_s=600,commands=total,acknowledged=ok,success_pct=100*ok/total if total else None)
            snap["freshness"]=self.freshness(self.row(k),now) if self.enabled(k) else "DISABLED"
            snap["enabled"]=self.enabled(k)
            snap["source"]=self.defs[k].source
            snap["name"]=self.defs[k].name
            return snap

    def set_mode(self,k,mode,confirmed):
        with self.db.tx():
            n=self.detail(k)
            if not confirmed or not n["enabled"] or n["freshness"]!="LIVE":
                raise FleetError("A confirmed mode change requires a live, enabled node")
            current=n["latest"]["actuator"]["fan_pwm_pct"]
            if n["override"] and mode=="MANUAL" and self.supervisors[k].safety.latched:
                raise FleetError("Manual override is not available while a safe state is latched")
            self.db.execute("UPDATE nodes SET mode=?, manual_pwm=?, manual_load=? WHERE id=?",(mode,current if mode=="MANUAL" else None,
                            n["latest"]["actuator"].get("load_limit_pct") if mode=="MANUAL" and n["latest"]["actuator"].get("load_supported") else None,k))
            self.db.event(self.clock(),"MODE_CHANGED",{"mode":mode},k)
            result=self.commands.issue(k,current,"Operator mode change",mode,self.clock(),priority=True)
            return {"mode":mode,"command_id":result}

    def manual_fan(self,k,pwm,confirmed):
        with self.db.tx():
            n=self.detail(k)
            if not confirmed or not n["enabled"] or n["mode"]!="MANUAL" or n["freshness"]!="LIVE" or n["override"]:
                raise FleetError("Manual fan requires confirmation, live manual mode and clear safety protection")
            p=self.policies[k]
            if not p.pwm_min<=pwm<=p.pwm_max:
                raise FleetError("Fan target outside this node's safe limits",422)
            self.db.execute("UPDATE nodes SET manual_pwm=? WHERE id=?",(pwm,k))
            self.db.event(self.clock(),"MANUAL_TARGET",{"pwm":pwm},k)
            current=n["latest"]["actuator"]["fan_pwm_pct"]
            step=manual_step(current,pwm,p,self.fleet.sample_seconds)
            thermal=self.db.one("SELECT id FROM incidents WHERE node=? AND kind='thermal' AND closed IS NULL",(k,))
            key=self.commands.issue(k,step,"Manual setpoint","MANUAL",self.clock(),thermal["id"] if thermal else None,priority=True)
            return {"command_id":key,"status":self.db.one("SELECT status FROM commands WHERE id=?",(key,))["status"]}

    def manual_load(self,k,pct,confirmed):
        with self.db.tx():
            n=self.detail(k)
            if not confirmed or not n["enabled"] or n["mode"]!="MANUAL" or n["freshness"]!="LIVE" or n["override"]:
                raise FleetError("Manual load limit requires confirmation, live manual mode and clear safety protection")
            if not n["latest"]["actuator"].get("load_supported"):
                raise FleetError("This node has no load actuator",422)
            p=self.policies[k]
            if not p.load_min_pct<=pct<=100:
                raise FleetError(f"Load limit must be between {p.load_min_pct} and 100",422)
            self.db.execute("UPDATE nodes SET manual_load=? WHERE id=?",(pct,k))
            self.db.event(self.clock(),"MANUAL_LOAD_TARGET",{"pct":pct},k)
            key=self.commands.issue(k,pct,"Manual load limit","MANUAL",self.clock(),None,priority=True,action="SET_LOAD_LIMIT")
            return {"command_id":key,"status":self.db.one("SELECT status FROM commands WHERE id=?",(key,))["status"]}

    def detail(self,k):
        with self.db.lock:
            r=self.row(k)
            f=self.frames[k][-1] if self.frames[k] else None
            fresh=self.freshness(r,self.clock()) if self.enabled(k) else "DISABLED"
            return dict(id=k,name=r["name"],location=r["location"],source=r["source"],mode=r["mode"],manual_pwm=r["manual_pwm"],
                        health=r["health"] if fresh=="LIVE" else fresh,freshness=fresh,last_seen=r["last_seen"],
                        heartbeat=r["heartbeat"],enabled=self.enabled(k),override=r["override"] if fresh=="LIVE" else None,
                        latest=f if fresh=="LIVE" else None,settings=self.policies[k].model_dump(),
                        incidents=self.db.one("SELECT count(*) AS n FROM incidents WHERE node=? AND closed IS NULL",(k,))["n"])

    def incidents(self,node=None,severity=None,outcome=None,status=None,start=0,end=1e12,limit=300):
        sql="""SELECT * FROM incidents WHERE opened BETWEEN ? AND ?
               AND (? IS NULL OR node=?) AND (? IS NULL OR severity=?) AND (? IS NULL OR outcome=?)
               AND (? IS NULL OR (CASE WHEN closed IS NULL THEN 'open' ELSE 'closed' END)=?)
               ORDER BY opened DESC,id DESC LIMIT ?"""
        rows=self.db.all(sql,(start,end,node,node,severity,severity,outcome,outcome,status,status,limit))
        return [self.decode_incident(r) for r in rows]

    @staticmethod
    def decode_incident(row):
        return row|{key:json.loads(row[key]) for key in ("diagnosis","baseline","verification")}

    def history(self,k,start,end,limit):
        self.row(k)
        rows=self.db.all("SELECT frame FROM telemetry WHERE node=? AND t BETWEEN ? AND ? ORDER BY t DESC LIMIT ?",(k,start,end,limit))
        return [json.loads(r["frame"]) for r in reversed(rows)]
