from datetime import datetime, timezone
from pathlib import Path

from app.policy_engine import PolicyEngine
from app.schemas import (
    CommandAction,
    LoadTelemetryPayload,
    LocalSafetyPayload,
    TelemetryPayload,
    VibrationPayload,
)

POLICY_PATH = Path(__file__).resolve().parent.parent / "config" / "policy.yaml"


def _make_telemetry(
    *,
    total_power_w: float = 65.0,
    temperature_c: float | None = 32.0,
    tripped: bool = False,
    load_states: dict[str, tuple[float, bool, str]] | None = None,
) -> TelemetryPayload:
    defaults = {
        "load_1": (1.0, True, "ok"),
        "load_2": (2.0, True, "ok"),
        "load_3": (1.5, True, "ok"),
        "load_4": (0.9, True, "ok"),
    }
    if load_states:
        defaults.update(load_states)

    specs = [
        ("load_1", "Cooling Fan", 1),
        ("load_2", "Primary Motor", 2),
        ("load_3", "Aux Heater", 3),
        ("load_4", "Workshop Lamp", 4),
    ]
    loads = []
    for load_id, name, priority in specs:
        current_a, relay_on, status = defaults[load_id]
        voltage_v = 12.0
        power_w = round(voltage_v * current_a, 2) if relay_on else 0.0
        loads.append(
            LoadTelemetryPayload(
                id=load_id,
                name=name,
                priority=priority,
                voltage_v=voltage_v,
                current_a=current_a if relay_on else 0.0,
                power_w=power_w,
                relay_on=relay_on,
                status=status,
            )
        )

    return TelemetryPayload(
        site="lab1",
        node="sim-01",
        source="simulator",
        ts="2026-12-03T12:00:00Z",
        epoch_ms=1796299200000,
        seq=1,
        total_power_w=total_power_w,
        bus_voltage_v=12.0,
        temperature_c=temperature_c,
        vibration=VibrationPayload(
            rms_g=0.08,
            peak_g=0.20,
            dominant_freq_hz=50.0,
            sample_rate_hz=800.0,
            valid=True,
        ),
        loads=loads,
        local_safety=LocalSafetyPayload(tripped=tripped, reason="over_temp" if tripped else ""),
    )


def test_loads_canonical_policy_yaml() -> None:
    engine = PolicyEngine(POLICY_PATH)
    cfg = engine.config

    assert cfg.total_power_cap_w == 100.0
    assert len(cfg.loads) == 4
    load_1 = engine.get_load_config("load_1")
    assert load_1 is not None
    assert load_1.critical is True
    assert load_1.sheddable is False
    assert load_1.max_current_a == 2.5
    assert cfg.approval.timeout_seconds == 15
    assert cfg.approval.safe_default_action == "shed_lowest_priority"


def test_quiet_hours_overnight_same_day_and_timezone(tmp_path: Path) -> None:
    engine = PolicyEngine(POLICY_PATH)

    assert engine.is_quiet_hours(datetime(2026, 12, 3, 22, 0, tzinfo=timezone.utc)) is True
    assert engine.is_quiet_hours(datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc)) is True
    assert engine.is_quiet_hours(datetime(2026, 12, 4, 5, 59, tzinfo=timezone.utc)) is True
    assert engine.is_quiet_hours(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)) is False
    assert engine.is_quiet_hours(datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)) is False

    assert engine.effective_power_cap_w(datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)) == 75.0
    assert engine.effective_power_cap_w(datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)) == 100.0

    # Same-day window in Asia/Kolkata (UTC+05:30)
    custom_yaml = tmp_path / "policy_ist.yaml"
    custom_yaml.write_text(
        """
total_power_cap_w: 100.0
quiet_hours:
  enabled: true
  start: "09:00"
  end: "17:00"
  timezone: "Asia/Kolkata"
  power_cap_w: 60.0
  restricted_loads: ["load_4"]
loads: []
""",
        encoding="utf-8",
    )
    ist_engine = PolicyEngine(custom_yaml)
    # 04:00 UTC == 09:30 IST (inside 09:00-17:00)
    assert ist_engine.is_quiet_hours(datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)) is True
    # 12:00 UTC == 17:30 IST (outside 09:00-17:00)
    assert ist_engine.is_quiet_hours(datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)) is False


def test_evaluate_telemetry_compliant_outside_quiet_hours() -> None:
    engine = PolicyEngine(POLICY_PATH)
    telem = _make_telemetry(total_power_w=64.8)
    daytime = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    ev = engine.evaluate_telemetry(telem, now=daytime)
    assert ev.compliant is True
    assert ev.quiet_hours_active is False
    assert ev.effective_power_cap_w == 100.0
    assert ev.violations == []
    assert ev.recommended_actions == []


