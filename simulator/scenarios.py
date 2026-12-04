from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

SCENARIO_NAMES: tuple[str, ...] = (
    "normal",
    "overload",
    "rotor_imbalance",
    "overheating",
    "sensor_dropout",
    "network_loss",
    "ambiguous_escalation",
)

ScenarioName = Literal[
    "normal",
    "overload",
    "rotor_imbalance",
    "overheating",
    "sensor_dropout",
    "network_loss",
    "ambiguous_escalation",
]


@dataclass(frozen=True)
class ScenarioProfile:
    name: str
    description: str
    expected_diagnosis: str
    warmup_ticks: int = 12
    outage_ticks: int = 8
    requires_action: bool = False


SCENARIO_PROFILES: dict[str, ScenarioProfile] = {
    "normal": ScenarioProfile(
        name="normal",
        description="Nominal 4-load operation within power cap, thermal, and vibration baselines.",
        expected_diagnosis="normal",
        warmup_ticks=12,
        requires_action=False,
    ),
    "overload": ScenarioProfile(
        name="overload",
        description="Gradual multi-load current ramp pushing total power above 100W policy cap.",
        expected_diagnosis="overload",
        warmup_ticks=12,
        requires_action=True,
    ),
    "rotor_imbalance": ScenarioProfile(
        name="rotor_imbalance",
        description="Primary motor (load_2) mechanical imbalance causing rising RMS vibration and 100Hz harmonic.",
        expected_diagnosis="rotor_imbalance",
        warmup_ticks=12,
        requires_action=True,
    ),
    "overheating": ScenarioProfile(
        name="overheating",
        description="Rapid thermal climb approaching and exceeding 60C warn and 75C critical thresholds.",
        expected_diagnosis="overheating",
        warmup_ticks=12,
        requires_action=True,
    ),
    "sensor_dropout": ScenarioProfile(
        name="sensor_dropout",
        description="DS18B20 temperature dropout (null) and MPU6050 invalid/zeroed vibration while motor stays active.",
        expected_diagnosis="sensor_dropout",
        warmup_ticks=12,
        requires_action=False,
    ),
    "network_loss": ScenarioProfile(
        name="network_loss",
        description="MQTT LWT offline disconnect with telemetry suppression and optional buffered replay on reconnect.",
        expected_diagnosis="network_loss",
        warmup_ticks=12,
        outage_ticks=8,
        requires_action=False,
    ),
    "ambiguous_escalation": ScenarioProfile(
        name="ambiguous_escalation",
        description="Simultaneous thermal, vibration, and borderline power anomalies requiring uncertain escalation.",
        expected_diagnosis="uncertain, escalate",
        warmup_ticks=12,
        requires_action=True,
    ),
}


def validate_scenario_name(scenario: str) -> str:
    normalized = scenario.strip().lower()
    if normalized not in SCENARIO_PROFILES:
        raise ValueError(
            f"Unknown scenario {scenario!r}. Valid scenarios: {', '.join(SCENARIO_NAMES)}"
        )
    return normalized


def get_scenario_profile(scenario: str) -> ScenarioProfile:
    normalized = validate_scenario_name(scenario)
    return SCENARIO_PROFILES[normalized]


@dataclass
class ScenarioStepReadings:
    load_currents_a: dict[str, float]
    bus_voltage_v: float
    temperature_c: float | None
    vib_rms_g: float
    vib_peak_g: float
    vib_dominant_freq_hz: float
    vib_valid: bool
    offline: bool = False
    reconnected: bool = False


def compute_nominal_readings(tick: int) -> ScenarioStepReadings:
    """Deterministic warmup / normal baseline (~64.8W, ~29C, ~0.055g)."""
    ripple = math.sin(tick * 0.65)
    currents = {
        "load_1": round(1.0 + 0.015 * ripple, 3),
        "load_2": round(2.0 + 0.03 * math.cos(tick * 0.5), 3),
        "load_3": round(1.5 + 0.02 * ripple, 3),
        "load_4": round(0.9 + 0.015 * math.sin(tick * 0.4), 3),
    }
    temp_c = round(29.0 + 0.25 * math.sin(tick * 0.45), 2)
    rms_g = round(0.055 + 0.004 * math.sin(tick * 0.8), 4)
    peak_g = round(0.115 + 0.008 * math.cos(tick * 0.8), 4)
    return ScenarioStepReadings(
        load_currents_a=currents,
        bus_voltage_v=12.0,
        temperature_c=temp_c,
        vib_rms_g=rms_g,
        vib_peak_g=peak_g,
        vib_dominant_freq_hz=50.0,
        vib_valid=True,
    )


