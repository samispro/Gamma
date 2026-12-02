# GridGuard — Hardware Integration

ESP32 firmware and hardware documentation for **GridGuard**, an autonomous electrical load governor and machine-health monitor.

## Scope

- PlatformIO / Arduino C++ firmware (`platformio.ini`, `include/config.h`, `src/`)
- High-rate MPU6050 vibration sampling (500–1000 Hz) with FFT feature extraction (`rms_g`, `peak_g`, `dominant_freq_hz`)
- 1 Hz multi-channel 12 V DC load monitoring (INA219) and temperature sensing (DS18B20)
- Wi-Fi primary + hotspot fallback connectivity and MQTT (`telemetry`, `ack`, `status` LWT, expiring `cmd`)
- RAM telemetry ring buffering across disconnects
- Autonomous local hard safety cutoffs (over-current, over-temperature, communication-loss safe state)
- Pin sheets, 3.3 V / 12 V DC wiring notes, and fault-rig safety documentation under `hardware/`
