#include <Arduino.h>
#include <Adafruit_INA219.h>
#include <Adafruit_MPU6050.h>
#include <Adafruit_Sensor.h>
#include <ArduinoJson.h>
#include <DallasTemperature.h>
#include <OneWire.h>
#include <PubSubClient.h>
#include <WiFi.h>
#include <Wire.h>
#include <arduinoFFT.h>

#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <sys/time.h>

#include "calibration.h"
#include "config.h"
#include "ring_buffer.h"
#include "safety.h"

namespace {

using namespace gridguard;

enum class WifiState : uint8_t {
  TryPrimary = 0,
  TryFallback,
  OfflineWait,
  Connected
};

Adafruit_INA219 g_ina0(cfg::kIna219Addrs[0]);
Adafruit_INA219 g_ina1(cfg::kIna219Addrs[1]);
Adafruit_INA219 g_ina2(cfg::kIna219Addrs[2]);
Adafruit_INA219 g_ina3(cfg::kIna219Addrs[3]);
Adafruit_INA219* g_ina_ptrs[cfg::kNumLoads] = {&g_ina0, &g_ina1, &g_ina2, &g_ina3};

Adafruit_MPU6050 g_mpu;
OneWire g_one_wire(cfg::kOneWirePin);
DallasTemperature g_temp_sensors(&g_one_wire);

WiFiClient g_wifi_client;
PubSubClient g_mqtt(g_wifi_client);

SafetyEngine g_safety;
CommandValidator g_cmd_validator;
RingBuffer<TelemetrySnapshot, cfg::kRingBufferCapacity> g_ring_buffer;
CalibrationResult g_cal;
SensorReadingInput g_latest_sensors;

double g_fft_real[cfg::kVibFftSamples];
double g_fft_imag[cfg::kVibFftSamples];
float g_vib_x[cfg::kVibFftSamples];
float g_vib_y[cfg::kVibFftSamples];
float g_vib_z[cfg::kVibFftSamples];
ArduinoFFT<double> g_fft(g_fft_real,
                         g_fft_imag,
                         cfg::kVibFftSamples,
                         static_cast<double>(cfg::kVibSampleRateHz));

WifiState g_wifi_state = WifiState::TryPrimary;
uint32_t g_wifi_state_since_ms = 0U;
bool g_sntp_started = false;
uint32_t g_last_mqtt_attempt_ms = 0U;
uint32_t g_last_telemetry_ms = 0U;
uint32_t g_last_safety_eval_ms = 0U;
uint32_t g_last_temp_req_ms = 0U;
float g_last_temp_c = 25.0f;
bool g_last_temp_valid = false;
uint32_t g_seq = 0U;

void writeRelayPin(uint8_t pin, bool on) {
  const uint8_t level = cfg::kRelayActiveLow ? (on ? LOW : HIGH) : (on ? HIGH : LOW);
  digitalWrite(pin, level);
}

void forceAllRelaysOff() {
  for (size_t i = 0; i < cfg::kNumLoads; ++i) {
    writeRelayPin(cfg::kRelayPins[i], false);
  }
}

void initRelayPinsSafe() {
  for (size_t i = 0; i < cfg::kNumLoads; ++i) {
    writeRelayPin(cfg::kRelayPins[i], false);
    pinMode(cfg::kRelayPins[i], OUTPUT);
    writeRelayPin(cfg::kRelayPins[i], false);
  }
}

void applyRelayStates(const SafetyState& state) {
  for (size_t i = 0; i < cfg::kNumLoads; ++i) {
    writeRelayPin(cfg::kRelayPins[i], state.relay_on[i]);
  }
}

void evaluateSafetyAndApplyRelays(uint32_t now_ms) {
  g_last_safety_eval_ms = now_ms;
  g_latest_sensors.broker_connected = g_mqtt.connected();
  g_latest_sensors.now_ms = now_ms;
  const SafetyState& st = g_safety.evaluate(g_latest_sensors);
  applyRelayStates(st);
}

void getCurrentTimeInfo(int64_t& out_epoch_ms,
                        bool& out_clock_synced,
                        char* out_iso,
                        size_t iso_len) {
  struct timeval tv {};
  gettimeofday(&tv, nullptr);

  out_clock_synced = (tv.tv_sec >= cfg::kMinValidEpochSec);
  out_epoch_ms = static_cast<int64_t>(tv.tv_sec) * 1000LL +
                 static_cast<int64_t>(tv.tv_usec / 1000L);

  if (out_iso != nullptr && iso_len >= 25U) {
    time_t sec = tv.tv_sec;
    struct tm tm_utc {};
    gmtime_r(&sec, &tm_utc);
    const unsigned yr = static_cast<unsigned>(tm_utc.tm_year + 1900) % 10000U;
    const unsigned mo = static_cast<unsigned>(tm_utc.tm_mon + 1) % 100U;
    const unsigned dy = static_cast<unsigned>(tm_utc.tm_mday) % 100U;
    const unsigned hr = static_cast<unsigned>(tm_utc.tm_hour) % 100U;
    const unsigned mn = static_cast<unsigned>(tm_utc.tm_min) % 100U;
    const unsigned sc = static_cast<unsigned>(tm_utc.tm_sec) % 100U;
    const unsigned ms = static_cast<unsigned>(tv.tv_usec / 1000L) % 1000U;
    std::snprintf(out_iso, iso_len, "%04u-%02u-%02uT%02u:%02u:%02u.%03uZ",
                  yr, mo, dy, hr, mn, sc, ms);
  }
}

bool i2cDeviceAlive(uint8_t addr) {
  Wire.beginTransmission(addr);
  return (Wire.endTransmission() == 0);
}

void publishAck(const char* cmd_id,
                AckStatus status,
                const char* detail,
                int64_t now_epoch_ms,
                const char* ts_iso) {
  if (!g_mqtt.connected()) {
    return;
  }

  JsonDocument doc;
  doc["cmd_id"] = (cmd_id != nullptr) ? cmd_id : "";
  doc["node"] = cfg::kNode;
  doc["ts"] = ts_iso;
  doc["epoch_ms"] = now_epoch_ms;
  doc["status"] = ack_status_to_str(status);

  JsonObject relays = doc["relay_states"].to<JsonObject>();
  const SafetyState& st = g_safety.state();
  for (size_t i = 0; i < cfg::kNumLoads; ++i) {
    relays[cfg::kLoadIds[i]] = st.relay_on[i];
  }
  doc["detail"] = (detail != nullptr) ? detail : "";

  char payload[512];
  const size_t n = serializeJson(doc, payload, sizeof(payload));
  if (n > 0U && n < sizeof(payload) && !doc.overflowed()) {
    g_mqtt.publish(cfg::kTopicAck, payload);
  }
}

void onMqttMessage(char* topic, uint8_t* payload, unsigned int length) {
  if (topic == nullptr || std::strcmp(topic, cfg::kTopicCmd) != 0) {
    return;
  }

  const uint32_t now_ms = millis();
  g_safety.record_broker_contact(now_ms);

  int64_t now_epoch_ms = 0;
  bool clock_synced = false;
  char ts_iso[28]{};
  getCurrentTimeInfo(now_epoch_ms, clock_synced, ts_iso, sizeof(ts_iso));

  JsonDocument doc;
  const DeserializationError err = deserializeJson(doc, payload, length);
  if (err) {
    publishAck("", AckStatus::RejectedInvalid, "malformed json payload", now_epoch_ms, ts_iso);
    return;
  }

  CommandInput cmd{};
  cmd.rx_uptime_ms = now_ms;
  cmd.now_uptime_ms = now_ms;
  cmd.now_epoch_ms = now_epoch_ms;
  cmd.clock_synced = clock_synced;

  if (!doc["cmd_id"].isNull() && doc["cmd_id"].is<const char*>()) {
    std::snprintf(cmd.cmd_id, sizeof(cmd.cmd_id), "%s", doc["cmd_id"].as<const char*>());
  }

  if (!doc["action"].isNull() && doc["action"].is<const char*>()) {
    cmd.action = parse_command_action(doc["action"].as<const char*>());
  }

  if (!doc["target_load_id"].isNull() && doc["target_load_id"].is<const char*>()) {
    std::snprintf(cmd.target_load_id, sizeof(cmd.target_load_id), "%s",
                  doc["target_load_id"].as<const char*>());
    cmd.has_target_load_id = true;
  }

  if (!doc["epoch_ms"].isNull()) {
    if (!doc["epoch_ms"].is<int64_t>()) {
      publishAck(cmd.cmd_id, AckStatus::RejectedInvalid, "invalid epoch_ms type", now_epoch_ms,
                 ts_iso);
      return;
    }
    cmd.epoch_ms = doc["epoch_ms"].as<int64_t>();
    cmd.has_epoch_ms = true;
  }
  if (!doc["expires_at_ms"].isNull()) {
    if (!doc["expires_at_ms"].is<int64_t>()) {
      publishAck(cmd.cmd_id, AckStatus::RejectedInvalid, "invalid expires_at_ms type",
                 now_epoch_ms, ts_iso);
      return;
    }
    cmd.expires_at_ms = doc["expires_at_ms"].as<int64_t>();
    cmd.has_expires_at_ms = true;
  }
  if (!doc["ttl_ms"].isNull()) {
    if (!doc["ttl_ms"].is<int64_t>()) {
      publishAck(cmd.cmd_id, AckStatus::RejectedInvalid, "invalid ttl_ms type", now_epoch_ms,
                 ts_iso);
      return;
    }
    cmd.ttl_ms = doc["ttl_ms"].as<int64_t>();
    cmd.has_ttl_ms = true;
  }

  const CommandResult res = g_safety.apply_command(cmd, g_cmd_validator);
  applyRelayStates(g_safety.state());
  publishAck(cmd.cmd_id, res.status, res.detail, now_epoch_ms, ts_iso);
}

void beginWifiConnect(const char* ssid, const char* pass, WifiState next_state, uint32_t now_ms) {
  WiFi.disconnect(false, false);
  WiFi.begin(ssid, pass);
  g_wifi_state = next_state;
  g_wifi_state_since_ms = now_ms;
}

void stepWifiStateMachine(uint32_t now_ms) {
  if (WiFi.status() == WL_CONNECTED) {
    if (g_wifi_state != WifiState::Connected) {
      g_wifi_state = WifiState::Connected;
      g_wifi_state_since_ms = now_ms;
      if (!g_sntp_started) {
        configTime(0, 0, cfg::kNtpServer1, cfg::kNtpServer2);
        g_sntp_started = true;
      }
    }
    return;
  }

  if (g_wifi_state == WifiState::Connected) {
    beginWifiConnect(cfg::kWifiPrimarySsid, cfg::kWifiPrimaryPass, WifiState::TryPrimary, now_ms);
    return;
  }

  const uint32_t elapsed = now_ms - g_wifi_state_since_ms;
  switch (g_wifi_state) {
    case WifiState::TryPrimary:
      if (elapsed >= cfg::kWifiConnectTimeoutMs) {
        beginWifiConnect(cfg::kWifiFallbackSsid, cfg::kWifiFallbackPass, WifiState::TryFallback,
                         now_ms);
      }
      break;

    case WifiState::TryFallback:
      if (elapsed >= cfg::kWifiConnectTimeoutMs) {
        WiFi.disconnect(false, false);
        g_wifi_state = WifiState::OfflineWait;
        g_wifi_state_since_ms = now_ms;
      }
      break;

    case WifiState::OfflineWait:
      if (elapsed >= cfg::kWifiOfflineBackoffMs) {
        beginWifiConnect(cfg::kWifiPrimarySsid, cfg::kWifiPrimaryPass, WifiState::TryPrimary,
                         now_ms);
      }
      break;

    case WifiState::Connected:
      break;
  }
}

void stepMqttConnection(uint32_t now_ms) {
  if (WiFi.status() != WL_CONNECTED) {
    return;
  }
  if (g_mqtt.connected()) {
    g_safety.record_broker_contact(now_ms);
    return;
  }
  if ((now_ms - g_last_mqtt_attempt_ms) < cfg::kMqttReconnectIntervalMs) {
    return;
  }
  g_last_mqtt_attempt_ms = now_ms;

  // Enforce local safety before and after network connect attempts so safety is never starved.
  evaluateSafetyAndApplyRelays(millis());

  if (!g_wifi_client.connected()) {
    g_wifi_client.stop();
    if (g_wifi_client.connect(cfg::kMqttBrokerHost, cfg::kMqttBrokerPort,
                              cfg::kMqttTcpConnectTimeoutMs) != 1) {
      g_wifi_client.stop();
      evaluateSafetyAndApplyRelays(millis());
      return;
    }
    g_wifi_client.setTimeout(cfg::kMqttSocketTimeoutSec);
  }

  char lwt_payload[96];
  std::snprintf(lwt_payload, sizeof(lwt_payload),
                "{\"node\":\"%s\",\"status\":\"offline\",\"ts\":0}", cfg::kNode);

  char client_id[48];
  std::snprintf(client_id, sizeof(client_id), "gridguard-%s-%s", cfg::kSite, cfg::kNode);

  bool connected = false;
  if (cfg::kMqttUsername[0] != '\0') {
    connected = g_mqtt.connect(client_id, cfg::kMqttUsername, cfg::kMqttPassword,
                               cfg::kTopicStatus, 1, true, lwt_payload, true);
  } else {
    connected = g_mqtt.connect(client_id, cfg::kTopicStatus, 1, true, lwt_payload);
  }
  if (!connected) {
    g_wifi_client.stop();
  }

  evaluateSafetyAndApplyRelays(millis());

  if (connected) {
    g_safety.record_broker_contact(millis());
    char online_payload[128];
    std::snprintf(online_payload, sizeof(online_payload),
                  "{\"node\":\"%s\",\"status\":\"online\",\"firmware_version\":\"%s\"}",
                  cfg::kNode, cfg::kFirmwareVersion);
    g_mqtt.publish(cfg::kTopicStatus, online_payload, true);
    g_mqtt.subscribe(cfg::kTopicCmd, 1);
  }
}

void sampleVibration(float& out_rms_g,
                     float& out_peak_g,
                     float& out_dom_freq_hz,
                     bool& out_valid) {
  out_rms_g = 0.0f;
  out_peak_g = 0.0f;
  out_dom_freq_hz = 0.0f;
  out_valid = false;

  if (!g_cal.mpu_present || !i2cDeviceAlive(cfg::kMpu6050Addr)) {
    return;
  }

  double sum_sq_mag = 0.0;
  float peak_mag = 0.0f;
  RunningStats sx;
  RunningStats sy;
  RunningStats sz;

  uint32_t next_us = micros() + cfg::kVibSamplePeriodUs;
  uint16_t valid_samples = 0U;

  for (uint16_t i = 0; i < cfg::kVibFftSamples; ++i) {
    sensors_event_t a;
    sensors_event_t g;
    sensors_event_t temp;

    float dx = 0.0f;
    float dy = 0.0f;
    float dz = 0.0f;
    if (g_mpu.getEvent(&a, &g, &temp)) {
      dx = (a.acceleration.x / cfg::kGravityMs2) - g_cal.accel_bias_g[0];
      dy = (a.acceleration.y / cfg::kGravityMs2) - g_cal.accel_bias_g[1];
      dz = (a.acceleration.z / cfg::kGravityMs2) - g_cal.accel_bias_g[2];
      ++valid_samples;
    }

    g_vib_x[i] = dx;
    g_vib_y[i] = dy;
    g_vib_z[i] = dz;
    sx.push(dx);
    sy.push(dy);
    sz.push(dz);

    const float mag = std::sqrt(dx * dx + dy * dy + dz * dz);
    sum_sq_mag += static_cast<double>(mag) * static_cast<double>(mag);
    if (mag > peak_mag) {
      peak_mag = mag;
    }

    if ((i % 64U) == 63U) {
      evaluateSafetyAndApplyRelays(millis());
    }

    const uint32_t now_us = micros();
    if (static_cast<int32_t>(now_us - next_us) >
        static_cast<int32_t>(cfg::kVibSamplePeriodUs * 4U)) {
      next_us = now_us + cfg::kVibSamplePeriodUs;
    }
    while (static_cast<int32_t>(micros() - next_us) < 0) {
      const int32_t rem = static_cast<int32_t>(next_us - micros());
      if (rem > 60) {
        delayMicroseconds(50);
      }
    }
    next_us += cfg::kVibSamplePeriodUs;
  }

  if (valid_samples < (cfg::kVibFftSamples / 2U)) {
    return;
  }

  const float vx = sx.variance();
  const float vy = sy.variance();
  const float vz = sz.variance();
  const float* fft_axis = g_vib_z;
  if (vx >= vy && vx >= vz) {
    fft_axis = g_vib_x;
  } else if (vy >= vx && vy >= vz) {
    fft_axis = g_vib_y;
  }

  for (uint16_t i = 0; i < cfg::kVibFftSamples; ++i) {
    g_fft_real[i] = static_cast<double>(fft_axis[i]);
    g_fft_imag[i] = 0.0;
  }

  g_fft.dcRemoval();
  g_fft.windowing(FFTWindow::Hann, FFTDirection::Forward);
  g_fft.compute(FFTDirection::Forward);
  g_fft.complexToMagnitude();

  double max_mag = 0.0;
  const uint16_t half_bins = cfg::kVibFftSamples / 2U;
  for (uint16_t bin = 1U; bin < half_bins; ++bin) {
    if (g_fft_real[bin] > max_mag) {
      max_mag = g_fft_real[bin];
    }
  }

  out_rms_g = static_cast<float>(std::sqrt(sum_sq_mag / static_cast<double>(valid_samples)));
  out_peak_g = peak_mag;
  if (max_mag < 1e-3) {
    out_dom_freq_hz = 0.0f;
  } else {
    double dom = g_fft.majorPeak();
    if (!std::isfinite(dom) || dom < 0.0) {
      dom = 0.0;
    }
    out_dom_freq_hz = static_cast<float>(dom);
  }
  out_valid = true;
}

bool publishTelemetrySnapshot(const TelemetrySnapshot& snap, bool buffered) {
  if (!g_mqtt.connected()) {
    return false;
  }

  JsonDocument doc;
  doc["schema_version"] = cfg::kSchemaVersion;
  doc["site"] = cfg::kSite;
  doc["node"] = cfg::kNode;
  doc["source"] = cfg::kSourceName;
  doc["ts"] = snap.ts_iso;
  doc["epoch_ms"] = snap.epoch_ms;
  doc["seq"] = snap.seq;
  doc["buffered"] = buffered;
  doc["total_power_w"] = snap.total_power_w;
  doc["bus_voltage_v"] = snap.bus_voltage_v;

  if (snap.temp_valid && std::isfinite(snap.temperature_c)) {
    doc["temperature_c"] = snap.temperature_c;
  } else {
    doc["temperature_c"] = nullptr;
  }

  JsonObject vib = doc["vibration"].to<JsonObject>();
  vib["rms_g"] = snap.rms_g;
  vib["peak_g"] = snap.peak_g;
  vib["dominant_freq_hz"] = snap.dominant_freq_hz;
  vib["sample_rate_hz"] = snap.sample_rate_hz;
  vib["valid"] = snap.vibration_valid;

  JsonArray loads = doc["loads"].to<JsonArray>();
  for (size_t i = 0; i < cfg::kNumLoads; ++i) {
    JsonObject l = loads.add<JsonObject>();
    l["id"] = cfg::kLoadIds[i];
    l["name"] = cfg::kLoadNames[i];
    l["priority"] = cfg::kLoadPriorities[i];
    l["voltage_v"] = snap.loads[i].voltage_v;
    l["current_a"] = snap.loads[i].current_a;
    l["power_w"] = snap.loads[i].power_w;
    l["relay_on"] = snap.loads[i].relay_on;
    l["status"] = load_status_to_str(static_cast<LoadStatus>(snap.loads[i].status));
  }

  JsonObject safety_obj = doc["local_safety"].to<JsonObject>();
  safety_obj["tripped"] = snap.safety_tripped;
  safety_obj["reason"] = snap.safety_reason;

  if (doc.overflowed()) {
    return false;
  }

  char payload[cfg::kMqttBufferSize];
  const size_t n = serializeJson(doc, payload, sizeof(payload));
  if (n == 0U || n >= sizeof(payload)) {
    return false;
  }
  return g_mqtt.publish(cfg::kTopicTelemetry, payload);
}

void flushRingBufferBounded() {
  if (!g_mqtt.connected()) {
    return;
  }
  for (size_t i = 0; i < cfg::kRingBufferFlushPerLoop && !g_ring_buffer.empty(); ++i) {
    TelemetrySnapshot snap{};
    if (!g_ring_buffer.peek(snap)) {
      break;
    }
    if (!publishTelemetrySnapshot(snap, true)) {
      break;
    }
    g_ring_buffer.pop(snap);
  }
}

void handleSerialBenchCommands() {
  while (Serial.available() > 0) {
    const int ch = Serial.read();
    if (ch == 'c' || ch == 'C') {
      g_safety.clear_all_faults();
      applyRelayStates(g_safety.state());
      Serial.println("[GridGuard] Cleared latched faults.");
    } else if (ch == 's' || ch == 'S') {
      const SafetyState& st = g_safety.state();
      Serial.printf("[GridGuard] tripped=%d reason=%s buf=%u wifi=%d mqtt=%d\n",
                    st.tripped ? 1 : 0, st.reason,
                    static_cast<unsigned>(g_ring_buffer.size()),
                    static_cast<int>(WiFi.status()),
                    g_mqtt.connected() ? 1 : 0);
    }
  }
}

}  // namespace