def compute_fault_readings(
    scenario: str,
    fault_tick: int,
    *,
    relay_states: dict[str, bool],
    current_temp_c: float,
    outage_ticks: int = 8,
) -> ScenarioStepReadings:
    """Compute physical sensor readings for tick >= fault_start_tick."""
    normalized = validate_scenario_name(scenario)
    base = compute_nominal_readings(fault_tick)
    k = max(0, fault_tick)

    if normalized == "normal":
        return base

    if normalized == "overload":
        # Smooth 3-step ramp: 93.0W (z-score early detection) -> 108.0W -> 118.8W
        if k == 0:
            currents = {"load_1": 1.10, "load_2": 2.90, "load_3": 2.30, "load_4": 1.45}
        elif k == 1:
            currents = {"load_1": 1.15, "load_2": 3.45, "load_3": 2.80, "load_4": 1.60}
        else:
            currents = {"load_1": 1.20, "load_2": 3.80, "load_3": 3.20, "load_4": 1.70}
        return ScenarioStepReadings(
            load_currents_a=currents,
            bus_voltage_v=12.0,
            temperature_c=round(30.2 + min(k, 5) * 0.4, 2),
            vib_rms_g=base.vib_rms_g,
            vib_peak_g=base.vib_peak_g,
            vib_dominant_freq_hz=50.0,
            vib_valid=True,
        )

    if normalized == "rotor_imbalance":
        motor_on = relay_states.get("load_2", True)
        if motor_on:
            rms_schedule = (0.22, 0.30, 0.44, 0.58)
            peak_schedule = (0.45, 0.62, 0.92, 1.25)
            idx = min(k, len(rms_schedule) - 1)
            rms_g = rms_schedule[idx]
            peak_g = peak_schedule[idx]
            freq_hz = 100.0
            motor_current = 2.40
        else:
            rms_g = 0.03
            peak_g = 0.06
            freq_hz = 0.0
            motor_current = 0.0
        currents = dict(base.load_currents_a)
        currents["load_2"] = motor_current
        return ScenarioStepReadings(
            load_currents_a=currents,
            bus_voltage_v=12.0,
            temperature_c=round(31.0 if motor_on else 29.2, 2),
            vib_rms_g=rms_g,
            vib_peak_g=peak_g,
            vib_dominant_freq_hz=freq_hz,
            vib_valid=True,
        )

    if normalized == "overheating":
        sheddable_off_count = sum(
            1 for lid in ("load_2", "load_3", "load_4") if not relay_states.get(lid, True)
        )
        if sheddable_off_count == 0:
            temp_schedule = (36.0, 43.5, 52.0, 61.5, 69.0, 76.0)
            if k < len(temp_schedule):
                next_temp = temp_schedule[k]
            else:
                next_temp = min(78.0, current_temp_c + 2.5)
        else:
            # Cooling response when sheddable loads are shed while Cooling Fan (load_1) stays ON
            cooling_rate = 2.5 + 1.0 * max(0, sheddable_off_count - 1)
            if not relay_states.get("load_1", True):
                cooling_rate = max(1.0, cooling_rate - 1.0)
            next_temp = max(29.0, round(current_temp_c - cooling_rate, 2))
        return ScenarioStepReadings(
            load_currents_a=base.load_currents_a,
            bus_voltage_v=12.0,
            temperature_c=round(next_temp, 2),
            vib_rms_g=base.vib_rms_g,
            vib_peak_g=base.vib_peak_g,
            vib_dominant_freq_hz=50.0,
            vib_valid=True,
        )

    if normalized == "sensor_dropout":
        return ScenarioStepReadings(
            load_currents_a=base.load_currents_a,
            bus_voltage_v=12.0,
            temperature_c=None,
            vib_rms_g=0.0,
            vib_peak_g=0.0,
            vib_dominant_freq_hz=0.0,
            vib_valid=False,
        )

    if normalized == "network_loss":
        if k < outage_ticks:
            return ScenarioStepReadings(
                load_currents_a=base.load_currents_a,
                bus_voltage_v=12.0,
                temperature_c=base.temperature_c,
                vib_rms_g=base.vib_rms_g,
                vib_peak_g=base.vib_peak_g,
                vib_dominant_freq_hz=base.vib_dominant_freq_hz,
                vib_valid=True,
                offline=True,
                reconnected=False,
            )
        return ScenarioStepReadings(
            load_currents_a=base.load_currents_a,
            bus_voltage_v=12.0,
            temperature_c=base.temperature_c,
            vib_rms_g=base.vib_rms_g,
            vib_peak_g=base.vib_peak_g,
            vib_dominant_freq_hz=base.vib_dominant_freq_hz,
            vib_valid=True,
            offline=False,
            reconnected=(k == outage_ticks),
        )

    # ambiguous_escalation: simultaneous high temperature + high vibration + borderline power
    sheddable_off_count = sum(
        1 for lid in ("load_2", "load_3", "load_4") if not relay_states.get(lid, True)
    )
    if sheddable_off_count == 0:
        temp_schedule = (66.0, 70.0, 73.5, 76.0)
        next_temp = temp_schedule[min(k, len(temp_schedule) - 1)]
    else:
        next_temp = max(29.0, round(current_temp_c - (2.5 + 1.0 * (sheddable_off_count - 1)), 2))

    if relay_states.get("load_2", True):
        vib_schedule = (0.48, 0.56, 0.64, 0.72)
        peak_schedule = (0.95, 1.12, 1.28, 1.45)
        idx = min(k, len(vib_schedule) - 1)
        rms_g = vib_schedule[idx]
        peak_g = peak_schedule[idx]
        freq_hz = 85.0
    else:
        rms_g = 0.03
        peak_g = 0.06
        freq_hz = 0.0

    currents = {"load_1": 1.10, "load_2": 3.10, "load_3": 2.15, "load_4": 1.50}
    return ScenarioStepReadings(
        load_currents_a=currents,
        bus_voltage_v=12.0,
        temperature_c=round(next_temp, 2),
        vib_rms_g=rms_g,
        vib_peak_g=peak_g,
        vib_dominant_freq_hz=freq_hz,
        vib_valid=True,
    )
