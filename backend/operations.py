from .config import Fleet,Policy
from .service import FleetError
from .storage import pack
from simulator.node import VirtualNode,FAULTS

def simulation(s,k):
    s.row(k)
    if k not in s.sims:
        raise FleetError("Simulation controls require a simulated node",422)
    sim=s.sims[k]
    return dict(node=k,running=sim.running,faults=sim.faults,catalog=FAULTS,enabled=s.enabled(k),
                ambient_c=sim.ambient,source="simulated")

def simulate(s,k,op,kind,severity,sensor,confirm):
    with s.db.tx():
        simulation(s,k)
        if not s.enabled(k):
            raise FleetError("This node is disabled in the current operating mode")
        sim=s.sims[k]
        if op=="inject":
            if kind not in FAULTS:
                raise FleetError("Select a supported fault",422)
            sim.inject(kind,severity,sensor)
        elif op=="remove":
            key=f"{kind}:{sensor}" if kind and kind.startswith("sensor_") else kind
            if key not in sim.faults:
                raise FleetError("That fault is not active",404)
            del sim.faults[key]
        elif op=="start":
            sim.running=True
        elif op=="stop":
            sim.running=False
        elif op=="reset":
            if not confirm:
                raise FleetError("Reset requires confirmation",422)
            sim=s.sims[k]=VirtualNode(s.defs[k],s.policies[k],s.fleet.ambient_c)
            s.supervisors[k].reset()
            s.persist_latch(k,s.clock())
            s.db.execute("UPDATE nodes SET mode='AUTO',manual_pwm=NULL,manual_load=NULL,override=NULL WHERE id=?",(k,))
            for c in s.db.all("SELECT * FROM commands WHERE node=? AND status='pending'",(k,)):
                s.commands.finish(c,"failed","Operator reset the simulated node",s.clock())
        s.save_plant(k)
        state=dict(running=sim.running,faults=list(sim.faults.values()))
        s.db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",("sim:"+k,pack(state)))
        s.db.event(s.clock(),"SIM_"+op.upper(),{"fault":kind,"severity":severity,"sensor":sensor},k)
        return simulation(s,k)

def set_settings(s,k,patch,confirm):
    if not confirm:
        raise FleetError("Confirm the policy change",422)
    with s.db.tx():
        row=s.row(k)
        try:
            policy=Policy.model_validate(s.policies[k].model_dump()|patch)
        except ValueError as e:
            raise FleetError(str(e),422) from e
        target=row["manual_pwm"]
        if target is not None and not policy.pwm_min<=target<=policy.pwm_max:
            raise FleetError("Existing manual setpoint falls outside the proposed limits",422)
        old=s.policies[k]
        s.db.execute("UPDATE nodes SET settings=? WHERE id=?",(policy.model_dump_json(),k))
        s.policies[k]=policy
        s.supervisors[k].set_policy(policy)
        if k in s.sims:
            s.sims[k].policy=policy
        s.db.event(s.clock(),"SETTINGS_UPDATED",{"before":old.model_dump(),"after":policy.model_dump()},k)
        return policy.model_dump()

def set_fleet(s,fleet:Fleet,confirm):
    if not confirm:
        raise FleetError("Confirm the fleet configuration",422)
    with s.db.tx():
        old=s.fleet
        s.fleet=fleet
        s.db.execute("UPDATE meta SET value=? WHERE key='fleet'",(fleet.model_dump_json(),))
        for sim in s.sims.values():
            sim.ambient=fleet.ambient_c
        for k in s.defs:
            if not s.enabled(k):
                for c in s.db.all("SELECT * FROM commands WHERE node=? AND status='pending'",(k,)):
                    s.commands.finish(c,"failed","Node disabled by operator",s.clock())
                s.logbook.verify(k,None,s.clock(),False)
        s.db.event(s.clock(),"FLEET_SETTINGS_UPDATED",{"before":old.model_dump(),"after":fleet.model_dump()})
        return fleet.model_dump()
