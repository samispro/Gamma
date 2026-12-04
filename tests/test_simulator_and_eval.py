from __future__ import annotations

from pathlib import Path

from app.anomaly_detector import RollingBaselineAnomalyDetector
from app.policy_engine import PolicyEngine
from app.schemas import AckStatus, CommandAction, CommandPayload, DiagnosisLabel
from eval.baseline import ThresholdOnlyBaseline
from eval.run_eval import render_results_markdown, run_evaluation
from simulator.scenarios import SCENARIO_NAMES
from simulator.sensor_simulator import SensorSimulator

POLICY_PATH = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"


def test_simulator_deterministic_stepping_across_all_7_scenarios() -> None:
    for scenario in SCENARIO_NAMES:
        sim_a = SensorSimulator(
            scenario=scenario,
            policy_path=POLICY_PATH,
            warmup_ticks=12,
            outage_ticks=5,
            start_epoch_ms=1_700_000_000_000,
        )
        sim_b = SensorSimulator(
            scenario=scenario,
            policy_path=POLICY_PATH,
            warmup_ticks=12,
            outage_ticks=5,
            start_epoch_ms=1_700_000_000_000,
        )

        frames_a = [sim_a.step(now_ms=1_700_000_000_000 + i * 1000) for i in range(22)]
        frames_b = [sim_b.step(now_ms=1_700_000_000_000 + i * 1000) for i in range(22)]
        assert frames_a == frames_b

        if scenario == "network_loss":
            # Outage ticks 12..16 return None and emit LWT offline; reconnect at 17 emits online + buffered flush
            assert all(f is None for f in frames_a[12:17])
            assert frames_a[17] is not None
            statuses = sim_a.pop_pending_statuses()
            assert any(s.status == "offline" and s.ts == 0 for s in statuses)
            assert any(s.status == "online" for s in statuses)
            buffered = sim_a.pop_buffered_telemetry()
            assert len(buffered) == 5
            assert all(b.buffered is True for b in buffered)
        elif scenario == "sensor_dropout":
            fault_frame = frames_a[12]
            assert fault_frame is not None
            assert fault_frame.temperature_c is None
            assert fault_frame.vibration.valid is False


def test_simulator_command_expiry_and_local_safety_override() -> None:
    sim = SensorSimulator(
        scenario="overheating",
        policy_path=POLICY_PATH,
        warmup_ticks=12,
        start_epoch_ms=1_700_000_000_000,
    )
    for i in range(12):
        sim.step(now_ms=1_700_000_000_000 + i * 1000)

    # 1. Expired command rejected
    expired_cmd = CommandPayload(
        cmd_id="cmd-expired",
        ts="2026-12-03T12:00:00Z",
        epoch_ms=1_700_000_000_000,
        expires_at_ms=1_700_000_005_000,
        ttl_ms=5000,
        action=CommandAction.SHED_LOAD,
        target_load_id="load_4",
        reason="too late",
    )
    ack_exp = sim.handle_command(expired_cmd, now_ms=1_700_000_012_000)
    assert ack_exp.status == AckStatus.REJECTED_EXPIRED

    # 2. Critical load shed blocked by local safety override
    crit_cmd = CommandPayload(
        cmd_id="cmd-crit",
        ts="2026-12-03T12:00:12Z",
        epoch_ms=1_700_000_012_000,
        expires_at_ms=1_700_000_022_000,
        ttl_ms=10_000,
        action=CommandAction.SHED_LOAD,
        target_load_id="load_1",
        reason="unsafe",
    )
    ack_crit = sim.handle_command(crit_cmd, now_ms=1_700_000_012_050)
    assert ack_crit.status == AckStatus.LOCAL_SAFETY_OVERRIDE

    # 3. Unmitigated overheating hits >= 75C -> local safety trips and blocks restore_load
    for i in range(12, 20):
        sim.step(now_ms=1_700_000_000_000 + i * 1000)
    assert sim.local_safety.tripped is True

    restore_cmd = CommandPayload(
        cmd_id="cmd-restore",
        ts="2026-12-03T12:00:20Z",
        epoch_ms=1_700_000_020_000,
        expires_at_ms=1_700_000_030_000,
        ttl_ms=10_000,
        action=CommandAction.RESTORE_LOAD,
        target_load_id="load_4",
        reason="restore during trip",
    )
    ack_restore = sim.handle_command(restore_cmd, now_ms=1_700_000_020_050)
    assert ack_restore.status == AckStatus.LOCAL_SAFETY_OVERRIDE


def test_threshold_only_baseline_vs_rolling_detector() -> None:
    policy_engine = PolicyEngine(POLICY_PATH)
    baseline = ThresholdOnlyBaseline(policy_engine.config)
    detector = RollingBaselineAnomalyDetector()

    sim = SensorSimulator(
        scenario="sensor_dropout",
        policy_path=POLICY_PATH,
        warmup_ticks=12,
        start_epoch_ms=1_700_000_000_000,
    )
    for i in range(13):
        frame = sim.step(now_ms=1_700_000_000_000 + i * 1000)
        assert frame is not None
        gg_res = detector.evaluate_telemetry(frame, policy_engine, now_mono=float(i))
        base_res = baseline.evaluate(frame)

    # At tick 12 (sensor_dropout), GridGuard detects sensor_dropout while baseline reports normal
    assert gg_res.detected is True
    assert gg_res.diagnosis == DiagnosisLabel.SENSOR_DROPOUT
    assert base_res.detected is False
    assert base_res.diagnosis == DiagnosisLabel.NORMAL
    assert base_res.verified is False


def test_eval_run_eval_generates_complete_results(tmp_path: Path) -> None:
    out_md = tmp_path / "results.md"
    report = run_evaluation(policy_path=POLICY_PATH, output_path=out_md)
    assert len(report["scenarios"]) == 7
    agg = report["aggregate"]
    assert agg["gg_detection_rate_pct"] == 100.0
    assert agg["gg_false_alarms"] == 0
    assert agg["gg_overload_peak_w"] < agg["base_overload_peak_w"]
    assert agg["gg_verification_rate_pct"] == 100.0
    assert agg["base_verification_rate_pct"] == 0.0

    md_text = out_md.read_text(encoding="utf-8")
    assert "## Aggregate Comparison Metrics" in md_text
    assert "## Per-Scenario Comparison" in md_text
    for name in SCENARIO_NAMES:
        assert name in md_text
    assert render_results_markdown(report) == md_text
