#pragma once

#include <cmath>
#include <cstdint>

#include "config.h"

#ifdef ARDUINO
#include <Adafruit_INA219.h>
#include <Adafruit_MPU6050.h>
#include <DallasTemperature.h>
#endif

namespace gridguard {

class RunningStats {
 public:
  void reset() {
    count_ = 0U;
    mean_ = 0.0;
    m2_ = 0.0;
  }

  void push(float x) {
    if (!std::isfinite(x)) {
      return;
    }
    ++count_;
    const double dx = static_cast<double>(x) - mean_;
    mean_ += dx / static_cast<double>(count_);
    const double dx2 = static_cast<double>(x) - mean_;
    m2_ += dx * dx2;
  }

  uint32_t count() const { return count_; }
  float mean() const { return static_cast<float>(mean_); }

  float variance() const {
    if (count_ < 2U) {
      return 0.0f;
    }
    return static_cast<float>(m2_ / static_cast<double>(count_ - 1U));
  }

  float stddev() const { return std::sqrt(variance()); }

 private:
  uint32_t count_ = 0U;
  double mean_ = 0.0;
  double m2_ = 0.0;
};

struct CalibrationResult {
  bool ina_present[cfg::kNumLoads]{};
  bool ina_cal_valid[cfg::kNumLoads]{};
  float current_offset_a[cfg::kNumLoads]{};
  bool mpu_present = false;
  bool mpu_cal_valid = false;
  float accel_bias_g[3] = {0.0f, 0.0f, 1.0f};
  bool ds18b20_present = false;
};

#ifdef ARDUINO
CalibrationResult runStartupCalibration(Adafruit_INA219* ina_sensors[],
                                        Adafruit_MPU6050& mpu,
                                        DallasTemperature& temp_sensors,
                                        void (*force_relays_off)());
#endif

}  // namespace gridguard
