#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

#include "config.h"

namespace gridguard {

struct LoadSample {
  float voltage_v = 0.0f;
  float current_a = 0.0f;
  float power_w = 0.0f;
  bool relay_on = false;
  uint8_t status = 0;
};

struct TelemetrySnapshot {
  int64_t epoch_ms = 0;
  uint32_t seq = 0;
  float total_power_w = 0.0f;
  float bus_voltage_v = 0.0f;
  float temperature_c = 0.0f;
  bool temp_valid = false;
  float rms_g = 0.0f;
  float peak_g = 0.0f;
  float dominant_freq_hz = 0.0f;
  float sample_rate_hz = static_cast<float>(cfg::kVibSampleRateHz);
  bool vibration_valid = false;
  std::array<LoadSample, cfg::kNumLoads> loads{};
  bool safety_tripped = false;
  char safety_reason[48]{};
  char ts_iso[28]{};
};

template <typename T, size_t Capacity>
class RingBuffer {
  static_assert(Capacity >= 120U, "RingBuffer capacity must be >= 120 samples");

 public:
  RingBuffer() = default;

  void push(const T& item) {
    buffer_[write_idx_] = item;
    write_idx_ = (write_idx_ + 1U) % Capacity;
    if (count_ == Capacity) {
      read_idx_ = write_idx_;
      ++overwritten_count_;
    } else {
      ++count_;
    }
  }

  bool peek(T& out) const {
    if (count_ == 0U) {
      return false;
    }
    out = buffer_[read_idx_];
    return true;
  }

  bool pop(T& out) {
    if (count_ == 0U) {
      return false;
    }
    out = buffer_[read_idx_];
    read_idx_ = (read_idx_ + 1U) % Capacity;
    --count_;
    return true;
  }

  size_t size() const { return count_; }
  constexpr size_t capacity() const { return Capacity; }
  bool empty() const { return count_ == 0U; }
  bool full() const { return count_ == Capacity; }
  uint32_t overwritten_count() const { return overwritten_count_; }

  void clear() {
    read_idx_ = 0U;
    write_idx_ = 0U;
    count_ = 0U;
    overwritten_count_ = 0U;
  }

 private:
  std::array<T, Capacity> buffer_{};
  size_t read_idx_ = 0U;
  size_t write_idx_ = 0U;
  size_t count_ = 0U;
  uint32_t overwritten_count_ = 0U;
};

}  // namespace gridguard
