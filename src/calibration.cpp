#include "calibration.h"

#ifdef ARDUINO
#include <Arduino.h>
#include <Wire.h>

namespace gridguard {

CalibrationResult runStartupCalibration(Adafruit_INA219* ina_sensors[],
                                        Adafruit_MPU6050& mpu,
                                        DallasTemperature& temp_sensors,
                                        void (*force_relays_off)()) {
  CalibrationResult res{};

  if (force_relays_off != nullptr) {
    force_relays_off();
    delay(50);
  }

  // 1. Calibrate zero-current offset for each INA219 channel
  for (size_t i = 0; i < cfg::kNumLoads; ++i) {
    if (ina_sensors == nullptr || ina_sensors[i] == nullptr) {
      res.ina_present[i] = false;
      continue;
    }
    if (!ina_sensors[i]->begin(&Wire)) {
      res.ina_present[i] = false;
      res.ina_cal_valid[i] = false;
      res.current_offset_a[i] = 0.0f;
      continue;
    }

    res.ina_present[i] = true;
    RunningStats stats;
    for (uint8_t s = 0; s < 20U; ++s) {
      const float current_a =
          (ina_sensors[i]->getCurrent_mA() / 1000.0f) * cfg::kIna219CurrentScale[i];
      stats.push(current_a);
      delay(10);
    }

    if (stats.count() >= 10U && stats.stddev() < 0.05f && std::fabs(stats.mean()) < 0.25f) {
      res.current_offset_a[i] = stats.mean();
      res.ina_cal_valid[i] = true;
    } else {
      res.current_offset_a[i] = 0.0f;
      res.ina_cal_valid[i] = false;
    }
  }

  // 2. Calibrate idle 3-axis accelerometer bias on MPU6050
  if (mpu.begin(cfg::kMpu6050Addr, &Wire)) {
    res.mpu_present = true;
    mpu.setAccelerometerRange(MPU6050_RANGE_4_G);
    mpu.setGyroRange(MPU6050_RANGE_250_DEG);
    mpu.setFilterBandwidth(MPU6050_BAND_260_HZ);
    delay(20);

    for (uint8_t attempt = 0; attempt < 2U; ++attempt) {
      RunningStats sx;
      RunningStats sy;
      RunningStats sz;

      for (uint8_t s = 0; s < 100U; ++s) {
        sensors_event_t a;
        sensors_event_t g;
        sensors_event_t temp;
        if (mpu.getEvent(&a, &g, &temp)) {
          sx.push(a.acceleration.x / cfg::kGravityMs2);
          sy.push(a.acceleration.y / cfg::kGravityMs2);
          sz.push(a.acceleration.z / cfg::kGravityMs2);
        }
        delay(5);
      }

      if (sx.count() >= 50U && sx.stddev() <= 0.15f && sy.stddev() <= 0.15f &&
          sz.stddev() <= 0.15f) {
        res.accel_bias_g[0] = sx.mean();
        res.accel_bias_g[1] = sy.mean();
        res.accel_bias_g[2] = sz.mean();
        res.mpu_cal_valid = true;
        break;
      }
    }

    if (!res.mpu_cal_valid) {
      res.accel_bias_g[0] = 0.0f;
      res.accel_bias_g[1] = 0.0f;
      res.accel_bias_g[2] = 1.0f;
    }
  } else {
    res.mpu_present = false;
    res.mpu_cal_valid = false;
  }

  // 3. Initialize DS18B20 temperature sensor in non-blocking mode
  temp_sensors.begin();
  temp_sensors.setWaitForConversion(false);
  temp_sensors.setResolution(12);
  res.ds18b20_present = (temp_sensors.getDeviceCount() > 0);
  if (res.ds18b20_present) {
    temp_sensors.requestTemperatures();
  }

  return res;
}

}  // namespace gridguard
#endif
