#pragma once
// Copy to bench.h. No GPIO is driven until the board-specific settings pass validation.
// These names describe interfaces, not pin assignments or bench-tested limits.
namespace bench {
constexpr bool commissioned = false;
constexpr char node[] = "esp-01";
constexpr char ssid[] = "";
constexpr char wifiPassword[] = "";
constexpr char broker[] = "";
constexpr int port = 8883;
constexpr char mqttPassword[] = "";       // MQTT username must match node.
constexpr bool tls = true;
constexpr char ca[] = "";                 // PEM root CA when using TLS.
constexpr char ntp[] = "pool.ntp.org";    // Or your reachable local NTP service.
constexpr int sda = -1, scl = -1, pwm = -1, tach = -1, airAdc = -1;
constexpr int shtAddress = 0x44;
constexpr bool hasIna = false;
constexpr int inaAddress = 0x40;
constexpr int pwmHz = 0;                 // From the fan/driver datasheet.
constexpr bool pwmInverted = false;       // Include any inversion in the drive interface.
constexpr int pulsesPerRev = 0;           // Required when tach is fitted.
constexpr float ratedRpm = 0;             // Fan rated speed; the device reports a driven fan that does not spin (needs tach).
constexpr float airZeroMv = 0, airMetresPerSecondPerMv = 0;
constexpr int airMinMv = 0, airMaxMv = 0; // Valid range after level conditioning.
constexpr int minDuty = -1, maxDuty = -1, fallbackDuty = -1;
constexpr float criticalC = 0, clearC = 0; // Must be confirmed for this enclosure.
// Optional load-limit output (dimmer / MOSFET gate / enable line that caps the controlled load). Leave loadPin=-1 if not fitted.
constexpr int loadPin = -1;
constexpr int loadHz = 0;                 // From the load driver datasheet.
constexpr bool loadInverted = false;
constexpr int minLoad = -1, fallbackLoad = -1;   // Lowest limit under over-current / limit without a temperature reading.
constexpr float shutdownC = 0, releaseC = 0;     // Load trip above shutdownC (> criticalC); released at or below releaseC.
constexpr float currentCritA = 0;                // Over-current trip at 1.3 x this value. Needs hasIna.
constexpr unsigned sampleMs = 1500, backendTimeoutMs = 9000;
}
