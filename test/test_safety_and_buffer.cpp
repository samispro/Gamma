#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>

#include "calibration.h"
#include "config.h"
#include "ring_buffer.h"
#include "safety.h"

namespace {

int g_failures = 0;

#define EXPECT_TRUE(cond)                                                    \
  do {                                                                       \
    if (!(cond)) {                                                           \
      std::fprintf(stderr, "FAIL [%s:%d]: %s\n", __FILE__, __LINE__, #cond); \
      ++g_failures;                                                          \
    }                                                                        \
  } while (0)

#define EXPECT_FALSE(cond) EXPECT_TRUE(!(cond))

#define EXPECT_EQ(a, b)                                                       \
  do {                                                                        \
    if ((a) != (b)) {                                                         \
      std::fprintf(stderr, "FAIL [%s:%d]: %s != %s\n", __FILE__, __LINE__,    \
                   #a, #b);                                                   \
      ++g_failures;                                                           \
    }                                                                         \
  } while (0)

#define EXPECT_STREQ(a, b)                                                    \
  do {                                                                        \
    if (std::strcmp((a), (b)) != 0) {                                         \
      std::fprintf(stderr, "FAIL [%s:%d]: \"%s\" != \"%s\"\n", __FILE__,      \
                   __LINE__, (a), (b));                                       \
      ++g_failures;                                                           \
    }                                                                         \
  } while (0)

using gridguard::AckStatus;
using gridguard::CommandAction;
using gridguard::CommandInput;
using gridguard::CommandResult;
using gridguard::CommandValidator;
using gridguard::LoadStatus;
using gridguard::RingBuffer;
using gridguard::SafetyEngine;
using gridguard::SafetyState;
using gridguard::SensorReadingInput;
using gridguard::TelemetrySnapshot;

SensorReadingInput healthy_input(uint32_t now_ms, bool broker_connected = true) {
  SensorReadingInput in{};
  in.load_current_a = {1.0f, 1.5f, 1.2f, 0.8f};
  in.load_sensor_valid = {true, true, true, true};
  in.temperature_c = 32.0f;
  in.temp_valid = true;
  in.broker_connected = broker_connected;
  in.now_ms = now_ms;
  return in;
}

CommandInput make_cmd(const char* id,
                      CommandAction action,
                      const char* target,
                      int64_t epoch_ms,
                      int64_t expires_at_ms,
                      int64_t ttl_ms,
                      int64_t now_epoch_ms,
                      bool clock_synced,
                      uint32_t rx_uptime_ms = 1000,
                      uint32_t now_uptime_ms = 1005) {
  CommandInput cmd{};
  std::snprintf(cmd.cmd_id, sizeof(cmd.cmd_id), "%s", id);
  cmd.action = action;
  if (target != nullptr) {
    std::snprintf(cmd.target_load_id, sizeof(cmd.target_load_id), "%s", target);
    cmd.has_target_load_id = true;
  }
  cmd.epoch_ms = epoch_ms;
  cmd.expires_at_ms = expires_at_ms;
  cmd.ttl_ms = ttl_ms;
  cmd.has_epoch_ms = (epoch_ms > 0);
  cmd.has_expires_at_ms = (expires_at_ms > 0);
  cmd.has_ttl_ms = (ttl_ms != 0);
  cmd.now_epoch_ms = now_epoch_ms;
  cmd.clock_synced = clock_synced;
  cmd.rx_uptime_ms = rx_uptime_ms;
  cmd.now_uptime_ms = now_uptime_ms;
  return cmd;
}

void test_per_load_over_current_and_latch() {
  SafetyEngine engine;
  CommandValidator validator;

  // Boundary: exact 1.15x on load_1 (2.5 * 1.15 = 2.875) must NOT trip (> threshold).
  SensorReadingInput in = healthy_input(100);
  in.load_current_a[0] = 2.875f;
  SafetyState s = engine.evaluate(in);
  EXPECT_FALSE(s.tripped);
  EXPECT_TRUE(s.relay_on[0]);

  // Above 1.15x on load_2 (4.0 * 1.15 = 4.60) -> trips load_2 only and latches.
  in.now_ms = 200;
  in.load_current_a[1] = 4.65f;
  s = engine.evaluate(in);
  EXPECT_TRUE(s.tripped);
  EXPECT_TRUE(s.relay_on[0]);
  EXPECT_FALSE(s.relay_on[1]);
  EXPECT_TRUE(s.relay_on[2]);
  EXPECT_TRUE(s.relay_on[3]);
  EXPECT_TRUE(s.oc_latched[1]);
  EXPECT_EQ(s.load_status[1], LoadStatus::TrippedOverCurrent);
  EXPECT_STREQ(s.reason, "over_current_load_2");

  // Current drops to 0 after relay opens, but latch blocks restore_load.
  in.now_ms = 300;
  in.load_current_a[1] = 0.0f;
  s = engine.evaluate(in);
  EXPECT_TRUE(s.oc_latched[1]);
  EXPECT_FALSE(s.relay_on[1]);

  CommandInput restore = make_cmd("cmd-1", CommandAction::RestoreLoad, "load_2",
                                  1796000000000LL, 1796000005000LL, 5000,
                                  1796000001000LL, true, 300, 305);
  CommandResult ack = engine.apply_command(restore, validator);
  EXPECT_EQ(ack.status, AckStatus::LocalSafetyOverride);
  EXPECT_FALSE(engine.state().relay_on[1]);

  // Explicit fault clear allows subsequent restore_load to succeed.
  EXPECT_TRUE(engine.clear_fault(1));
  CommandInput restore2 = make_cmd("cmd-2", CommandAction::RestoreLoad, "load_2",
                                   1796000002000LL, 1796000007000LL, 5000,
                                   1796000002500LL, true, 400, 405);
  ack = engine.apply_command(restore2, validator);
  EXPECT_EQ(ack.status, AckStatus::Ok);
  EXPECT_TRUE(engine.state().relay_on[1]);
}

void test_total_bus_over_current() {
  SafetyEngine engine;

  // Individual currents below per-load limit, but sum = 2.5 + 3.8 + 3.0 + 1.5 = 10.8 A (>= 10.0 A)
  SensorReadingInput in = healthy_input(100);
  in.load_current_a = {2.5f, 3.8f, 3.0f, 1.5f};
  SafetyState s = engine.evaluate(in);
  EXPECT_TRUE(s.tripped);
  EXPECT_TRUE(s.total_oc_latched);
  EXPECT_TRUE(s.relay_on[0]);   // critical load_1 preserved on first shed
  EXPECT_FALSE(s.relay_on[1]);  // sheddable loads cut
  EXPECT_FALSE(s.relay_on[2]);
  EXPECT_FALSE(s.relay_on[3]);
  EXPECT_STREQ(s.reason, "total_over_current");

  // If sheddable loads are already off and total >= 10.0 A still persists, load_1 is cut too.
  in.now_ms = 200;
  in.load_current_a = {2.4f, 0.0f, 0.0f, 8.0f};
  // Note: load_4 also > 2.3 A so load_4 oc_latched trips, and total = 10.4 A with relays 1..3 off -> cuts load_1.
  s = engine.evaluate(in);
  EXPECT_FALSE(s.relay_on[0]);
  EXPECT_TRUE(s.oc_latched[0]);
}

void test_over_temperature_hysteresis_and_sensor_faults() {
  SafetyEngine engine;
  CommandValidator validator;

  // NaN / Inf / -127 disconnected sentinel (temp_valid=false) must NOT falsely trip over-temp.
  SensorReadingInput in = healthy_input(100);
  in.temperature_c = std::numeric_limits<float>::quiet_NaN();
  in.temp_valid = true;
  SafetyState s = engine.evaluate(in);
  EXPECT_FALSE(s.over_temp_active);
  EXPECT_TRUE(s.relay_on[0]);

  in.now_ms = 200;
  in.temperature_c = 120.0f;
  in.temp_valid = false;
  s = engine.evaluate(in);
  EXPECT_FALSE(s.over_temp_active);

  // Valid >= 75.0 C cuts ALL 4 loads including critical load_1.
  in.now_ms = 300;
  in.temperature_c = 75.0f;
  in.temp_valid = true;
  s = engine.evaluate(in);
  EXPECT_TRUE(s.over_temp_active);
  EXPECT_TRUE(s.tripped);
  EXPECT_STREQ(s.reason, "over_temperature");
  for (size_t i = 0; i < 4; ++i) {
    EXPECT_FALSE(s.relay_on[i]);
    EXPECT_EQ(s.load_status[i], LoadStatus::TrippedOverTemp);
  }

  // Sensor dropout while over-temp is active must fail safe (stay tripped).
  in.now_ms = 400;
  in.temperature_c = -127.0f;
  in.temp_valid = false;
  s = engine.evaluate(in);
  EXPECT_TRUE(s.over_temp_active);
  EXPECT_FALSE(s.relay_on[0]);

  // Cooling to 70.0 C (not < 70.0 C) keeps hysteresis active and blocks restore_load.
  in.now_ms = 500;
  in.temperature_c = 70.0f;
  in.temp_valid = true;
  s = engine.evaluate(in);
  EXPECT_TRUE(s.over_temp_active);
  CommandInput restore = make_cmd("cmd-ot-1", CommandAction::RestoreLoad, "load_1",
                                  1796000000000LL, 1796000005000LL, 5000,
                                  1796000001000LL, true, 500, 505);
  EXPECT_EQ(engine.apply_command(restore, validator).status, AckStatus::LocalSafetyOverride);

  // Cooling below 70.0 C (69.9 C) clears over-temp hysteresis, keeps relays off until restore_load.
  in.now_ms = 600;
  in.temperature_c = 69.9f;
  s = engine.evaluate(in);
  EXPECT_FALSE(s.over_temp_active);
  EXPECT_FALSE(s.relay_on[0]);

  CommandInput restore2 = make_cmd("cmd-ot-2", CommandAction::RestoreLoad, "load_1",
                                   1796000002000LL, 1796000007000LL, 5000,
                                   1796000003000LL, true, 600, 605);
  EXPECT_EQ(engine.apply_command(restore2, validator).status, AckStatus::Ok);
  EXPECT_TRUE(engine.state().relay_on[0]);
}

void test_comm_loss_safe_state_and_wraparound() {
  SafetyEngine engine;
  CommandValidator validator;

  // Shed load_2 explicitly beforehand to verify load_2 state is preserved during comm loss.
  CommandInput shed2 = make_cmd("cmd-shed2", CommandAction::ShedLoad, "load_2",
                                1796000000000LL, 1796000005000LL, 5000,
                                1796000001000LL, true, 100, 105);
  EXPECT_EQ(engine.apply_command(shed2, validator).status, AckStatus::Ok);
  EXPECT_FALSE(engine.state().relay_on[1]);

  // Simulate broker connected at near uint32_t wraparound.
  const uint32_t t0 = 0xFFFFFF00U;
  engine.evaluate(healthy_input(t0, true));

  // Elapsed == 30000 ms across wraparound must NOT trigger comm loss.
  SafetyState s = engine.evaluate(healthy_input(t0 + 30000U, false));
  EXPECT_FALSE(s.comm_loss_active);
  EXPECT_TRUE(s.relay_on[2]);
  EXPECT_TRUE(s.relay_on[3]);

  // Elapsed == 30001 ms triggers comm-loss safe state: sheds load_3 & load_4, keeps load_1 ON, preserves load_2 OFF.
  s = engine.evaluate(healthy_input(t0 + 30001U, false));
  EXPECT_TRUE(s.comm_loss_active);
  EXPECT_TRUE(s.tripped);
  EXPECT_STREQ(s.reason, "comm_loss_safe_state");
  EXPECT_TRUE(s.relay_on[0]);
  EXPECT_FALSE(s.relay_on[1]);
  EXPECT_FALSE(s.relay_on[2]);
  EXPECT_FALSE(s.relay_on[3]);
  EXPECT_EQ(s.load_status[2], LoadStatus::CommLossShed);
  EXPECT_EQ(s.load_status[3], LoadStatus::CommLossShed);

  // Restore load_3 while comm_loss_active -> local_safety_override.
  CommandInput restore3 = make_cmd("cmd-r3", CommandAction::RestoreLoad, "load_3",
                                   1796000002000LL, 1796000007000LL, 5000,
                                   1796000003000LL, true, 1000, 1005);
  EXPECT_EQ(engine.apply_command(restore3, validator).status, AckStatus::LocalSafetyOverride);

  // Reconnect clears comm_loss_active without auto-energizing load_3/load_4; explicit restore succeeds.
  s = engine.evaluate(healthy_input(t0 + 35000U, true));
  EXPECT_FALSE(s.comm_loss_active);
  EXPECT_FALSE(s.relay_on[2]);
  EXPECT_EQ(engine.apply_command(restore3, validator).status, AckStatus::Ok);
  EXPECT_TRUE(engine.state().relay_on[2]);
}

void test_command_validation_and_expiry() {
  SafetyEngine engine;
  CommandValidator validator;

  // Missing cmd_id -> rejected_invalid
  CommandInput bad_id = make_cmd("", CommandAction::Ping, nullptr,
                                 1796000000000LL, 1796000005000LL, 5000,
                                 1796000001000LL, true);
  EXPECT_EQ(engine.apply_command(bad_id, validator).status, AckStatus::RejectedInvalid);

  // Unknown load -> rejected_invalid
  CommandInput bad_load = make_cmd("c1", CommandAction::ShedLoad, "load_9",
                                   1796000000000LL, 1796000005000LL, 5000,
                                   1796000001000LL, true);
  EXPECT_EQ(engine.apply_command(bad_load, validator).status, AckStatus::RejectedInvalid);

  // SNTP expired (now_epoch_ms > expires_at_ms, 64-bit timestamps > 32-bit range)
  CommandInput expired_sntp = make_cmd("c2", CommandAction::ShedLoad, "load_4",
                                       1796000000000LL, 1796000005000LL, 5000,
                                       1796000005001LL, true);
  EXPECT_EQ(engine.apply_command(expired_sntp, validator).status, AckStatus::RejectedExpired);

  // Intrinsic ttl_ms <= 0 -> rejected_expired
  CommandInput bad_ttl = make_cmd("c3", CommandAction::Ping, nullptr,
                                  1796000000000LL, 1796000005000LL, -10,
                                  1796000001000LL, true);
  EXPECT_EQ(engine.apply_command(bad_ttl, validator).status, AckStatus::RejectedExpired);

  // Non-SNTP anchor validation: first valid command anchors broker clock, later expired one rejects.
  validator.reset();
  CommandInput unsynced_ok = make_cmd("c4", CommandAction::Ping, nullptr,
                                      1796000010000LL, 1796000015000LL, 5000,
                                      0, false, 1000, 1010);
  EXPECT_EQ(engine.apply_command(unsynced_ok, validator).status, AckStatus::Ok);

  CommandInput unsynced_stale = make_cmd("c5", CommandAction::ShedLoad, "load_4",
                                         1796000000000LL, 1796000005000LL, 5000,
                                         0, false, 8000, 8010);
  EXPECT_EQ(engine.apply_command(unsynced_stale, validator).status, AckStatus::RejectedExpired);

  // Emergency cutoff latches and blocks restore until clear_all_faults()
  CommandInput ecut = make_cmd("c6", CommandAction::EmergencyCutoff, nullptr,
                               1796000011000LL, 1796000016000LL, 5000,
                               0, false, 2000, 2005);
  EXPECT_EQ(engine.apply_command(ecut, validator).status, AckStatus::Ok);
  for (size_t i = 0; i < 4; ++i) {
    EXPECT_FALSE(engine.state().relay_on[i]);
  }
  CommandInput restore1 = make_cmd("c7", CommandAction::RestoreLoad, "load_1",
                                   1796000012000LL, 1796000017000LL, 5000,
                                   0, false, 3000, 3005);
  EXPECT_EQ(engine.apply_command(restore1, validator).status, AckStatus::LocalSafetyOverride);
  engine.clear_all_faults();
  EXPECT_EQ(engine.apply_command(restore1, validator).status, AckStatus::Ok);
  EXPECT_TRUE(engine.state().relay_on[0]);
}

void test_pre_ntp_clock_anchor_rollover() {
  SafetyEngine engine;
  CommandValidator validator;

  // Anchor pre-NTP clock right before 32-bit millis() wraparound.
  validator.sync_clock_anchor(1796286159000LL, 0xFFFFFFF0U);

  // At 0x00001000U (elapsed = 4112 ms -> est_now = 1796286163112), command expiring at 1796286165000 is valid.
  CommandInput non_expired = make_cmd("cmd-roll-ok", CommandAction::ShedLoad, "load_4",
                                      1796286160000LL, 1796286165000LL, 5000,
                                      0, false, 0x00001000U, 0x00001000U);
  EXPECT_EQ(engine.apply_command(non_expired, validator).status, AckStatus::Ok);
  EXPECT_FALSE(engine.state().relay_on[3]);

  // Re-anchor at 0xFFFFFFF0U and validate an expired command across wraparound at 0x00002705U
  // (elapsed = 10005 ms -> est_now = 1796286169005 > 1796286165000 -> RejectedExpired).
  validator.reset();
  validator.sync_clock_anchor(1796286159000LL, 0xFFFFFFF0U);
  CommandInput expired = make_cmd("cmd-roll-exp", CommandAction::ShedLoad, "load_3",
                                  1796286160000LL, 1796286165000LL, 5000,
                                  0, false, 0x00002700U, 0x00002705U);
  EXPECT_EQ(engine.apply_command(expired, validator).status, AckStatus::RejectedExpired);
  EXPECT_TRUE(engine.state().relay_on[2]);
}

void test_ring_buffer_fifo_and_overwrite() {
  RingBuffer<TelemetrySnapshot, 150> rb;
  EXPECT_EQ(rb.capacity(), size_t{150});
  EXPECT_TRUE(rb.empty());
  EXPECT_FALSE(rb.full());

  TelemetrySnapshot out{};
  EXPECT_FALSE(rb.peek(out));
  EXPECT_FALSE(rb.pop(out));

  // Push 160 items into capacity 150 -> 10 overwritten, oldest remaining seq == 10.
  for (uint32_t i = 0; i < 160; ++i) {
    TelemetrySnapshot snap{};
    snap.seq = i;
    snap.epoch_ms = 1796000000000LL + static_cast<int64_t>(i) * 1000LL;
    snap.total_power_w = 12.0f + static_cast<float>(i);
    rb.push(snap);
  }

  EXPECT_TRUE(rb.full());
  EXPECT_EQ(rb.size(), size_t{150});
  EXPECT_EQ(rb.overwritten_count(), uint32_t{10});

  EXPECT_TRUE(rb.peek(out));
  EXPECT_EQ(out.seq, uint32_t{10});
  EXPECT_EQ(rb.size(), size_t{150});  // peek does not pop

  for (uint32_t expected = 10; expected < 160; ++expected) {
    EXPECT_TRUE(rb.pop(out));
    EXPECT_EQ(out.seq, expected);
  }
  EXPECT_TRUE(rb.empty());
  EXPECT_EQ(rb.size(), size_t{0});
}

void test_running_stats_welford() {
  gridguard::RunningStats stats;
  EXPECT_EQ(stats.count(), uint32_t{0});
  EXPECT_TRUE(std::fabs(stats.mean()) < 1e-6f);
  EXPECT_TRUE(std::fabs(stats.stddev()) < 1e-6f);

  // Non-finite values must be ignored.
  stats.push(std::numeric_limits<float>::quiet_NaN());
  stats.push(std::numeric_limits<float>::infinity());
  EXPECT_EQ(stats.count(), uint32_t{0});

  // Samples: 2, 4, 4, 4, 5, 5, 7, 9 -> mean = 5.0, sample variance = 32/7 = 4.5714285
  const float samples[] = {2.0f, 4.0f, 4.0f, 4.0f, 5.0f, 5.0f, 7.0f, 9.0f};
  for (float v : samples) {
    stats.push(v);
  }
  EXPECT_EQ(stats.count(), uint32_t{8});
  EXPECT_TRUE(std::fabs(stats.mean() - 5.0f) < 1e-4f);
  EXPECT_TRUE(std::fabs(stats.variance() - (32.0f / 7.0f)) < 1e-4f);
  EXPECT_TRUE(std::fabs(stats.stddev() - std::sqrt(32.0f / 7.0f)) < 1e-4f);

  stats.reset();
  EXPECT_EQ(stats.count(), uint32_t{0});
}

}  // namespace

int main() {
  test_per_load_over_current_and_latch();
  test_total_bus_over_current();
  test_over_temperature_hysteresis_and_sensor_faults();
  test_comm_loss_safe_state_and_wraparound();
  test_command_validation_and_expiry();
  test_pre_ntp_clock_anchor_rollover();
  test_ring_buffer_fifo_and_overwrite();
  test_running_stats_welford();

  if (g_failures == 0) {
    std::printf("ALL SAFETY AND RING BUFFER TESTS PASSED\n");
    return 0;
  }
  std::fprintf(stderr, "%d TEST(S) FAILED\n", g_failures);
  return 1;
}
