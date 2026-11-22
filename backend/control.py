"""Deterministic fan policy and delivery ledger."""
import json
from uuid import uuid4
from .models import Ack,FanCommand
from .storage import pack,utc


def target_for(frame,row,p,recent,thermal_open):
    v=frame["values"]["temperature_c"]
    current=frame["actuator"]["fan_pwm_pct"]
    local=frame["actuator"].get("local_override")
    if v is None or frame.get("integrity_fault"):
        return max(current,p.pwm_fallback),"Temperature sensor fallback",True
    if v>=p.temp_crit or local=="Emergency thermal protection" or row["override"]=="Emergency thermal protection" and v>p.temp_warn-p.temp_hyst:
        return p.pwm_max,"Emergency thermal protection",True
    if row["mode"]=="MANUAL":
        goal=row["manual_pwm"] if row["manual_pwm"] is not None else current
        dt=frame["t"]-recent[-1]["t"] if recent else 1.0
        return manual_step(current,goal,p,min(dt,p.stale_s)),"Manual setpoint",False
    demand=p.pwm_idle+p.gain*max(0,v-p.setpoint_c)
    if frame["states"].get("trend")=="WARNING":
        demand=max(demand,p.pwm_idle+p.ramp_per_s)
    if thermal_open:
        demand=max(demand,current)
    # Apply ramp limits relative to measured PWM and elapsed sample time.
    dt=min(p.stale_s,frame["t"]-recent[-1]["t"]) if recent else 1.0
    step=max(1,round(p.ramp_per_s*dt))
    # Reduce slowly after a verified incident to avoid an artificial rebound as the rotor spools down.
    release=max(1,round(step/3))
    target=round(max(current-release,min(current+step,demand)))
    return max(p.pwm_min,min(p.pwm_max,target)),"Thermal control",False


def manual_step(current,goal,p,dt):
    delta=max(1,round(p.ramp_per_s*dt))
    return max(p.pwm_min,min(p.pwm_max,max(current-delta,min(current+delta,goal))))