void setup() {
  // 1. Force relay outputs OFF before pinMode(OUTPUT) to prevent boot glitches.
  initRelayPinsSafe();

  Serial.begin(115200);
  Wire.begin(cfg::kI2cSdaPin, cfg::kI2cSclPin);
  Wire.setClock(cfg::kI2cClockHz);
  Wire.setTimeOut(cfg::kI2cTimeoutMs);

  // 2. Startup calibration & sensor discovery (non-hanging on missing sensors).
  g_cal = runStartupCalibration(g_ina_ptrs, g_mpu, g_temp_sensors, forceAllRelaysOff);
  g_last_temp_req_ms = millis();

  // 3. Initialize local autonomous safety engine and energize healthy loads.
  g_safety.reset(millis());
  applyRelayStates(g_safety.state());

  // 4. Configure Wi-Fi and MQTT (non-blocking).
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(false);
  beginWifiConnect(cfg::kWifiPrimarySsid, cfg::kWifiPrimaryPass, WifiState::TryPrimary, millis());

  g_wifi_client.setTimeout(cfg::kMqttSocketTimeoutSec);
  g_mqtt.setServer(cfg::kMqttBrokerHost, cfg::kMqttBrokerPort);
  g_mqtt.setCallback(onMqttMessage);
  g_mqtt.setBufferSize(cfg::kMqttBufferSize);
  g_mqtt.setKeepAlive(cfg::kMqttKeepAliveSec);
  g_mqtt.setSocketTimeout(cfg::kMqttSocketTimeoutSec);
}

