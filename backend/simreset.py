"""Reset Simulation: return every *simulated* node to a clean power-on state without a restart.

Isolation guarantees (enforced and verified, not just intended):
  * hardware mode        -> refused (409); nothing is touched;
  * mixed mode           -> only nodes whose source is "simulated" are reset;
  * physical nodes       -> never receive a command, never lose a row, never have a supervisor/PID touched;
  * the reset itself publishes nothing on the bridge, so a physical device can never see it.
"""
import json
from simulator.node import VirtualNode
from .service import FleetError
from .storage import pack


def _hardware_fingerprint(s):
    """Everything that belongs to physical nodes. Must be identical before and after a simulation reset."""
    ids=[k for k,n in s.defs.items() if n.source!="simulated"]
    out={}
    for k in ids:
        out[k]=dict(
            node=s.db.one("SELECT * FROM nodes WHERE id=?",(k,)),
            telemetry=s.db.one("SELECT count(*) AS n,coalesce(max(id),0) AS m FROM telemetry WHERE node=?",(k,)),
            commands=s.db.one("SELECT count(*) AS n,coalesce(max(rowid),0) AS m FROM commands WHERE node=?",(k,)),
            incidents=s.db.one("SELECT count(*) AS n FROM incidents WHERE node=?",(k,)),
            events=s.db.one("SELECT count(*) AS n FROM events WHERE node=?",(k,)),
            supervisor=id(s.supervisors[k]),latch=s.supervisors[k].safety.latched,
            frames=len(s.frames[k]),
        )
    return out


def available(s):
    """(allowed, reason) - used by the API and the dashboard to enable/disable the button."""
    sims=[k for k,n in s.defs.items() if n.source=="simulated"]
    if s.fleet.operating_mode=="hardware":
        return False,"Disabled in hardware mode: the simulator is not running and hardware is never reset from here."
    if not sims:
        return False,"No simulated nodes are configured."
    return True,""


def reset_simulation(s,confirm):
    if not confirm:
        raise FleetError("Reset Simulation requires confirmation",422)
    allowed,why=available(s)
    if not allowed:
        raise FleetError(why)
    with s.db.lock:
        before=_hardware_fingerprint(s)
        sent_before=getattr(s.bridge,"published_commands",0) if s.bridge else 0
        now=s.clock()
        targets=[k for k,n in s.defs.items() if n.source=="simulated"]
        removed=dict(telemetry=0,incidents=0,commands=0,events=0)
        with s.db.tx():
            for k in targets:
                s.db.execute("DELETE FROM command_feedback WHERE node=?",(k,))
                for table in ("events","commands","incidents","telemetry"):
                    removed[table]+=max(s.db.execute(f"DELETE FROM {table} WHERE node=?",(k,)).rowcount,0)
                s.db.execute("DELETE FROM meta WHERE key IN (?,?,?)",("plant:"+k,"sim:"+k,"safe:"+k))
                s.db.execute("""UPDATE nodes SET mode='AUTO',manual_pwm=NULL,manual_load=NULL,override=NULL,
                                last_seen=NULL,heartbeat=NULL,health='AWAITING' WHERE id=?""",(k,))
                s.sims[k]=VirtualNode(s.defs[k],s.policies[k],s.fleet.ambient_c)
                s.supervisors[k].reset()
                s.frames[k].clear()
                s._latched.pop(k,None)
                s.disconnected.discard(k)
                s.save_plant(k)
            s.started=now                                    # nodes read AWAITING again until fresh telemetry arrives
            record=dict(nodes=targets,removed=removed,at=now,mode=s.fleet.operating_mode)
            s.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",("last_reset",pack(record)))
            s.db.event(now,"SIMULATION_RESET",record)
        if s.bridge:
            for k in targets:
                s.bridge.purge_sim(s,k)
        checks=verify(s,targets)
        after=_hardware_fingerprint(s)
        isolation=before==after and (getattr(s.bridge,"published_commands",0) if s.bridge else 0)==sent_before
        checks.append(dict(name="Hardware nodes untouched",ok=isolation,
                           detail=f"{len(before)} physical node(s) compared; no command published"))
        return dict(reset=True,nodes=targets,removed=removed,checks=checks,ok=all(c["ok"] for c in checks),
                    hardware_isolated=isolation,at=now,mode=s.fleet.operating_mode)


def verify(s,targets):
    """Read the system back and confirm it equals a freshly started simulation."""
    checks=[]
    def add(name,ok,detail=""):
        checks.append(dict(name=name,ok=bool(ok),detail=detail))
    for k in targets:
        sim=s.sims[k]
        fresh=VirtualNode(s.defs[k],s.policies[k],s.fleet.ambient_c)
        ignore=("boot",)                                     # a new boot id is the point of a restart
        add(f"{k}: plant state equals a fresh simulation",
            {a:v for a,v in sim.checkpoint().items() if a not in ignore}=={a:v for a,v in fresh.checkpoint().items() if a not in ignore})
        add(f"{k}: no injected faults",not sim.faults)
        sup=s.supervisors[k]
        snap=sup.snapshot(s.clock())
        add(f"{k}: controller nominal, no latch, PID cleared",
            snap["state"]=="NOMINAL" and not sup.safety.latched and sup.pid.integral==0.0 and not sup.reversals)
        left=s.db.one("""SELECT (SELECT count(*) FROM incidents WHERE node=?) AS i,(SELECT count(*) FROM commands WHERE node=?) AS c,
                         (SELECT count(*) FROM telemetry WHERE node=?) AS t,(SELECT count(*) FROM events WHERE node=?) AS e""",(k,k,k,k))
        add(f"{k}: alerts, commands, telemetry and sim events cleared",not any(left.values()),json.dumps(left))
        row=s.row(k)
        add(f"{k}: AUTO mode, setpoints and overrides cleared",
            row["mode"]=="AUTO" and row["manual_pwm"] is None and row["manual_load"] is None and row["override"] is None and row["health"]=="AWAITING")
        add(f"{k}: history buffer empty",not s.frames[k])
    return checks
