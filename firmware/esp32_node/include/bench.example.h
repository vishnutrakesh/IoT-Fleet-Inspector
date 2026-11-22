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
constexpr float airZeroMv = 0, airMetresPerSecondPerMv = 0;
constexpr int airMinMv = 0, airMaxMv = 0; // Valid range after level conditioning.
constexpr int minDuty = -1, maxDuty = -1, fallbackDuty = -1;
constexpr float criticalC = 0, clearC = 0; // Must be confirmed for this enclosure.
constexpr unsigned sampleMs = 1500, backendTimeoutMs = 9000;
}