void loop() {
  const uint32_t now_ms = millis();

  handleSerialBenchCommands();
  stepWifiStateMachine(now_ms);
  stepMqttConnection(now_ms);
  g_mqtt.loop();

  // Evaluate local safety periodically even between 1 Hz telemetry ticks.
  if ((now_ms - g_last_safety_eval_ms) >= 50U) {
    evaluateSafetyAndApplyRelays(now_ms);
  }

  // Bounded ring-buffer flush while connected.
  flushRingBufferBounded();

  // 1 Hz telemetry sampling, local safety enforcement, and publish/buffer.
  if ((now_ms - g_last_telemetry_ms) >= cfg::kTelemetryIntervalMs) {
    g_last_telemetry_ms = now_ms;

    // Evaluate safety and pump MQTT immediately before the 320 ms vibration burst.
    evaluateSafetyAndApplyRelays(millis());
    g_mqtt.loop();

    float rms_g = 0.0f;
    float peak_g = 0.0f;
    float dom_freq_hz = 0.0f;
    bool vib_valid = false;
    sampleVibration(rms_g, peak_g, dom_freq_hz, vib_valid);

    // Non-blocking DS18B20 temperature update.
    const uint32_t after_vib_ms = millis();
    if (g_cal.ds18b20_present &&
        (after_vib_ms - g_last_temp_req_ms) >= cfg::kTempConversionWaitMs) {
      const float t = g_temp_sensors.getTempCByIndex(0);
      if (t != DEVICE_DISCONNECTED_C && std::isfinite(t) && t > -55.0f && t < 150.0f) {
        g_last_temp_c = t;
        g_last_temp_valid = true;
      } else {
        g_last_temp_valid = false;
      }
      g_temp_sensors.requestTemperatures();
      g_last_temp_req_ms = after_vib_ms;
    }

    // 4-channel INA219 voltage/current/power sampling.
    TelemetrySnapshot snap{};
    float bus_v_sum = 0.0f;
    uint8_t bus_v_count = 0U;
    float total_power_w = 0.0f;

    for (size_t i = 0; i < cfg::kNumLoads; ++i) {
      if (g_cal.ina_present[i] && i2cDeviceAlive(cfg::kIna219Addrs[i])) {
        float bus_v = g_ina_ptrs[i]->getBusVoltage_V();
        float curr_a = (g_ina_ptrs[i]->getCurrent_mA() / 1000.0f) * cfg::kIna219CurrentScale[i];
        curr_a -= g_cal.current_offset_a[i];
        if (!std::isfinite(bus_v) || bus_v < 0.0f) {
          bus_v = 0.0f;
        }
        if (!std::isfinite(curr_a) || curr_a < 0.0f) {
          curr_a = 0.0f;
        }
        const float pwr_w = bus_v * curr_a;

        g_latest_sensors.load_sensor_valid[i] = true;
        g_latest_sensors.load_current_a[i] = curr_a;
        snap.loads[i].voltage_v = bus_v;
        snap.loads[i].current_a = curr_a;
        snap.loads[i].power_w = pwr_w;

        bus_v_sum += bus_v;
        ++bus_v_count;
        total_power_w += pwr_w;
      } else {
        g_latest_sensors.load_sensor_valid[i] = false;
        g_latest_sensors.load_current_a[i] = 0.0f;
        snap.loads[i].voltage_v = 0.0f;
        snap.loads[i].current_a = 0.0f;
        snap.loads[i].power_w = 0.0f;
      }
    }

    g_latest_sensors.temperature_c = g_last_temp_c;
    g_latest_sensors.temp_valid = g_last_temp_valid;
    g_latest_sensors.broker_connected = g_mqtt.connected();
    g_latest_sensors.now_ms = millis();

    const SafetyState& safety_state = g_safety.evaluate(g_latest_sensors);
    applyRelayStates(safety_state);
    g_last_safety_eval_ms = g_latest_sensors.now_ms;

    int64_t epoch_ms = 0;
    bool synced = false;
    getCurrentTimeInfo(epoch_ms, synced, snap.ts_iso, sizeof(snap.ts_iso));

    snap.epoch_ms = epoch_ms;
    snap.seq = g_seq++;
    snap.total_power_w = total_power_w;
    snap.bus_voltage_v = (bus_v_count > 0U) ? (bus_v_sum / static_cast<float>(bus_v_count)) : 0.0f;
    snap.temperature_c = g_last_temp_c;
    snap.temp_valid = g_last_temp_valid;
    snap.rms_g = rms_g;
    snap.peak_g = peak_g;
    snap.dominant_freq_hz = dom_freq_hz;
    snap.sample_rate_hz = static_cast<float>(cfg::kVibSampleRateHz);
    snap.vibration_valid = vib_valid;
    snap.safety_tripped = safety_state.tripped;
    std::snprintf(snap.safety_reason, sizeof(snap.safety_reason), "%s", safety_state.reason);

    for (size_t i = 0; i < cfg::kNumLoads; ++i) {
      snap.loads[i].relay_on = safety_state.relay_on[i];
      snap.loads[i].status = static_cast<uint8_t>(safety_state.load_status[i]);
    }

    if (g_mqtt.connected() && g_ring_buffer.empty()) {
      if (!publishTelemetrySnapshot(snap, false)) {
        g_ring_buffer.push(snap);
      }
    } else {
      g_ring_buffer.push(snap);
    }
  }
}
