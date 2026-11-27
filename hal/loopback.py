"""In-process transport between DeviceRuntime instances and the backend Service (stands in for MQTT).

It implements the part of the transport interface the Service uses (`publish_command`, `drain`, ...), so the backend
code path is the *physical-node* path: commands leave through the bridge, acknowledgements come back through it.
"""
from collections import deque


class DeviceLink:
    def __init__(self, bridge, node):
        self.bridge, self.node = bridge, node
        self.inbox, self.up, self.last_rx = deque(), True, None

    def poll_command(self):
        return self.inbox.popleft() if self.inbox else None

    def send_ack(self, ack):
        if self.up:
            self.bridge.acks.append((self.node, ack))

    def send_telemetry(self, msg):
        if self.up:
            self.bridge.telemetry.append((self.node, msg))
            return True
        return False

    def connected(self):
        return self.up


class LoopbackBridge:
    sim_online = False
    connected = True
    status = "loopback"

    def __init__(self):
        self.devices, self.telemetry, self.acks = {}, deque(), deque()
        self.published_commands = 0
        self.sent = []

    def attach(self, runtime_factory, node):
        link = DeviceLink(self, node)
        self.devices[node] = (runtime_factory(link), link)
        return self.devices[node]

    # --- Service transport interface
    def publish_command(self, k, data):
        self.published_commands += 1
        self.sent.append((k, data))
        dev = self.devices.get(k)
        if dev and dev[1].up:
            dev[1].inbox.append(data)
        return True

    def send_sim(self, *a):
        return False

    def purge_sim(self, s, k):
        return 0

    def close(self):
        pass

    def drain(self, s, now):
        for k, (rt, link) in self.devices.items():
            if s.enabled(k):
                if link.up:
                    link.last_rx = now                   # the backend beacon, as the real bridge publishes every 2 s
                rt.tick(now)                             # the device keeps running whether or not the link is up
        while self.telemetry:
            k, msg = self.telemetry.popleft()
            try:
                s.ingest(msg, now, k)
            except Exception:
                pass
        while self.acks:
            k, ack = self.acks.popleft()
            with s.db.tx():
                s.commands.accept(ack, k, now)
        for k, (rt, link) in self.devices.items():
            for e in rt.events:
                s.db.event(now, "DEVICE_EVENT", {"message": e}, k)
