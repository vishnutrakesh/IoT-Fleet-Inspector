import json
from uuid import uuid4
from .diagnosis import snapshot
from .verification import inspect
from .storage import pack


class Incidents:
    def __init__(self,service):
        self.s=service
        self.db=service.db

    def observe(self,k,diagnoses,frame,now):
        ids={}
        for kind,d in diagnoses.items():
            item=self.db.one("SELECT * FROM incidents WHERE node=? AND kind=? AND closed IS NULL",(k,kind))
            if item:
                key=item["id"]
                old=json.loads(item["diagnosis"])
                d=d|{"node_id":k,"incident_id":key}
                self.db.execute("UPDATE incidents SET last_seen=?,severity=?,diagnosis=? WHERE id=?",
                                (now,d["severity"],pack(d),key))
                if old["suspected_cause"]!=d["suspected_cause"] or old["severity"]!=d["severity"]:
                    self.db.event(now,"DIAGNOSIS_REVISED",d,k,key)
            else:
                key="INC-"+uuid4().hex[:12].upper()
                d=d|{"node_id":k,"incident_id":key}
                policy=self.s.policies[k]
                base=snapshot(frame) if frame else {}
                verification=dict(window_s=policy.verify_s,deadline_s=policy.deadline_s,stable_since=None,samples=0)
                self.db.execute("""INSERT INTO incidents(id,node,kind,opened,last_seen,severity,status,outcome,diagnosis,baseline,verification)
                        VALUES(?,?,?,?,?,?,'OPEN','OBSERVING',?,?,?)""",
                        (key,k,kind,now,now,d["severity"],pack(d),pack(base),pack(verification)))
                self.db.event(now,"INCIDENT_OPENED",d,k,key)
            ids[kind]=key
        return ids

    def verify(self,k,frame,now,contiguous=True):
        for inc in self.s.incidents(node=k,status="open"):
            cmds=self.db.all("SELECT id,status,issued FROM commands WHERE incident=? ORDER BY issued DESC,rowid DESC LIMIT 1",(inc["id"],))
            outcome,record=inspect(inc,frame,self.s.policies[k],now,cmds,contiguous)
            status={"RECOVERED":"RESOLVED","UNRESOLVED":"ESCALATED","PARTIALLY_RECOVERED":"OPEN",
                    "INCONCLUSIVE":"OPEN","OBSERVING":"OPEN"}[outcome]
            closed=now if outcome=="RECOVERED" else None
            note=record["reason"] if closed else None
            self.db.execute("UPDATE incidents SET outcome=?,status=?,verification=?,closed=?,note=COALESCE(?,note) WHERE id=?",
                            (outcome,status,pack(record),closed,note,inc["id"]))
            if outcome=="UNRESOLVED" and not inc["diagnosis"]["requires_human"]:
                self.db.execute("UPDATE incidents SET diagnosis=? WHERE id=?",(pack(inc["diagnosis"]|{"requires_human":True}),inc["id"]))
            if outcome!=inc["outcome"]:
                self.db.event(now,"VERIFICATION_"+outcome,record,k,inc["id"])

    def offline(self,k,now):
        d=dict(kind="connectivity",suspected_cause="Node telemetry interrupted",ranked_causes=[
            {"cause":"Network or node unavailable","confidence":0.70},{"cause":"Sampling process stopped","confidence":0.5}],
            severity="CRITICAL",confidence=.70,affected_parameters=["telemetry"],requires_human=True,
            evidence=["Fresh sequenced telemetry has not arrived within the configured timeout."],
            explanation="The backend cannot verify current environmental or actuator conditions.",
            recommended_actions=["Check the node, power and messaging connection."],constraints=["Local protection remains authoritative."],
            measurements={})
        self.observe(k,{"connectivity":d},None,now)
        self.verify(k,None,now,False)

    def item(self,key):
        row=self.db.one("SELECT * FROM incidents WHERE id=?",(key,))
        if not row:
            from .service import FleetError
            raise FleetError("Unknown incident",404)
        i=self.s.decode_incident(row)
        i["timeline"]=[e|{"detail":json.loads(e["detail"])} for e in self.db.all("SELECT * FROM events WHERE incident=? ORDER BY t,id",(key,))]
        i["commands"]=[self.s.commands.enrich(c)
                       for c in self.db.all("SELECT * FROM commands WHERE incident=? ORDER BY issued,rowid",(key,))]
        return i

    def operator(self,key,action,note,confirm):
        from .service import FleetError
        with self.db.tx():
            i=self.item(key)
            now=self.s.clock()
            if action=="acknowledge":
                if i["ack"] is None:
                    self.db.execute("UPDATE incidents SET ack=? WHERE id=?",(now,key))
                    self.db.event(now,"OPERATOR_ACKNOWLEDGED",{"note":note},i["node"],key)
            else:
                if not confirm or not note.strip():
                    raise FleetError("Closing requires confirmation and a closure note",422)
                if i["closed"] is None:
                    outcome="INCONCLUSIVE" if i["outcome"]=="OBSERVING" else i["outcome"]
                    self.db.execute("UPDATE incidents SET closed=?,status='CLOSED_BY_OPERATOR',note=?,outcome=? WHERE id=?",(now,note,outcome,key))
                    self.db.event(now,"OPERATOR_CLOSED",{"note":note,"outcome":outcome},i["node"],key)
            return self.item(key)
