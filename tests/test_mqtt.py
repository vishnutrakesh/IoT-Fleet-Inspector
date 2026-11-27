"""Optional integration test against a real, authenticated Mosquitto process."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

import paho.mqtt.client as mqtt
from backend.config import ROOT,load_config
from backend.models import FanCommand
from backend.operations import set_fleet
from backend.service import Service
from backend.storage import Store,utc
from backend.transport import Bridge

BROKER=os.getenv("MOSQUITTO_BIN") or shutil.which("mosquitto")
PASSWD=os.getenv("MOSQUITTO_PASSWD_BIN") or shutil.which("mosquitto_passwd")

@unittest.skipUnless(BROKER and PASSWD,"Install Mosquitto and mosquitto_passwd for the broker integration test")
class BrokerTest(unittest.TestCase):
    def test_authenticated_wire_and_broker_loss(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            password=secrets.token_urlsafe(20)
            passwd=directory/"passwd"
            # Only short-lived test credentials. The setup instructions use interactive password prompts.
            for user in ["inspector","esp-01"]:
                cmd=[PASSWD,"-b"]+([] if passwd.exists() else ["-c"])+[str(passwd),user,password]
                subprocess.run(cmd,check=True,stdout=subprocess.DEVNULL)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port=sock.getsockname()[1]
            conf=directory/"mosquitto.conf"
            conf.write_text(f"listener {port} 127.0.0.1\nallow_anonymous false\npassword_file {passwd}\nacl_file {ROOT/'broker/acl'}\n")
            proc=subprocess.Popen([BROKER,"-c",str(conf)],stderr=subprocess.DEVNULL)
            try:
                for _ in range(50):
                    try:
                        with socket.create_connection(("127.0.0.1",port),timeout=.2):
                            break
                    except OSError:
                        time.sleep(.05)
                c=load_config()
                db=Store(":memory:",c)
                s=Service(db,c)
                bridge=s.bridge=Bridge("127.0.0.1","inspector",password,port)
                device=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id="contract-test-bench")
                device.username_pw_set("esp-01",password)
                ready=threading.Event()
                delivered=[]
                def connected(client,_,flags,reason,props):
                    client.subscribe("fleet/esp-01/command",qos=1)
                device.on_connect=connected
                device.on_subscribe=lambda *_:ready.set()
                def command(client,_,message):
                    cmd=FanCommand.model_validate_json(message.payload)
                    delivered.append(cmd)
                    ack=dict(schema_version="1.0",node_id="esp-01",command_id=str(cmd.command_id),accepted=True,
                             applied_pwm_pct=cmd.target_pwm_pct,fan_rpm=1575,timestamp=utc(time.time()),reason="contract test peer")
                    client.publish("fleet/esp-01/command_ack",json.dumps(ack),qos=1)
                device.on_message=command
                device.connect("127.0.0.1",port)
                device.loop_start()
                try:
                    self.assertTrue(ready.wait(4))
                    deadline=time.monotonic()+5
                    while not bridge.connected and time.monotonic()<deadline:
                        time.sleep(.02)
                    self.assertTrue(bridge.sim_online)
                    set_fleet(s,s.fleet.model_copy(update={"operating_mode":"mixed"}),True)
                    n=s.sims["sim-01"]
                    # A test peer supplies physical-schema telemetry; no bench measurement is claimed.
                    msg=n.step(.1,time.time())|{"node_id":"esp-01","source":"physical","boot_id":"contract-test"}
                    device.publish("fleet/esp-01/telemetry",json.dumps(msg),qos=1).wait_for_publish(timeout=2)
                    def until(fn,timeout=4):
                        end=time.monotonic()+timeout
                        while time.monotonic()<end:
                            s.tick(time.time(),.1)
                            if fn():
                                return True
                            time.sleep(.08)
                        return False
                    self.assertTrue(until(lambda:s.detail("esp-01")["latest"] and s.detail("sim-01")["latest"]))
                    result=s.set_mode("esp-01","MANUAL",True)
                    key=result["command_id"]
                    self.assertTrue(until(lambda:db.one("SELECT status FROM commands WHERE id=?",(key,))["status"]=="acknowledged"))
                    self.assertTrue(delivered)
                    # Route a simulated manual command and its ACK through the broker as well.
                    result=s.set_mode("sim-01","MANUAL",True)
                    self.assertTrue(until(lambda:db.one("SELECT status FROM commands WHERE id=?",(result["command_id"],))["status"]=="acknowledged"))
                    seq=s.detail("sim-01")["latest"]["sequence"]
                    proc.terminate()
                    proc.wait(timeout=4)
                    self.assertTrue(until(lambda:not bridge.connected and s.detail("sim-01")["latest"]["sequence"]>seq))
                    self.assertEqual(s.detail("esp-01")["source"],"physical")
                finally:
                    device.disconnect()
                    device.loop_stop()
                    s.shutdown()
                    db.close()
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=4)
