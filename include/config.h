#pragma once

#include <cstddef>
#include <cstdint>

namespace gridguard {
namespace cfg {

// Firmware & Identity
inline constexpr const char* kFirmwareVersion = "1.0.0";
inline constexpr const char* kSchemaVersion = "1.0";
inline constexpr const char* kSourceName = "esp32";

#ifndef GRIDGUARD_SITE
#define GRIDGUARD_SITE "lab1"
#endif

#ifndef GRIDGUARD_NODE
#define GRIDGUARD_NODE "esp32-01"
#endif

inline constexpr const char* kSite = GRIDGUARD_SITE;
inline constexpr const char* kNode = GRIDGUARD_NODE;

// Primary Wi-Fi & Hotspot Fallback Credentials
#ifndef WIFI_PRIMARY_SSID
#define WIFI_PRIMARY_SSID "GridGuard-Lab"
#endif

#ifndef WIFI_PRIMARY_PASS
#define WIFI_PRIMARY_PASS "gridguard-lab-pass"
#endif

#ifndef WIFI_FALLBACK_SSID
#define WIFI_FALLBACK_SSID "GridGuard-Hotspot"
#define WIFI_FALLBACK_PASS "gridguard-hotspot-pass"
#elif !defined(WIFI_FALLBACK_PASS)
#define WIFI_FALLBACK_PASS "gridguard-hotspot-pass"
#endif

inline constexpr const char* kWifiPrimarySsid = WIFI_PRIMARY_SSID;
inline constexpr const char* kWifiPrimaryPass = WIFI_PRIMARY_PASS;
inline constexpr const char* kWifiFallbackSsid = WIFI_FALLBACK_SSID;
inline constexpr const char* kWifiFallbackPass = WIFI_FALLBACK_PASS;

inline constexpr uint32_t kWifiConnectTimeoutMs = 10000U;
inline constexpr uint32_t kWifiOfflineBackoffMs = 15000U;

// MQTT Broker & Topics
#ifndef MQTT_BROKER_HOST
#define MQTT_BROKER_HOST "192.168.1.100"
#endif

#ifndef MQTT_BROKER_PORT
#define MQTT_BROKER_PORT 1883
#endif

#ifndef MQTT_USERNAME
#define MQTT_USERNAME ""
#endif

#ifndef MQTT_PASSWORD
#define MQTT_PASSWORD ""
#endif

inline constexpr const char* kMqttBrokerHost = MQTT_BROKER_HOST;
inline constexpr uint16_t kMqttBrokerPort = static_cast<uint16_t>(MQTT_BROKER_PORT);
inline constexpr const char* kMqttUsername = MQTT_USERNAME;
inline constexpr const char* kMqttPassword = MQTT_PASSWORD;
inline constexpr uint16_t kMqttBufferSize = 2048U;
inline constexpr uint16_t kMqttKeepAliveSec = 10U;
inline constexpr uint16_t kMqttSocketTimeoutSec = 1U;
inline constexpr int32_t kMqttTcpConnectTimeoutMs = 500;
inline constexpr uint32_t kMqttReconnectIntervalMs = 5000U;

inline constexpr const char* kTopicTelemetry = "gridguard/" GRIDGUARD_SITE "/" GRIDGUARD_NODE "/telemetry";
inline constexpr const char* kTopicAck       = "gridguard/" GRIDGUARD_SITE "/" GRIDGUARD_NODE "/ack";
inline constexpr const char* kTopicStatus    = "gridguard/" GRIDGUARD_SITE "/" GRIDGUARD_NODE "/status";
inline constexpr const char* kTopicCmd       = "gridguard/" GRIDGUARD_SITE "/" GRIDGUARD_NODE "/cmd";

// SNTP Time Synchronization
inline constexpr const char* kNtpServer1 = "pool.ntp.org";
inline constexpr const char* kNtpServer2 = "time.nist.gov";
inline constexpr int64_t kMinValidEpochSec = 1700000000LL;

// Hardware Pinout & Bus Configuration
inline constexpr uint8_t kI2cSdaPin = 21U;
inline constexpr uint8_t kI2cSclPin = 22U;
inline constexpr uint32_t kI2cClockHz = 400000U;
inline constexpr uint16_t kI2cTimeoutMs = 20U;
inline constexpr uint8_t kOneWirePin = 4U;

inline constexpr size_t kNumLoads = 4U;
inline constexpr uint8_t kRelayPins[kNumLoads] = {25U, 26U, 27U, 33U};

#ifndef RELAY_ACTIVE_LOW
#define RELAY_ACTIVE_LOW 1
#endif
inline constexpr bool kRelayActiveLow = (RELAY_ACTIVE_LOW != 0);

inline constexpr uint8_t kIna219Addrs[kNumLoads] = {0x40U, 0x41U, 0x44U, 0x45U};

// Shunt scaling: 1.0f for stock 0.1 ohm shunt (up to 3.2 A); set 2.0f when
// fitted with a 0.05 ohm shunt for load_2 (4.0 A) and load_3 (3.5 A).
#ifndef INA219_SCALE_LOAD_1
#define INA219_SCALE_LOAD_1 1.0f
#endif
#ifndef INA219_SCALE_LOAD_2
#define INA219_SCALE_LOAD_2 1.0f
#endif
#ifndef INA219_SCALE_LOAD_3
#define INA219_SCALE_LOAD_3 1.0f
#endif
#ifndef INA219_SCALE_LOAD_4
#define INA219_SCALE_LOAD_4 1.0f
#endif

inline constexpr float kIna219CurrentScale[kNumLoads] = {
    INA219_SCALE_LOAD_1,
    INA219_SCALE_LOAD_2,
    INA219_SCALE_LOAD_3,
    INA219_SCALE_LOAD_4,
};

inline constexpr uint8_t kMpu6050Addr = 0x68U;

// Sampling & Telemetry Timing
inline constexpr uint16_t kVibSampleRateHz = 800U;
inline constexpr uint16_t kVibFftSamples = 256U;
inline constexpr uint32_t kVibSamplePeriodUs = 1000000UL / kVibSampleRateHz;
inline constexpr uint32_t kTelemetryIntervalMs = 1000U;
inline constexpr uint32_t kTempConversionWaitMs = 750U;
inline constexpr float kGravityMs2 = 9.80665f;

// Canonical Load Definitions
inline constexpr const char* kLoadIds[kNumLoads] = {
    "load_1", "load_2", "load_3", "load_4"
};
inline constexpr const char* kLoadNames[kNumLoads] = {
    "Cooling Fan", "Primary Motor", "Aux Heater", "Workshop Lamp"
};
inline constexpr uint8_t kLoadPriorities[kNumLoads] = {1U, 2U, 3U, 4U};
inline constexpr float kLoadMaxCurrentA[kNumLoads] = {2.5f, 4.0f, 3.5f, 2.0f};
inline constexpr bool kLoadCritical[kNumLoads] = {true, false, false, false};
inline constexpr bool kLoadSheddable[kNumLoads] = {false, true, true, true};

// Local Autonomous Hard Safety Thresholds
inline constexpr float kOverCurrentMultiplier = 1.15f;
inline constexpr float kTotalOverCurrentA = 10.0f;
inline constexpr float kOverTempC = 75.0f;
inline constexpr float kTempHysteresisC = 5.0f;
inline constexpr uint32_t kCommLossTimeoutMs = 30000U;

// RAM Telemetry Ring Buffer
inline constexpr size_t kRingBufferCapacity = 150U;
inline constexpr size_t kRingBufferFlushPerLoop = 4U;

}  // namespace cfg
}  // namespace gridguard