def test_evaluate_telemetry_overload_sheds_lowest_priority_first() -> None:
    engine = PolicyEngine(POLICY_PATH)
    # Load powers: load_1=12W, load_2=48W (4.0A), load_3=36W (3.0A), load_4=24W (2.0A) -> sum 120W
    telem = _make_telemetry(
        total_power_w=120.0,
        load_states={
            "load_1": (1.0, True, "ok"),
            "load_2": (4.0, True, "ok"),
            "load_3": (3.0, True, "ok"),
            "load_4": (2.0, True, "ok"),
        },
    )
    daytime = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    ev = engine.evaluate_telemetry(telem, now=daytime)
    assert ev.compliant is False
    assert any(v.code == "POWER_CAP_EXCEEDED" for v in ev.violations)
    # Shedding load_4 (24W) brings 120W -> 96W <= 100W, so only load_4 should be recommended
    assert len(ev.recommended_actions) == 1
    assert ev.recommended_actions[0].action == CommandAction.SHED_LOAD
    assert ev.recommended_actions[0].target_load_id == "load_4"

    # Larger overload (135W): shedding load_4 (24W) leaves 111W > 100W -> must also shed load_3
    telem_big = _make_telemetry(
        total_power_w=135.0,
        load_states={
            "load_1": (1.0, True, "ok"),
            "load_2": (4.0, True, "ok"),
            "load_3": (3.0, True, "ok"),
            "load_4": (2.0, True, "ok"),
        },
    )
    ev_big = engine.evaluate_telemetry(telem_big, now=daytime)
    targets = [act.target_load_id for act in ev_big.recommended_actions]
    assert targets == ["load_4", "load_3"]
    assert "load_1" not in targets


def test_evaluate_telemetry_over_current_and_quiet_hours() -> None:
    engine = PolicyEngine(POLICY_PATH)
    telem = _make_telemetry(
        total_power_w=82.0,
        load_states={
            "load_1": (1.0, True, "ok"),
            "load_2": (4.5, True, "over_current"),  # max_current_a=4.0
            "load_3": (1.5, True, "ok"),
            "load_4": (0.8, True, "ok"),
        },
    )
    quiet_time = datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc)

    ev = engine.evaluate_telemetry(telem, now=quiet_time)
    assert ev.compliant is False
    assert ev.quiet_hours_active is True
    assert ev.effective_power_cap_w == 75.0
    codes = {v.code for v in ev.violations}
    assert "OVER_CURRENT" in codes
    assert "QUIET_HOURS_RESTRICTED_LOAD" in codes
    assert "QUIET_HOURS_POWER_CAP_EXCEEDED" in codes
    shed_targets = {a.target_load_id for a in ev.recommended_actions}
    assert {"load_2", "load_3", "load_4"}.issubset(shed_targets)


def test_validate_action_blocks_critical_and_priority_violations() -> None:
    engine = PolicyEngine(POLICY_PATH)
    daytime = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    telem_all_on = _make_telemetry(total_power_w=80.0)

    # Critical / non-sheddable load_1 must always be blocked
    crit_decision = engine.validate_action(
        CommandAction.SHED_LOAD, target_load_id="load_1", telemetry=telem_all_on, now=daytime
    )
    assert crit_decision.allowed is False
    assert "CRITICAL_LOAD_PROTECTED" in crit_decision.violated_rules
    assert "NON_SHEDDABLE_LOAD" in crit_decision.violated_rules

    # Shedding priority-2 load_2 while load_3/load_4 are still ON and load_2 is normal -> blocked
    prio_decision = engine.validate_action(
        CommandAction.SHED_LOAD, target_load_id="load_2", telemetry=telem_all_on, now=daytime
    )
    assert prio_decision.allowed is False
    assert "PRIORITY_ORDER_VIOLATION" in prio_decision.violated_rules

    # Shedding load_2 IS allowed if load_2 itself is over-current
    telem_l2_oc = _make_telemetry(
        total_power_w=90.0,
        load_states={"load_2": (4.6, True, "over_current")},
    )
    oc_decision = engine.validate_action(
        CommandAction.SHED_LOAD, target_load_id="load_2", telemetry=telem_l2_oc, now=daytime
    )
    assert oc_decision.allowed is True

    # Shedding load_2 is also allowed once load_3 and load_4 are already OFF
    telem_lower_off = _make_telemetry(
        total_power_w=48.0,
        load_states={"load_3": (0.0, False, "shed"), "load_4": (0.0, False, "shed")},
    )
    ok_decision = engine.validate_action(
        CommandAction.SHED_LOAD, target_load_id="load_2", telemetry=telem_lower_off, now=daytime
    )
    assert ok_decision.allowed is True

    # Shedding a quiet-hours restricted load (load_3) is allowed during quiet hours even if load_4 is ON
    quiet_time = datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)
    qh_shed = engine.validate_action(
        CommandAction.SHED_LOAD, target_load_id="load_3", telemetry=telem_all_on, now=quiet_time
    )
    assert qh_shed.allowed is True


