#include "safety.h"

#include <cmath>
#include <cstdio>
#include <cstring>

namespace gridguard {

namespace {

void copy_cstr(char* dst, size_t dst_size, const char* src) {
  if (dst == nullptr || dst_size == 0) {
    return;
  }
  if (src == nullptr) {
    dst[0] = '\0';
    return;
  }
  std::snprintf(dst, dst_size, "%s", src);
}

}  // namespace

const char* load_status_to_str(LoadStatus status) {
  switch (status) {
    case LoadStatus::Off:
      return "off";
    case LoadStatus::On:
      return "on";
    case LoadStatus::Shed:
      return "shed";
    case LoadStatus::TrippedOverCurrent:
      return "tripped_over_current";
    case LoadStatus::TrippedOverTemp:
      return "tripped_over_temp";
    case LoadStatus::CommLossShed:
      return "comm_loss_shed";
    case LoadStatus::SensorError:
      return "sensor_error";
  }
  return "off";
}

const char* ack_status_to_str(AckStatus status) {
  switch (status) {
    case AckStatus::Ok:
      return "ok";
    case AckStatus::RejectedExpired:
      return "rejected_expired";
    case AckStatus::RejectedInvalid:
      return "rejected_invalid";
    case AckStatus::LocalSafetyOverride:
      return "local_safety_override";
    case AckStatus::Error:
      return "error";
  }
  return "error";
}

CommandAction parse_command_action(const char* action_str) {
  if (action_str == nullptr) {
    return CommandAction::Invalid;
  }
  if (std::strcmp(action_str, "shed_load") == 0) {
    return CommandAction::ShedLoad;
  }
  if (std::strcmp(action_str, "restore_load") == 0) {
    return CommandAction::RestoreLoad;
  }
  if (std::strcmp(action_str, "emergency_cutoff") == 0) {
    return CommandAction::EmergencyCutoff;
  }
  if (std::strcmp(action_str, "ping") == 0) {
    return CommandAction::Ping;
  }
  return CommandAction::Invalid;
}

int find_load_index(const SafetyConfig& cfg, const char* load_id) {
  if (load_id == nullptr || load_id[0] == '\0') {
    return -1;
  }
  for (size_t i = 0; i < kNumLoads; ++i) {
    if (cfg.loads[i].id != nullptr && std::strcmp(cfg.loads[i].id, load_id) == 0) {
      return static_cast<int>(i);
    }
  }
  return -1;
}

SafetyConfig default_safety_config() {
  SafetyConfig cfg{};
  for (size_t i = 0; i < kNumLoads; ++i) {
    cfg.loads[i] = LoadConfig{
        cfg::kLoadIds[i],
        cfg::kLoadNames[i],
        cfg::kLoadPriorities[i],
        cfg::kLoadMaxCurrentA[i],
        cfg::kLoadCritical[i],
        cfg::kLoadSheddable[i],
        true,
    };
  }
  cfg.over_current_multiplier = cfg::kOverCurrentMultiplier;
  cfg.total_over_current_a = cfg::kTotalOverCurrentA;
  cfg.over_temp_c = cfg::kOverTempC;
  cfg.temp_hysteresis_c = cfg::kTempHysteresisC;
  cfg.comm_loss_timeout_ms = cfg::kCommLossTimeoutMs;
  return cfg;
}

void CommandValidator::reset() {
  has_anchor_ = false;
  anchor_epoch_ms_ = 0;
  anchor_uptime_ms_ = 0;
  max_seen_epoch_ms_ = 0;
}

void CommandValidator::sync_clock_anchor(int64_t epoch_ms, uint32_t uptime_ms) {
  if (epoch_ms <= 0) {
    return;
  }
  has_anchor_ = true;
  anchor_epoch_ms_ = epoch_ms;
  anchor_uptime_ms_ = uptime_ms;
  if (epoch_ms > max_seen_epoch_ms_) {
    max_seen_epoch_ms_ = epoch_ms;
  }
}

AckStatus CommandValidator::validate(const CommandInput& cmd,
                                     const SafetyConfig& cfg,
                                     int& out_load_index,
                                     char* out_detail,
                                     size_t detail_size) {
  out_load_index = -1;

  if (cmd.cmd_id[0] == '\0') {
    copy_cstr(out_detail, detail_size, "missing cmd_id");
    return AckStatus::RejectedInvalid;
  }

  if (cmd.action == CommandAction::Invalid) {
    copy_cstr(out_detail, detail_size, "unknown command action");
    return AckStatus::RejectedInvalid;
  }

  if (cmd.action == CommandAction::ShedLoad || cmd.action == CommandAction::RestoreLoad) {
    if (!cmd.has_target_load_id || cmd.target_load_id[0] == '\0') {
      copy_cstr(out_detail, detail_size, "missing target_load_id");
      return AckStatus::RejectedInvalid;
    }
    out_load_index = find_load_index(cfg, cmd.target_load_id);
    if (out_load_index < 0) {
      copy_cstr(out_detail, detail_size, "unknown target_load_id");
      return AckStatus::RejectedInvalid;
    }
  }

  if (!cmd.has_expires_at_ms && !cmd.has_ttl_ms) {
    copy_cstr(out_detail, detail_size, "missing expiry metadata");
    return AckStatus::RejectedInvalid;
  }

  if (cmd.has_ttl_ms && cmd.ttl_ms <= 0) {
    copy_cstr(out_detail, detail_size, "command ttl_ms <= 0");
    return AckStatus::RejectedExpired;
  }

  if (cmd.has_expires_at_ms && cmd.has_epoch_ms && cmd.expires_at_ms <= cmd.epoch_ms) {
    copy_cstr(out_detail, detail_size, "command expires_at_ms <= epoch_ms");
    return AckStatus::RejectedExpired;
  }

  const uint32_t local_age_ms = cmd.now_uptime_ms - cmd.rx_uptime_ms;
  if (cmd.has_ttl_ms && static_cast<int64_t>(local_age_ms) > cmd.ttl_ms) {
    copy_cstr(out_detail, detail_size, "local processing ttl exceeded");
    return AckStatus::RejectedExpired;
  }

  if (cmd.clock_synced) {
    if (cmd.has_expires_at_ms && cmd.now_epoch_ms > cmd.expires_at_ms) {
      copy_cstr(out_detail, detail_size, "command expired against SNTP clock");
      return AckStatus::RejectedExpired;
    }
    if (cmd.has_epoch_ms && cmd.has_ttl_ms && (cmd.now_epoch_ms - cmd.epoch_ms) > cmd.ttl_ms) {
      copy_cstr(out_detail, detail_size, "command ttl exceeded against SNTP clock");
      return AckStatus::RejectedExpired;
    }
    if (cmd.has_epoch_ms && cmd.epoch_ms > max_seen_epoch_ms_) {
      max_seen_epoch_ms_ = cmd.epoch_ms;
    }
    sync_clock_anchor(cmd.now_epoch_ms, cmd.now_uptime_ms);
  } else {
    if (has_anchor_) {
      const uint32_t elapsed_ms = cmd.now_uptime_ms - anchor_uptime_ms_;
      const int64_t est_now_ms = anchor_epoch_ms_ + static_cast<int64_t>(elapsed_ms);
      if (cmd.has_expires_at_ms && est_now_ms > cmd.expires_at_ms) {
        copy_cstr(out_detail, detail_size, "command expired against estimated broker clock");
        return AckStatus::RejectedExpired;
      }
      if (cmd.has_epoch_ms && cmd.has_ttl_ms && (est_now_ms - cmd.epoch_ms) > cmd.ttl_ms) {
        copy_cstr(out_detail, detail_size, "command ttl exceeded against estimated broker clock");
        return AckStatus::RejectedExpired;
      }
    }

    if (max_seen_epoch_ms_ > 0) {
      if (cmd.has_epoch_ms && cmd.has_ttl_ms && (max_seen_epoch_ms_ - cmd.epoch_ms) > cmd.ttl_ms) {
        copy_cstr(out_detail, detail_size, "stale command epoch behind latest observed");
        return AckStatus::RejectedExpired;
      }
      if (cmd.has_expires_at_ms && max_seen_epoch_ms_ > cmd.expires_at_ms) {
        copy_cstr(out_detail, detail_size, "command expires_at_ms behind latest observed");
        return AckStatus::RejectedExpired;
      }
    }

    if (cmd.has_epoch_ms && cmd.epoch_ms > 0) {
      sync_clock_anchor(cmd.epoch_ms, cmd.rx_uptime_ms);
    }
  }

  copy_cstr(out_detail, detail_size, "validated");
  return AckStatus::Ok;
}

SafetyEngine::SafetyEngine(const SafetyConfig& cfg) : cfg_(cfg) {
  reset(0);
}

void SafetyEngine::reset(uint32_t now_ms) {
  state_ = SafetyState{};
  for (size_t i = 0; i < kNumLoads; ++i) {
    state_.relay_on[i] = cfg_.loads[i].initial_relay_on;
    state_.load_status[i] = state_.relay_on[i] ? LoadStatus::On : LoadStatus::Off;
  }
  last_broker_contact_ms_ = now_ms;
  refresh_summary();
}

void SafetyEngine::record_broker_contact(uint32_t now_ms) {
  last_broker_contact_ms_ = now_ms;
  if (state_.comm_loss_active) {
    state_.comm_loss_active = false;
    for (size_t i = 0; i < kNumLoads; ++i) {
      if (!state_.relay_on[i] && state_.load_status[i] == LoadStatus::CommLossShed) {
        state_.load_status[i] = LoadStatus::Shed;
      }
    }
    refresh_summary();
  }
}

const SafetyState& SafetyEngine::evaluate(const SensorReadingInput& input) {
  // 1. Communication-loss tracking (wraparound-safe unsigned subtraction)
  if (input.broker_connected) {
    record_broker_contact(input.now_ms);
  } else {
    const uint32_t elapsed_ms = input.now_ms - last_broker_contact_ms_;
    state_.comm_loss_active = (elapsed_ms > cfg_.comm_loss_timeout_ms);
  }

  // 2. Over-temperature evaluation with hysteresis and sensor-fault guard
  const bool temp_ok = input.temp_valid && std::isfinite(input.temperature_c);
  if (temp_ok) {
    if (input.temperature_c >= cfg_.over_temp_c) {
      state_.over_temp_active = true;
      state_.over_temp_latched = true;
    } else if (state_.over_temp_active &&
               input.temperature_c < (cfg_.over_temp_c - cfg_.temp_hysteresis_c)) {
      state_.over_temp_active = false;
      state_.over_temp_latched = false;
    }
  }

  if (state_.over_temp_active) {
    for (size_t i = 0; i < kNumLoads; ++i) {
      state_.relay_on[i] = false;
      state_.load_status[i] = LoadStatus::TrippedOverTemp;
    }
  }

  // 3. Per-load over-current evaluation (> max_current_a * 1.15)
  float total_current_a = 0.0f;
  for (size_t i = 0; i < kNumLoads; ++i) {
    if (input.load_sensor_valid[i] && std::isfinite(input.load_current_a[i])) {
      const float current_a = input.load_current_a[i];
      if (current_a > 0.0f) {
        total_current_a += current_a;
      }
      const float trip_limit = cfg_.loads[i].max_current_a * cfg_.over_current_multiplier;
      if (current_a > trip_limit) {
        state_.relay_on[i] = false;
        state_.oc_latched[i] = true;
        if (state_.load_status[i] != LoadStatus::TrippedOverTemp) {
          state_.load_status[i] = LoadStatus::TrippedOverCurrent;
        }
      }
    }
  }

  // 4. Total bus over-current evaluation (>= 10.0 A)
  if (total_current_a >= cfg_.total_over_current_a) {
    state_.total_oc_latched = true;
    const bool sheddable_already_off =
        (!state_.relay_on[1] && !state_.relay_on[2] && !state_.relay_on[3]);

    // Shed sheddable loads from lowest priority (load_4 -> load_2)
    for (size_t rev = kNumLoads; rev > 1; --rev) {
      const size_t i = rev - 1;
      state_.relay_on[i] = false;
      if (state_.load_status[i] != LoadStatus::TrippedOverTemp) {
        state_.load_status[i] = LoadStatus::TrippedOverCurrent;
      }
    }

    // Only cut critical load_1 on bus OC if sheddable loads were already off
    if (sheddable_already_off) {
      state_.relay_on[0] = false;
      state_.oc_latched[0] = true;
      if (state_.load_status[0] != LoadStatus::TrippedOverTemp) {
        state_.load_status[0] = LoadStatus::TrippedOverCurrent;
      }
    }
  }

  // 5. Emergency cutoff latch enforcement
  if (state_.emergency_cutoff_latched) {
    for (size_t i = 0; i < kNumLoads; ++i) {
      state_.relay_on[i] = false;
      if (state_.load_status[i] != LoadStatus::TrippedOverTemp &&
          state_.load_status[i] != LoadStatus::TrippedOverCurrent) {
        state_.load_status[i] = LoadStatus::Shed;
      }
    }
  }

  // 6. Communication-loss safe state: shed load_3 and load_4, preserve load_2, keep load_1 unless tripped
  if (state_.comm_loss_active) {
    for (size_t i = 2; i < kNumLoads; ++i) {
      state_.relay_on[i] = false;
      if (state_.load_status[i] != LoadStatus::TrippedOverTemp &&
          state_.load_status[i] != LoadStatus::TrippedOverCurrent) {
        state_.load_status[i] = LoadStatus::CommLossShed;
      }
    }
  }

  // 7. Reflect active/off/sensor-error states without overwriting active trip reasons
  for (size_t i = 0; i < kNumLoads; ++i) {
    if (!input.load_sensor_valid[i]) {
      if (state_.load_status[i] != LoadStatus::TrippedOverTemp &&
          state_.load_status[i] != LoadStatus::TrippedOverCurrent &&
          state_.load_status[i] != LoadStatus::CommLossShed) {
        state_.load_status[i] = LoadStatus::SensorError;
      }
      continue;
    }

    if (state_.relay_on[i]) {
      state_.load_status[i] = LoadStatus::On;
    } else if (state_.load_status[i] == LoadStatus::On ||
               state_.load_status[i] == LoadStatus::SensorError) {
      state_.load_status[i] = LoadStatus::Off;
    }
  }

  refresh_summary();
  return state_;
}

CommandResult SafetyEngine::apply_command(const CommandInput& cmd,
                                          CommandValidator& validator) {
  CommandResult res{};
  int load_idx = -1;
  const AckStatus validation =
      validator.validate(cmd, cfg_, load_idx, res.detail, sizeof(res.detail));
  res.target_load_index = load_idx;

  if (validation != AckStatus::Ok) {
    res.status = validation;
    return res;
  }

  switch (cmd.action) {
    case CommandAction::Ping:
      record_broker_contact(cmd.now_uptime_ms);
      res.status = AckStatus::Ok;
      copy_cstr(res.detail, sizeof(res.detail), "pong");
      break;

    case CommandAction::ShedLoad: {
      const size_t i = static_cast<size_t>(load_idx);
      state_.relay_on[i] = false;
      if (state_.load_status[i] != LoadStatus::TrippedOverTemp &&
          state_.load_status[i] != LoadStatus::TrippedOverCurrent) {
        state_.load_status[i] = LoadStatus::Shed;
      }
      res.status = AckStatus::Ok;
      std::snprintf(res.detail, sizeof(res.detail), "shed %s", cfg_.loads[i].id);
      break;
    }

    case CommandAction::RestoreLoad: {
      const size_t i = static_cast<size_t>(load_idx);
      if (state_.over_temp_active || state_.over_temp_latched) {
        res.status = AckStatus::LocalSafetyOverride;
        copy_cstr(res.detail, sizeof(res.detail), "blocked by over_temperature");
        return res;
      }
      if (state_.oc_latched[i]) {
        res.status = AckStatus::LocalSafetyOverride;
        std::snprintf(res.detail, sizeof(res.detail), "blocked by over_current_%s", cfg_.loads[i].id);
        return res;
      }
      if (state_.total_oc_latched && i > 0) {
        res.status = AckStatus::LocalSafetyOverride;
        copy_cstr(res.detail, sizeof(res.detail), "blocked by total_over_current");
        return res;
      }
      if (state_.emergency_cutoff_latched) {
        res.status = AckStatus::LocalSafetyOverride;
        copy_cstr(res.detail, sizeof(res.detail), "blocked by emergency_cutoff");
        return res;
      }
      if (state_.comm_loss_active && (i == 2 || i == 3)) {
        res.status = AckStatus::LocalSafetyOverride;
        copy_cstr(res.detail, sizeof(res.detail), "blocked by comm_loss_safe_state");
        return res;
      }

      state_.relay_on[i] = true;
      state_.load_status[i] = LoadStatus::On;
      res.status = AckStatus::Ok;
      std::snprintf(res.detail, sizeof(res.detail), "restored %s", cfg_.loads[i].id);
      break;
    }

    case CommandAction::EmergencyCutoff:
      state_.emergency_cutoff_latched = true;
      for (size_t i = 0; i < kNumLoads; ++i) {
        state_.relay_on[i] = false;
        if (state_.load_status[i] != LoadStatus::TrippedOverTemp &&
            state_.load_status[i] != LoadStatus::TrippedOverCurrent) {
          state_.load_status[i] = LoadStatus::Shed;
        }
      }
      refresh_summary();
      res.status = AckStatus::Ok;
      copy_cstr(res.detail, sizeof(res.detail), "emergency cutoff latched");
      break;

    case CommandAction::Invalid:
      res.status = AckStatus::RejectedInvalid;
      copy_cstr(res.detail, sizeof(res.detail), "invalid action");
      break;
  }

  return res;
}

bool SafetyEngine::clear_fault(size_t load_index) {
  if (load_index >= kNumLoads) {
    return false;
  }
  state_.oc_latched[load_index] = false;
  if (!state_.relay_on[load_index] &&
      state_.load_status[load_index] == LoadStatus::TrippedOverCurrent) {
    state_.load_status[load_index] = LoadStatus::Off;
  }
  refresh_summary();
  return true;
}

void SafetyEngine::clear_all_faults() {
  for (size_t i = 0; i < kNumLoads; ++i) {
    state_.oc_latched[i] = false;
    if (!state_.relay_on[i] &&
        (state_.load_status[i] == LoadStatus::TrippedOverCurrent ||
         (!state_.over_temp_active && state_.load_status[i] == LoadStatus::TrippedOverTemp))) {
      state_.load_status[i] = LoadStatus::Off;
    }
  }
  state_.total_oc_latched = false;
  state_.emergency_cutoff_latched = false;
  if (!state_.over_temp_active) {
    state_.over_temp_latched = false;
  }
  refresh_summary();
}

void SafetyEngine::refresh_summary() {
  bool any_oc = false;
  int first_oc = -1;
  for (size_t i = 0; i < kNumLoads; ++i) {
    if (state_.oc_latched[i]) {
      any_oc = true;
      if (first_oc < 0) {
        first_oc = static_cast<int>(i);
      }
    }
  }

  state_.tripped = state_.over_temp_active || state_.over_temp_latched || any_oc ||
                   state_.total_oc_latched || state_.emergency_cutoff_latched ||
                   state_.comm_loss_active;

  if (state_.over_temp_active || state_.over_temp_latched) {
    copy_cstr(state_.reason, sizeof(state_.reason), "over_temperature");
  } else if (first_oc >= 0) {
    std::snprintf(state_.reason, sizeof(state_.reason), "over_current_%s",
                  cfg_.loads[static_cast<size_t>(first_oc)].id);
  } else if (state_.total_oc_latched) {
    copy_cstr(state_.reason, sizeof(state_.reason), "total_over_current");
  } else if (state_.emergency_cutoff_latched) {
    copy_cstr(state_.reason, sizeof(state_.reason), "emergency_cutoff");
  } else if (state_.comm_loss_active) {
    copy_cstr(state_.reason, sizeof(state_.reason), "comm_loss_safe_state");
  } else {
    copy_cstr(state_.reason, sizeof(state_.reason), "none");
  }
}

}  // namespace gridguard
