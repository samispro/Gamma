from __future__ import annotations

from pathlib import Path

import pytest

from app.anomaly_detector import DetectorConfig, RollingBaselineAnomalyDetector
from app.policy_engine import PolicyEngine
from app.schemas import DiagnosisLabel, Severity, TelemetryPayload


def _write_test_policy(tmp_path: Path) -> PolicyEngine:
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(
        """
total_power_cap_w: 100.0
quiet_hours:
  enabled: false
  start: "22:00"
  end: "06:00"
  timezone: "UTC"
  power_cap_w: 75.0
  restricted_loads: ["load_3", "load_4"]
loads:
  - id: "load_1"
    name: "Cooling Fan"
    priority: 1
    max_current_a: 2.5
    sheddable: false
    critical: true
  - id: "load_2"
    name: "Primary Motor"
    priority: 2
    max_current_a: 4.0
    sheddable: true
    critical: false
  - id: "load_3"
    name: "Aux Heater"
    priority: 3
    max_current_a: 3.5
    sheddable: true
    critical: false
  - id: "load_4"
    name: "Workshop Lamp"
    priority: 4
    max_current_a: 2.0
    sheddable: true
    critical: false
thresholds:
  temperature_warn_c: 60.0
  temperature_critical_c: 75.0
  vibration_rms_warn_g: 0.35
  vibration_rms_critical_g: 0.70
  sensor_dropout_timeout_s: 10.0
  network_loss_timeout_s: 30.0
approval:
  timeout_seconds: 15
  safe_default_action: "shed_lowest_priority"
""".strip(),
        encoding="utf-8",
    )
    return PolicyEngine(policy_file)


def _make_telemetry(
    *,
    node: str = "sim-01",
    source: str = "simulator",
    seq: int = 1,
    epoch_ms: int = 1_700_000_000_000,
    total_power_w: float = 48.0,
    temperature_c: float | None = 28.0,
    rms_g: float = 0.05,
    peak_g: float = 0.10,
    vib_valid: bool = True,
    motor_relay_on: bool = True,
    motor_current_a: float = 2.0,
    motor_status: str = "on",
    local_tripped: bool = False,
    local_reason: str = "",
) -> TelemetryPayload:
    return TelemetryPayload.model_validate(
        {
            "schema_version": "1.0",
            "site": "lab1",
            "node": node,
            "source": source,
            "ts": "2026-12-03T08:00:00Z",
            "epoch_ms": epoch_ms,
            "seq": seq,
            "buffered": False,
            "total_power_w": total_power_w,
            "bus_voltage_v": 12.0,
            "temperature_c": temperature_c,
            "vibration": {
                "rms_g": rms_g,
                "peak_g": peak_g,
                "dominant_freq_hz": 50.0 if vib_valid else 0.0,
                "sample_rate_hz": 800.0,
                "valid": vib_valid,
            },
            "loads": [
                {
                    "id": "load_1",
                    "name": "Cooling Fan",
                    "priority": 1,
                    "voltage_v": 12.0,
                    "current_a": 1.0,
                    "power_w": 12.0,
                    "relay_on": True,
                    "status": "on",
                },
                {
                    "id": "load_2",
                    "name": "Primary Motor",
                    "priority": 2,
                    "voltage_v": 12.0,
                    "current_a": motor_current_a,
                    "power_w": round(12.0 * motor_current_a, 2),
                    "relay_on": motor_relay_on,
                    "status": motor_status,
                },
                {
                    "id": "load_3",
                    "name": "Aux Heater",
                    "priority": 3,
                    "voltage_v": 12.0,
                    "current_a": 0.5,
                    "power_w": 6.0,
                    "relay_on": True,
                    "status": "on",
                },
                {
                    "id": "load_4",
                    "name": "Workshop Lamp",
                    "priority": 4,
                    "voltage_v": 12.0,
                    "current_a": 0.5,
                    "power_w": 6.0,
                    "relay_on": True,
                    "status": "on",
                },
            ],
            "local_safety": {"tripped": local_tripped, "reason": local_reason},
        }
    )


def _warmup(
    detector: RollingBaselineAnomalyDetector,
    policy: PolicyEngine,
    count: int = 12,
) -> None:
    base_ms = 1_700_000_000_000
    for i in range(count):
        res = detector.evaluate_telemetry(
            _make_telemetry(seq=i + 1, epoch_ms=base_ms + i * 1000),
            policy,
            now_mono=100.0 + i,
        )
        assert res.detected is False
        assert res.diagnosis == DiagnosisLabel.NORMAL