def test_validate_action_blocks_restore_on_quiet_hours_safety_or_cap() -> None:
    engine = PolicyEngine(POLICY_PATH)
    daytime = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    quiet_time = datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)

    telem_safe_low = _make_telemetry(
        total_power_w=45.0,
        load_states={"load_3": (0.0, False, "shed")},
    )
    # Restricted load cannot be restored during quiet hours
    qh_decision = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_safe_low, now=quiet_time
    )
    assert qh_decision.allowed is False
    assert "QUIET_HOURS_RESTRICTED_LOAD" in qh_decision.violated_rules

    # Allowed during daytime when under cap and healthy
    day_ok = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_safe_low, now=daytime
    )
    assert day_ok.allowed is True

    # Blocked when local safety tripped
    telem_tripped = _make_telemetry(
        total_power_w=45.0,
        tripped=True,
        load_states={"load_3": (0.0, False, "shed")},
    )
    trip_decision = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_tripped, now=daytime
    )
    assert trip_decision.allowed is False
    assert "LOCAL_SAFETY_TRIPPED" in trip_decision.violated_rules

    # Blocked when total power is already at or above cap
    telem_at_cap = _make_telemetry(
        total_power_w=100.0,
        load_states={"load_3": (0.0, False, "shed")},
    )
    cap_decision = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_at_cap, now=daytime
    )
    assert cap_decision.allowed is False
    assert "POWER_CAP_WOULD_EXCEED" in cap_decision.violated_rules

    # Blocked when near cap and restoring shed load (power_w=0.0) would conservatively exceed cap
    telem_near_cap = _make_telemetry(
        total_power_w=80.0,
        load_states={"load_3": (0.0, False, "shed")},
    )
    near_cap_decision = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_near_cap, now=daytime
    )
    assert near_cap_decision.allowed is False
    assert "POWER_CAP_WOULD_EXCEED" in near_cap_decision.violated_rules

    # Blocked when shed load has sub-watt INA219 noise (relay_on=False, power_w < 1.0) -> uses rated_w
    telem_subwatt_noise = _make_telemetry(
        total_power_w=80.0,
        load_states={"load_3": (0.02, False, "shed")},
    )
    # Manually set sub-watt residual power_w (< 1.0W) with relay_on=False
    for item in telem_subwatt_noise.loads:
        if item.id == "load_3":
            item.power_w = 0.25
    subwatt_decision = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_subwatt_noise, now=daytime
    )
    assert subwatt_decision.allowed is False
    assert "POWER_CAP_WOULD_EXCEED" in subwatt_decision.violated_rules

    # Blocked when target_telem is omitted (target_telem is None) -> uses rated_w conservatively
    telem_omitted = _make_telemetry(total_power_w=80.0)
    telem_omitted.loads = [item for item in telem_omitted.loads if item.id != "load_3"]
    omitted_decision = engine.validate_action(
        CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_omitted, now=daytime
    )
    assert omitted_decision.allowed is False
    assert "POWER_CAP_WOULD_EXCEED" in omitted_decision.violated_rules

    # Blocked for firmware/detector fault statuses
    for fault_status in ("tripped_over_current", "tripped_over_temp", "sensor_error"):
        telem_fault = _make_telemetry(
            total_power_w=40.0,
            load_states={"load_3": (0.0, False, fault_status)},
        )
        fault_decision = engine.validate_action(
            CommandAction.RESTORE_LOAD, target_load_id="load_3", telemetry=telem_fault, now=daytime
        )
        assert fault_decision.allowed is False
        assert "LOAD_IN_FAULT_STATE" in fault_decision.violated_rules


def test_validate_action_ping_emergency_and_invalid_inputs() -> None:
    engine = PolicyEngine(POLICY_PATH)
    assert engine.validate_action(CommandAction.PING).allowed is True
    assert engine.validate_action(CommandAction.EMERGENCY_CUTOFF).allowed is True

    missing_target = engine.validate_action(CommandAction.SHED_LOAD, target_load_id=None)
    assert missing_target.allowed is False
    assert "MISSING_TARGET_LOAD" in missing_target.violated_rules

    unknown_target = engine.validate_action(CommandAction.SHED_LOAD, target_load_id="load_99")
    assert unknown_target.allowed is False
    assert "UNKNOWN_LOAD" in unknown_target.violated_rules

    invalid_cmd = engine.validate_action("not_a_real_action")
    assert invalid_cmd.allowed is False
    assert "INVALID_ACTION" in invalid_cmd.violated_rules


def test_reload_updates_policy_dynamically(tmp_path: Path) -> None:
    policy_file = tmp_path / "dynamic_policy.yaml"
    policy_file.write_text("total_power_cap_w: 100.0\n", encoding="utf-8")
    engine = PolicyEngine(policy_file)
    assert engine.effective_power_cap_w() == 100.0

    policy_file.write_text("total_power_cap_w: 140.0\n", encoding="utf-8")
    engine.reload()
    assert engine.effective_power_cap_w() == 140.0