class Commands:
    def __init__(self,service):
        self.s=service
        self.db=service.db

    def issue(self,k,target,reason,mode,now,incident=None,priority=False):
        p=self.s.policies[k]
        if not p.pwm_min<=target<=p.pwm_max:
            raise ValueError("Target outside configured fan bounds")
        active=self.db.one("SELECT * FROM commands WHERE node=? AND status='pending' ORDER BY issued DESC LIMIT 1",(k,))
        if active:
            old=json.loads(active["payload"])
            if old["target_pwm_pct"]==target and old["mode"]==mode:
                return active["id"]
            if not priority:
                return active["id"]
            self.finish(active,"failed","Superseded by newer operator or safety command",now)
        cmd=FanCommand(schema_version="1.0",command_id=uuid4(),node_id=k,issued_at=utc(now),expires_at=utc(now+p.cmd_ttl_s),
                       action="SET_FAN_PWM",target_pwm_pct=target,reason=reason,mode=mode)
        key=str(cmd.command_id)
        self.db.execute("""INSERT INTO commands(id,node,incident,issued,expires,payload,status) VALUES(?,?,?,?,?,?,'pending')""",
                        (key,k,incident,now,now+p.cmd_ttl_s,cmd.model_dump_json()))
        self.db.event(now,"COMMAND_REQUESTED",cmd.model_dump(mode="json"),k,incident,key)
        self.send(self.db.one("SELECT * FROM commands WHERE id=?",(key,)),now)
        return key

    def send(self,c,now):
        self.db.execute("UPDATE commands SET attempts=attempts+1,last_try=? WHERE id=?",(now,c["id"]))
        cmd=FanCommand.model_validate_json(c["payload"])
        k=c["node"]
        bridge=self.s.bridge
        if k in self.s.sims and (not bridge or not bridge.sim_online):
            sim=self.s.sims[k]
            if sim.running and not sim.network_lost:
                self.accept(sim.apply(cmd,now),k,now)
                self.s.save_plant(k)
        elif bridge:
            bridge.publish_command(k,cmd.model_dump(mode="json"))

    def finish(self,c,state,reason,now,ack=None):
        data=ack or {"reason":reason}
        self.db.execute("UPDATE commands SET status=?,ack=? WHERE id=?",(state,pack(data),c["id"]))
        self.db.event(now,"COMMAND_"+state.upper(),data,c["node"],c["incident"],c["id"])

    def accept(self,payload,topic_node,now):
        ack=Ack.model_validate(payload)
        c=self.db.one("SELECT * FROM commands WHERE id=?",(str(ack.command_id),))
        if not c or ack.node_id!=topic_node or c["node"]!=ack.node_id:
            raise ValueError("Acknowledgement identity mismatch")
        if c["status"]!="pending":
            return c["status"]
        if now>=c["expires"] or not c["issued"]-2<=ack.timestamp.timestamp()<=min(c["expires"],now+2):
            self.finish(c,"expired","Acknowledgement outside command lifetime",now)
            return "expired"
        target=json.loads(c["payload"])["target_pwm_pct"]
        good=ack.accepted and ack.applied_pwm_pct==target
        state="acknowledged" if good else "failed"
        self.finish(c,state,ack.reason,now,ack.model_dump(mode="json"))
        if good:
            p=self.s.policies[c["node"]]
            rec={"ack_time":now,"pwm":target,"window_s":p.verify_s,"deadline_s":p.deadline_s,
                 "stable_since":None,"last_t":None,"rpm_at_ack":ack.fan_rpm}
            self.db.execute("INSERT OR IGNORE INTO command_feedback VALUES(?,?,'OBSERVING',?)",(c["id"],c["node"],pack(rec)))
        return state

    def advance(self,now):
        for c in self.db.all("SELECT * FROM commands WHERE status='pending'"):
            p=self.s.policies[c["node"]]
            if now>=c["expires"]:
                self.finish(c,"expired","No valid acknowledgement before expiry",now)
            elif c["attempts"]<=p.max_retries and now-(c["last_try"] or 0)>=p.retry_s:
                self.send(c,now)

    def feedback(self,k,f,now):
        p=self.s.policies[k]
        rows=self.db.all("SELECT * FROM command_feedback WHERE node=? AND status='OBSERVING'",(k,))
        for r in rows:
            rec=json.loads(r["data"])
            if f and f["t"]<=rec["ack_time"]:
                continue
            result="OBSERVING"
            if f is None:
                result="INCONCLUSIVE"
                rec["reason"]="Telemetry became stale before the response was verified"
            else:
                v=f["values"]
                rec["after"]={"t":f["t"],"fan_rpm":v["fan_rpm"],"airflow_m_s":v["airflow_m_s"],
                              "temperature_c":v["temperature_c"],"pwm":f["actuator"]["fan_pwm_pct"]}
                if rec["last_t"] is not None and f["t"]-rec["last_t"]>=p.stale_s:
                    rec["stable_since"]=None
                rec["last_t"]=f["t"]
                superseded=self.db.one("""SELECT 1 FROM commands WHERE node=? AND issued>? AND status='acknowledged'
                        AND json_extract(payload,'$.target_pwm_pct')!=? LIMIT 1""",(k,rec["ack_time"],rec["pwm"]))
                if superseded:
                    result="INCONCLUSIVE"
                    rec["reason"]="A different target superseded this command during its observation window"
                else:
                    available=f["rpm_ratio"] is not None and v["airflow_m_s"] is not None
                    ok=available and f["actuator"]["fan_pwm_pct"]==rec["pwm"] and f["rpm_ratio"]>=p.rpm_ratio_warn+p.rpm_hyst and v["airflow_m_s"]>=p.air_warn+p.air_hyst
                    if ok:
                        if rec["stable_since"] is None:
                            rec["stable_since"]=f["t"]
                        if f["t"]-rec["stable_since"]>=rec["window_s"]:
                            result="VERIFIED"
                            rec["reason"]="Measured RPM and airflow sustained the requested fan response"
                    else:
                        rec["stable_since"]=None
                    if result=="OBSERVING" and now-rec["ack_time"]>=rec["deadline_s"]:
                        result="UNRESOLVED" if available else "INCONCLUSIVE"
                        rec["reason"]="Required cooling feedback did not meet the verification window" if available else "Required cooling feedback unavailable"
            self.db.execute("UPDATE command_feedback SET status=?,data=? WHERE command=?",(result,pack(rec),r["command"]))
            if result!="OBSERVING":
                link=self.db.one("SELECT incident FROM commands WHERE id=?",(r["command"],))
                self.db.event(now,"ACTUATOR_"+result,rec,k,link["incident"],r["command"])

    def enrich(self,row):
        fb=self.db.one("SELECT status,data FROM command_feedback WHERE command=?",(row["id"],))
        return row|{"payload":json.loads(row["payload"]),"ack":json.loads(row["ack"]) if row["ack"] else None,
                    "measured_response":({"status":fb["status"]}|json.loads(fb["data"])) if fb else None}

    def list(self,k,limit=50):
        return [self.enrich(r) for r in self.db.all("SELECT * FROM commands WHERE node=? ORDER BY issued DESC,rowid DESC LIMIT ?",(k,limit))]
