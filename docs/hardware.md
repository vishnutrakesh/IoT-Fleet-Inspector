# ESP32 bench integration

The reference target is a dual-core ESP32 running Arduino-ESP32 2.x through PlatformIO `espressif32@6.10.0`. The node publishes version 1.0 physical telemetry into the same backend as Atlas, Vega and Orion. It accepts only targeted, expiring `SET_FAN_PWM` commands. The default profile leaves electrical outputs disabled. Commissioning requires the actual fan, driver, sensor models, ratings, pin assignments and calibrated limits.

## Reference parts and mapping

| Part | Reference selection | Firmware connection |
| --- | --- | --- |
| Controller | ESP32-DevKitC V4 with an ESP32-WROOM-32E module as an example classic ESP32 target | Confirm the fitted board and module before setting pins |
| Temperature and humidity | Adafruit SHT31-D breakout, product 2857 | Confirm SDA, SCL and the configured I²C address |
| Optional DC electrical measurements | Adafruit INA219 breakout, product 904 | Same I²C bus at a separate address. Measure the intended monitored DC load. Document which rail it measures |
| Fan candidate | Noctua NF-A8 PWM as an example four-wire bench fan | Choose the actual supply and interface from the fitted fan's data sheet. Confirm control polarity, PWM frequency, minimum effective duty and pulses per revolution |
| PWM driver and supply | Select after confirming the fan model, starting current and interface | PWM GPIO feeds the compatible signal interface. The rated external supply powers the fan |
| Optional tach input | Conditioned tach output of the fitted fan | Tach GPIO reads pulses. Use the board and fan documentation to confirm logic voltage and pull-up requirements |
| Optional airflow | A calibrated air-velocity sensor with a documented linear voltage transfer, or extend the driver for the selected sensor | A compatible conditioned ADC1 input on this classic ESP32. Set the valid millivolt interval, zero point and slope |
| Enclosure | Guarded low-voltage bench duct, visible intake and exhaust, accessible supply isolation | Place the thermal and humidity sensor in the monitored air path and document placement |

