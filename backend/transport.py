"""MQTT callbacks only enqueue messages. The fleet loop serializes ingestion and actuation."""
import json
import logging
import os
from queue import Empty, Full, Queue
from uuid import uuid4

from .models import FanCommand,LoadCommand,Status,Wire
from .storage import utc

log=logging.getLogger("fleet")


class Bridge:
    def __init__(self,host,user,password,port=1883,ca=None,simulate=True):
        import paho.mqtt.client as mqtt
        if not user or not password:
            raise ValueError("Authenticated MQTT needs FLEET_MQTT_USER and FLEET_MQTT_PASSWORD")
        self.client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id="inspector-"+uuid4().hex[:12])
        self.client.username_pw_set(user,password)
        if ca:
            self.client.tls_set(ca_certs=ca)
        self.client.will_set("fleet/backend/status",'{"online":false}',qos=1,retain=True)
        self.simulate=simulate
        self.last_beacon=0.0
        self.connected=False
        self.messages=Queue(maxsize=2000)
        self.published_commands=0
        self.status="connecting"
        self.client.on_connect=self.on_connect
        self.client.on_disconnect=self.on_disconnect
        self.client.on_message=self.on_message
        self.client.on_connect_fail=lambda *_: self.set_status(False,"unavailable · reconnecting")
        self.client.reconnect_delay_set(1,15)
        self.client.connect_async(host,port,keepalive=10)
        self.client.loop_start()

    @property
    def sim_online(self):
        return self.simulate and self.connected

    def set_status(self,connected,message):
        self.connected,self.status=connected,message

    def on_connect(self,client,userdata,flags,reason,properties):
        if reason.is_failure:
            self.set_status(False,str(reason))
            return
        topics=["telemetry","status","command_ack","event"]
        if self.simulate:
            topics.append("command")
        client.subscribe([("fleet/+/"+topic,1) for topic in topics])
        self.set_status(True,"online")
        client.publish("fleet/backend/status",'{"online":true}',qos=1,retain=True)

    def on_disconnect(self,client,userdata,disconnect_flags,reason,properties):
        self.set_status(False,"disconnected · reconnecting")

    def on_message(self,client,userdata,m):
        if len(m.payload)>32768 or m.retain and not m.topic.endswith("/status"):
            log.warning("Dropped oversized or retained live message on %s",m.topic)
            return
        try:
            self.messages.put_nowait((m.topic,bytes(m.payload)))
        except Full:
            log.error("MQTT input queue full; dropping message on %s",m.topic)

    def publish(self,k,topic,body):
        if not self.connected:
            return False
        mid=self.client.publish(f"fleet/{k}/{topic}",json.dumps(body,allow_nan=False),qos=1,retain=False)
        return mid.rc==0

    def publish_command(self,k,data):
        self.published_commands+=1
        return self.publish(k,"command",data)

    def send_sim(self,k,topic,data):
        return self.sim_online and self.publish(k,topic,data)

    def drain(self,s,now):
        if self.connected and now-self.last_beacon>=2:
            self.publish('backend','status',{'online':True,'timestamp':utc(now)})
            self.last_beacon=now
        for _ in range(1000):
            try:
                topic,raw=self.messages.get_nowait()
            except Empty:
                break
            try:
                _,k,kind=topic.split("/")
                if k=="backend":
                    continue
                s.row(k)
                if not s.enabled(k):
                    continue
                data=json.loads(raw)
                if data.get("node_id")!=k:
                    raise ValueError("Topic identity mismatch")
                if kind=="telemetry":
                    s.ingest(data,now,k)
                elif kind=="command_ack":
                    with s.db.tx():
                        s.commands.accept(data,k,now)
                elif kind=="command" and self.simulate and k in s.sims:
                    sim=s.sims[k]
                    if sim.running and not sim.network_lost:
                        if data.get("action")=="SET_LOAD_LIMIT":
                            ack=sim.apply_load(LoadCommand.model_validate(data),now)
                        else:
                            ack=sim.apply(FanCommand.model_validate(data),now)
                        self.send_sim(k,"command_ack",ack)
                        s.save_plant(k)
                elif kind=="status":
                    status=Status.model_validate(data)
                    if not status.online:
                        s.disconnected.add(k)
                    elif status.timestamp and abs(now-status.timestamp.timestamp())<s.policies[k].stale_s:
                        s.db.execute("UPDATE nodes SET heartbeat=? WHERE id=?",(now,k))
                elif kind=="event":
                    if data.get("schema_version")!="1.0" or not isinstance(data.get("message"),str):
                        raise ValueError("Invalid event payload")
                    s.db.event(now,"DEVICE_EVENT",{"message":data["message"][:400]},k)
            except Exception as e:
                log.warning("Rejected MQTT message on %s: %s",topic,e)
                s.db.event(now,"MESSAGE_REJECTED",{"topic":topic,"reason":str(e)[:360]},
                           k if k in s.defs else None)

    def purge_sim(self,s,k):
        """Drop queued messages that belong to a simulated node (used by Reset Simulation). Hardware is never touched."""
        kept=[]
        while True:
            try:
                topic,raw=self.messages.get_nowait()
            except Empty:
                break
            parts=topic.split("/")
            if len(parts)==3 and parts[1]==k and k in s.sims:
                continue
            kept.append((topic,raw))
        for item in kept:
            try:
                self.messages.put_nowait(item)
            except Full:
                break
        return len(kept)

    def close(self):
        if self.connected:
            result=self.client.publish("fleet/backend/status",'{"online":false}',qos=1,retain=True)
            try:
                result.wait_for_publish(timeout=1)
            except RuntimeError:
                log.warning("Unable to send final backend status")
        self.client.disconnect()
        self.client.loop_stop()


def configured():
    host=os.getenv("FLEET_MQTT_HOST")
    if not host:
        return None
    return Bridge(host,os.getenv("FLEET_MQTT_USER"),os.getenv("FLEET_MQTT_PASSWORD"),
                  int(os.getenv("FLEET_MQTT_PORT","1883")),os.getenv("FLEET_MQTT_CA"),
                  os.getenv("FLEET_SIM_TRANSPORT","mqtt")!="local")
