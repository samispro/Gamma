#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

#include "config.h"

namespace gridguard {

inline constexpr size_t kNumLoads = cfg::kNumLoads;

enum class LoadStatus : uint8_t {
  Off = 0,
  On,
  Shed,
  TrippedOverCurrent,
  TrippedOverTemp,
  CommLossShed,
  SensorError
};

const char* load_status_to_str(LoadStatus status);

struct LoadConfig {
  const char* id;
  const char* name;
  uint8_t priority;
  float max_current_a;
  bool critical;
  bool sheddable;
  bool initial_relay_on;
};

struct SafetyConfig {
  std::array<LoadConfig, kNumLoads> loads;
  float over_current_multiplier = cfg::kOverCurrentMultiplier;
  float total_over_current_a = cfg::kTotalOverCurrentA;
  float over_temp_c = cfg::kOverTempC;
  float temp_hysteresis_c = cfg::kTempHysteresisC;
  uint32_t comm_loss_timeout_ms = cfg::kCommLossTimeoutMs;
};

SafetyConfig default_safety_config();

struct SensorReadingInput {
  std::array<float, kNumLoads> load_current_a{};
  std::array<bool, kNumLoads> load_sensor_valid{true, true, true, true};
  float temperature_c = 25.0f;
  bool temp_valid = true;
  bool broker_connected = true;
  uint32_t now_ms = 0;
};

struct SafetyState {
  std::array<bool, kNumLoads> relay_on{};
  std::array<LoadStatus, kNumLoads> load_status{};
  std::array<bool, kNumLoads> oc_latched{};
  bool total_oc_latched = false;
  bool over_temp_active = false;
  bool over_temp_latched = false;
  bool comm_loss_active = false;
  bool emergency_cutoff_latched = false;
  bool tripped = false;
  char reason[48]{};
};

enum class CommandAction : uint8_t {
  Invalid = 0,
  ShedLoad,
  RestoreLoad,
  EmergencyCutoff,
  Ping
};

enum class AckStatus : uint8_t {
  Ok = 0,
  RejectedExpired,
  RejectedInvalid,
  LocalSafetyOverride,
  Error
};

const char* ack_status_to_str(AckStatus status);
CommandAction parse_command_action(const char* action_str);
int find_load_index(const SafetyConfig& cfg, const char* load_id);

struct CommandInput {
  char cmd_id[64]{};
  CommandAction action = CommandAction::Invalid;
  char target_load_id[24]{};
  bool has_target_load_id = false;
  int64_t epoch_ms = 0;
  int64_t expires_at_ms = 0;
  int64_t ttl_ms = 0;
  bool has_epoch_ms = false;
  bool has_expires_at_ms = false;
  bool has_ttl_ms = false;
  uint32_t rx_uptime_ms = 0;
  uint32_t now_uptime_ms = 0;
  int64_t now_epoch_ms = 0;
  bool clock_synced = false;
};

struct CommandResult {
  AckStatus status = AckStatus::Error;
  int target_load_index = -1;
  char detail[96]{};
};

class CommandValidator {
 public:
  CommandValidator() = default;

  void reset();
  void sync_clock_anchor(int64_t epoch_ms, uint32_t uptime_ms);
  bool has_clock_anchor() const { return has_anchor_; }
  int64_t max_seen_epoch_ms() const { return max_seen_epoch_ms_; }

  AckStatus validate(const CommandInput& cmd,
                     const SafetyConfig& cfg,
                     int& out_load_index,
                     char* out_detail,
                     size_t detail_size);

 private:
  bool has_anchor_ = false;
  int64_t anchor_epoch_ms_ = 0;
  uint32_t anchor_uptime_ms_ = 0;
  int64_t max_seen_epoch_ms_ = 0;
};

// Autonomous local safety governor.
// Comm-loss policy (when elapsed > comm_loss_timeout_ms):
//   - load_3 and load_4 are shed (relay OFF, CommLossShed).
//   - load_1 (Cooling Fan, critical) stays ON unless OC/OT/emergency-cutoff trips it.
//   - load_2 (Primary Motor) preserves its pre-existing relay state unless OC/OT/emergency-cutoff trips it.
class SafetyEngine {
 public:
  explicit SafetyEngine(const SafetyConfig& cfg = default_safety_config());

  void reset(uint32_t now_ms = 0);
  void record_broker_contact(uint32_t now_ms);
  const SafetyState& evaluate(const SensorReadingInput& input);

  CommandResult apply_command(const CommandInput& cmd, CommandValidator& validator);

  bool clear_fault(size_t load_index);
  void clear_all_faults();

  const SafetyState& state() const { return state_; }
  const SafetyConfig& config() const { return cfg_; }
  uint32_t last_broker_contact_ms() const { return last_broker_contact_ms_; }

 private:
  void refresh_summary();

  SafetyConfig cfg_;
  SafetyState state_;
  uint32_t last_broker_contact_ms_ = 0;
};

}  // namespace gridguard