Manufacturer references cover board pin availability and the example components. Confirm the fitted items before wiring. [Espressif DevKitC](https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32/esp32-devkitc/index.html) · [SHT31-D](https://www.adafruit.com/product/2857) · [INA219](https://www.adafruit.com/product/904) · [NF-A8 PWM specifications](https://www.noctua.at/en/products/nf-a8-pwm/specifications)

### Wiring record

Fill in the right column before enabling the profile. Keep the fan power path separate from the signal pin. Use the chosen driver topology to determine reference grounds and signal conditioning. Fan motor current comes from the fan supply. Use low-voltage DC on the guarded bench.

| Signal path | Setting | Confirmed bench value |
| --- | --- | --- |
| ESP32 I²C SDA / SCL → sensor bus | `sda`, `scl`, `shtAddress`, optional `inaAddress` | Pending |
| ESP32 PWM → compatible interface → fan control | `pwm`, `pwmHz`, `pwmInverted` | Pending |
| Conditioned fan tach → ESP32 input | `tach`, `pulsesPerRev` | Pending or absent |
| Conditioned velocity sensor → ADC1 | `airAdc`, `airMinMv`, `airMaxMv`, `airZeroMv`, `airMetresPerSecondPerMv` | Pending or absent |
| Rated low-voltage supply → fan | Supply voltage, available current, fan running/starting current and fitted driver | Pending |
| Local fan envelope | `minDuty`, `fallbackDuty`, `maxDuty`, `criticalC`, `clearC` | Pending |

## Build and connect

1. Install PlatformIO. In the project root, run `python -m pip install platformio` if using the command line. In `firmware/esp32_node`, run `pio run`. The example configuration is suitable for a compile check.
2. Copy `include/bench.example.h` to `include/bench.h`. Enter the actual settings and credentials locally. Keep that file out of source control. Enable `commissioned` only after the pin map and physical fan envelope have been verified. Provide a reachable NTP server. Commands and live measurements require synchronized time.
3. In the project root, create a `broker/private` folder. Use interactive password prompts. Run `mosquitto_passwd -c broker/private/passwd inspector` for a **new** password file, then `mosquitto_passwd broker/private/passwd esp-01`. On an existing file omit `-c` when adding a user.
4. Start the backend with `FLEET_MQTT_HOST`, `FLEET_MQTT_PORT`, `FLEET_MQTT_USER=inspector` and the matching password. The supplied broker config listens on loopback for desktop simulation. For a real ESP32, configure a broker listener on the selected private bench interface with the supplied ACL and password file. Configure the broker certificate/key, matching CA on both clients, and matching hostname when using TLS. The firmware defaults to TLS. [Mosquitto listener, ACL and TLS configuration](https://mosquitto.org/man/mosquitto-conf-5.html)
5. Upload only to the identified bench board with `pio run --target upload --upload-port YOUR_PORT`. View startup diagnostics with `pio device monitor --port YOUR_PORT --baud 115200`. In the dashboard select **Settings → Mixed** to show the ESP32 alongside the three virtual nodes.
6. In node settings enter the **measured** fan maximum, feedback tolerance, limits, settling interval and enclosure temperature policy. Match the back-end envelope to the local safety policy. An absent optional channel is transmitted as null with an explicit unsupported flag. A failed installed channel is marked as a sensor fault. Cooling verification stays inconclusive when required RPM or airflow evidence is unavailable.

## Bench acceptance

| Check | Evidence to record |
| --- | --- |
| Boot before Wi-Fi | Observe the confirmed fallback PWM and independent measured rotation before Wi-Fi connects |
| Sensor response | Compare temperature and humidity with a reference at the same location. Check DC readings against a meter. Calibrate airflow if fitted |
| Fan response | For several bounded setpoints record commanded PWM, applied PWM, measured RPM and airflow after settling. Check whether the linear RPM approximation suits this fan |
| Command rejection | Use a controlled contract test to send an expired or wrong-node command. Verify the current duty stays within policy and capture the rejection |
| Manual/emergency interaction | Check that independent local thermal protection wins over a low manual setpoint. Use a controlled sensor fixture or approved bench procedure rather than heating installed electronics |
| Connectivity and sensor loss | Stop the backend or disconnect Wi-Fi. Confirm local protection continues. Disconnect the temperature sensor and observe the fallback. Capture the offline interval and reconnect |
| Acceptance evidence | Save a physical-source telemetry CSV, the related incident JSON and the matched command/ACK. Record models, calibration, supply ratings, pin map and observed outcomes |

The firmware includes a host-buildable safety-policy test. From `firmware/esp32_node`, a C++11 compiler can run `g++ -std=c++11 tests/policy_test.cpp -o test-policy` followed by `./test-policy`. This test covers emergency latching, manual restoration conditions, missing-temperature fallback, limits and command lifetime. It cannot establish the actual fan polarity, safe speed, sensor calibration or watchdog recovery on the fitted board.


## Load-limit output and device-side protection (added with the automation layer)

The firmware can drive an optional load limiter (MOSFET gate, dimmer or enable line that caps the controlled load) from a second LEDC channel. Set `loadPin`, `loadHz`, `minLoad`, `fallbackLoad`, `shutdownC` (above `criticalC`), `releaseC` (below `criticalC`) and, with an INA219, `currentCritA`. With `loadPin = -1` the node reports `load_supported=false` and only the fan is controlled.

Device-side rules (implemented in `include/policy.h`, host-tested by `tests/policy_test.cpp`, mirrored by `hal/device.py`):

- at or above `shutdownC` the load limit goes to 0 and **cannot be raised by any command** until the trip releases;
- at 1.3 × `currentCritA` the limit drops to `minLoad`;
- a trip is released only on a valid temperature at or below `releaseC` (and current back under critical). An unreadable sensor keeps the trip;
- with no valid temperature the limit is held at or below `fallbackLoad`;
- the device acknowledges `SET_LOAD_LIMIT` with the limit it actually applied (`applied_load_pct`), which the backend compares with what it asked for;
- a driven fan with no tach response for 6 s is reported on the `event` topic.

The firmware additions to `src/main.cpp` have **not** been compiled in the build environment (no Arduino toolchain). Build with `pio run` and bench-test with the load disconnected before connecting a real load.

## Hardware-in-the-loop without a board

`hal/` contains a device runtime and a bench plant behind the same driver interfaces a real port would implement, and `tests/test_hil.py` runs them against the real backend as a *physical* node (open temperature wire, out-of-range and frozen readings, seized rotor, communication loss, command validation, protection without any backend). It is a software stand-in: it demonstrates the logic and the integration path, not the behaviour of a particular enclosure.