def test_warmup_and_zero_variance_min_std_safety(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector(DetectorConfig(min_warmup_samples=10))

    for i in range(9):
        res = detector.evaluate_telemetry(
            _make_telemetry(seq=i + 1, epoch_ms=1_700_000_000_000 + i * 1000),
            policy,
            now_mono=10.0 + i,
        )
        assert res.detected is False
        assert res.warmup_complete is False

    res_10 = detector.evaluate_telemetry(
        _make_telemetry(seq=10, epoch_ms=1_700_000_009_000),
        policy,
        now_mono=19.0,
    )
    assert res_10.detected is False
    assert res_10.warmup_complete is True
    assert res_10.baseline_stats["temperature_c"]["std"] >= 0.3
    assert res_10.baseline_stats["vibration_rms_g"]["std"] >= 0.01


def test_anti_baseline_poisoning_preserves_clean_stats(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()
    _warmup(detector, policy, count=12)

    for j in range(5):
        spike = _make_telemetry(
            seq=20 + j,
            epoch_ms=1_700_000_020_000 + j * 1000,
            total_power_w=135.0,
            temperature_c=82.0,
            rms_g=0.90,
            peak_g=1.80,
        )
        res = detector.evaluate_telemetry(spike, policy, now_mono=120.0 + j)
        assert res.detected is True

    snap = detector.get_baseline_snapshot("sim-01")
    assert snap["total_power_w"]["mean"] == pytest.approx(48.0, abs=0.5)
    assert snap["temperature_c"]["mean"] == pytest.approx(28.0, abs=0.5)
    assert snap["vibration_rms_g"]["mean"] == pytest.approx(0.05, abs=0.01)


def test_overload_detection_positive_and_negative(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()
    _warmup(detector, policy, count=12)

    # Normal load under cap -> no overload
    normal = detector.evaluate_telemetry(
        _make_telemetry(seq=15, epoch_ms=1_700_000_015_000, total_power_w=62.0),
        policy,
        now_mono=115.0,
    )
    assert normal.detected is False

    # Statistical surge approaching cap (92W > 90% of 100W cap, z >> 3)
    surge = detector.evaluate_telemetry(
        _make_telemetry(seq=16, epoch_ms=1_700_000_016_000, total_power_w=92.0),
        policy,
        now_mono=116.0,
    )
    assert surge.detected is True
    assert surge.diagnosis == DiagnosisLabel.OVERLOAD

    # Hard cap breach + per-load overcurrent
    over = detector.evaluate_telemetry(
        _make_telemetry(
            seq=17,
            epoch_ms=1_700_000_017_000,
            total_power_w=120.0,
            motor_current_a=4.8,
        ),
        policy,
        now_mono=117.0,
    )
    assert over.detected is True
    assert over.diagnosis == DiagnosisLabel.OVERLOAD
    assert over.severity == Severity.CRITICAL


def test_rotor_imbalance_statistical_and_threshold(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()
    _warmup(detector, policy, count=12)

    # Slight jitter should not trigger
    ok = detector.evaluate_telemetry(
        _make_telemetry(seq=15, epoch_ms=1_700_000_015_000, rms_g=0.06, peak_g=0.12),
        policy,
        now_mono=115.0,
    )
    assert ok.detected is False

    # Statistical imbalance surge below static 0.35 warn threshold
    stat_imb = detector.evaluate_telemetry(
        _make_telemetry(seq=16, epoch_ms=1_700_000_016_000, rms_g=0.22, peak_g=0.45),
        policy,
        now_mono=116.0,
    )
    assert stat_imb.detected is True
    assert stat_imb.diagnosis == DiagnosisLabel.ROTOR_IMBALANCE
    assert stat_imb.severity == Severity.WARNING

    # Critical threshold
    crit_imb = detector.evaluate_telemetry(
        _make_telemetry(seq=17, epoch_ms=1_700_000_017_000, rms_g=0.80, peak_g=1.60),
        policy,
        now_mono=117.0,
    )
    assert crit_imb.detected is True
    assert crit_imb.diagnosis == DiagnosisLabel.ROTOR_IMBALANCE
    assert crit_imb.severity == Severity.CRITICAL


def test_overheating_statistical_rate_and_threshold(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()
    _warmup(detector, policy, count=12)

    # Mild ambient shift -> normal
    ok = detector.evaluate_telemetry(
        _make_telemetry(seq=15, epoch_ms=1_700_000_015_000, temperature_c=29.2),
        policy,
        now_mono=115.0,
    )
    assert ok.detected is False

    # Rapid thermal spike (+14C in 1s) caught by rolling z-score + rate-of-change
    spike = detector.evaluate_telemetry(
        _make_telemetry(seq=16, epoch_ms=1_700_000_016_000, temperature_c=42.0),
        policy,
        now_mono=116.0,
    )
    assert spike.detected is True
    assert spike.diagnosis == DiagnosisLabel.OVERHEATING
    assert spike.severity == Severity.WARNING
    assert spike.rate_of_change["temperature_c_per_s"] >= 10.0

    # Critical thermal threshold works even on cold detector
    cold_detector = RollingBaselineAnomalyDetector()
    crit = cold_detector.evaluate_telemetry(
        _make_telemetry(seq=1, temperature_c=76.0),
        policy,
        now_mono=1.0,
    )
    assert crit.detected is True
    assert crit.diagnosis == DiagnosisLabel.OVERHEATING
    assert crit.severity == Severity.CRITICAL


def test_sensor_dropout_variants_and_negative_controls(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()

    # Null temperature -> sensor_dropout
    null_temp = detector.evaluate_telemetry(
        _make_telemetry(seq=1, temperature_c=None),
        policy,
        now_mono=1.0,
    )
    assert null_temp.detected is True
    assert null_temp.diagnosis == DiagnosisLabel.SENSOR_DROPOUT

    # Vibration valid=False -> sensor_dropout
    bad_vib = detector.evaluate_telemetry(
        _make_telemetry(seq=2, vib_valid=False, rms_g=0.0, peak_g=0.0),
        policy,
        now_mono=2.0,
    )
    assert bad_vib.detected is True
    assert bad_vib.diagnosis == DiagnosisLabel.SENSOR_DROPOUT

    # Load sensor_error -> sensor_dropout
    err_load = detector.evaluate_telemetry(
        _make_telemetry(seq=3, motor_status="sensor_error"),
        policy,
        now_mono=3.0,
    )
    assert err_load.detected is True
    assert err_load.diagnosis == DiagnosisLabel.SENSOR_DROPOUT

    # Zero vibration while motor OFF -> NOT sensor_dropout
    for i in range(4):
        off_res = detector.evaluate_telemetry(
            _make_telemetry(
                seq=10 + i,
                rms_g=0.0,
                peak_g=0.0,
                motor_relay_on=False,
                motor_current_a=0.0,
                motor_status="off",
            ),
            policy,
            now_mono=10.0 + i,
        )
        assert off_res.detected is False

    # Zero vibration for 3 ticks while motor IS running -> sensor_dropout
    for i in range(2):
        r = detector.evaluate_telemetry(
            _make_telemetry(
                seq=20 + i,
                rms_g=0.0,
                peak_g=0.0,
                motor_relay_on=True,
                motor_current_a=1.8,
            ),
            policy,
            now_mono=20.0 + i,
        )
        assert r.detected is False
    stuck = detector.evaluate_telemetry(
        _make_telemetry(
            seq=22,
            rms_g=0.0,
            peak_g=0.0,
            motor_relay_on=True,
            motor_current_a=1.8,
        ),
        policy,
        now_mono=22.0,
    )
    assert stuck.detected is True
    assert stuck.diagnosis == DiagnosisLabel.SENSOR_DROPOUT


def test_network_loss_status_and_timeout(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()

    detector.evaluate_telemetry(_make_telemetry(node="esp32-01", source="esp32"), policy, now_mono=100.0)
    assert detector.check_timeouts("esp32-01", policy, now_mono=110.0) is None

    timeout_res = detector.check_timeouts("esp32-01", policy, now_mono=135.0)
    assert timeout_res is not None
    assert timeout_res.detected is True
    assert timeout_res.diagnosis == DiagnosisLabel.NETWORK_LOSS
    assert timeout_res.severity == Severity.CRITICAL

    # Should not emit duplicate timeout until node recovers
    assert detector.check_timeouts("esp32-01", policy, now_mono=140.0) is None

    # LWT offline status
    from app.schemas import NodeStatusPayload

    online = detector.evaluate_status(
        "esp32-01",
        NodeStatusPayload(node="esp32-01", status="online", firmware_version="1.0.0"),
        now_mono=150.0,
    )
    assert online is None

    offline = detector.evaluate_status(
        "esp32-01",
        NodeStatusPayload(node="esp32-01", status="offline", ts=0),
        now_mono=155.0,
    )
    assert offline is not None
    assert offline.detected is True
    assert offline.diagnosis == DiagnosisLabel.NETWORK_LOSS


def test_multi_fault_ambiguity_flag(tmp_path: Path) -> None:
    policy = _write_test_policy(tmp_path)
    detector = RollingBaselineAnomalyDetector()
    _warmup(detector, policy, count=12)

    multi = detector.evaluate_telemetry(
        _make_telemetry(
            seq=20,
            epoch_ms=1_700_000_020_000,
            temperature_c=78.0,
            rms_g=0.75,
            peak_g=1.40,
        ),
        policy,
        now_mono=120.0,
    )
    assert multi.detected is True
    assert multi.is_ambiguous is True
    assert len(multi.findings) >= 2
    assert multi.confidence < 0.75
