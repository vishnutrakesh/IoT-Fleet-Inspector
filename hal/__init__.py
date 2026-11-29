"""Hardware abstraction layer.

The backend and the supervisor never talk to pins, ADCs or radios. They see only the wire contract
(telemetry in, commands out). Everything below the wire - sensor drivers, the fan and load drivers, the
link, and the device-side protection loop - sits behind the small interfaces in `hal.interfaces`, so the same
device logic runs on a bench rig, in tests, or (ported 1:1) in `firmware/esp32_node`.
"""
