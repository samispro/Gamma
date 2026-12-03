from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from app.policy_engine import PolicyEngine
from app.schemas import (
    AnomalyResult,
    DiagnosisLabel,
    NodeStatusPayload,
    Severity,
    TelemetryPayload,
)
from app.stream import utc_now_iso

DIAGNOSIS_PRIORITY: dict[str, int] = {
    DiagnosisLabel.NETWORK_LOSS.value: 5,
    DiagnosisLabel.SENSOR_DROPOUT.value: 4,
    DiagnosisLabel.OVERHEATING.value: 3,
    DiagnosisLabel.ROTOR_IMBALANCE.value: 2,
    DiagnosisLabel.OVERLOAD.value: 1,
    DiagnosisLabel.NORMAL.value: 0,
}

SEVERITY_RANK: dict[str, int] = {
    Severity.CRITICAL.value: 2,
    Severity.WARNING.value: 1,
    Severity.INFO.value: 0,
}


@dataclass
class DetectorConfig:
    window_size: int = 30
    min_warmup_samples: int = 10
    z_threshold: float = 3.0
    min_std: dict[str, float] = field(
        default_factory=lambda: {
            "total_power_w": 1.5,
            "vibration_rms_g": 0.01,
            "vibration_peak_g": 0.02,
            "temperature_c": 0.3,
            "current_a": 0.05,
        }
    )
    motor_zero_vib_streak_threshold: int = 3


@dataclass
class NodeWindowState:
    total_power_w: deque[float]
    vibration_rms_g: deque[float]
    vibration_peak_g: deque[float]
    temperature_c: deque[float]
    last_seen_mono: float | None = None
    last_valid_sensor_mono: float | None = None
    last_temp_c: float | None = None
    last_temp_epoch_ms: int | None = None
    last_temp_mono: float | None = None
    last_power_w: float | None = None
    last_power_epoch_ms: int | None = None
    last_power_mono: float | None = None
    last_rms_g: float | None = None
    last_rms_epoch_ms: int | None = None
    last_rms_mono: float | None = None
    motor_zero_vib_streak: int = 0
    offline: bool = False
    network_loss_alerted: bool = False
    last_seq: int | None = None


def _compute_mean_std(values: deque[float], min_std: float) -> tuple[float, float]:
    n = len(values)
    if n == 0:
        return 0.0, min_std
    mean = sum(values) / n
    if n < 2:
        return mean, min_std
    variance = sum((x - mean) ** 2 for x in values) / (n - 1)
    std = max(math.sqrt(max(variance, 0.0)), min_std)
    return mean, std


def _compute_dt_seconds(
    prev_epoch_ms: int | None,
    curr_epoch_ms: int,
    prev_mono: float | None,
    curr_mono: float,
) -> float | None:
    if prev_epoch_ms is not None and curr_epoch_ms > prev_epoch_ms:
        return (curr_epoch_ms - prev_epoch_ms) / 1000.0
    if prev_mono is not None and curr_mono > prev_mono:
        return curr_mono - prev_mono
    return None


def _is_valid_temperature(temp_c: float | None) -> bool:
    if temp_c is None:
        return False
    return math.isfinite(temp_c) and -55.0 <= temp_c <= 150.0


def _is_valid_vibration(payload: TelemetryPayload) -> bool:
    vib = payload.vibration
    if not vib.valid:
        return False
    return (
        math.isfinite(vib.rms_g)
        and math.isfinite(vib.peak_g)
        and math.isfinite(vib.dominant_freq_hz)
        and math.isfinite(vib.sample_rate_hz)
        and vib.rms_g >= 0.0
        and vib.peak_g >= 0.0
    )


class RollingBaselineAnomalyDetector:
    """Statistical rolling-baseline + hybrid safety threshold anomaly detector."""

    def __init__(self, config: DetectorConfig | None = None) -> None:
        self.config = config or DetectorConfig()
        self._states: dict[str, NodeWindowState] = {}
        self._lock = threading.Lock()

    def _get_or_create_state(self, node: str) -> NodeWindowState:
        state = self._states.get(node)
        if state is None:
            w = self.config.window_size
            state = NodeWindowState(
                total_power_w=deque(maxlen=w),
                vibration_rms_g=deque(maxlen=w),
                vibration_peak_g=deque(maxlen=w),
                temperature_c=deque(maxlen=w),
            )
            self._states[node] = state
        return state

    def reset_node(self, node: str | None = None) -> None:
        with self._lock:
            if node is None:
                self._states.clear()
            else:
                self._states.pop(node, None)

    def get_baseline_snapshot(self, node: str) -> dict[str, dict[str, float]]:
        with self._lock:
            state = self._states.get(node)
            if state is None:
                return {}
            return self._build_baseline_stats(state)

    def _build_baseline_stats(self, state: NodeWindowState) -> dict[str, dict[str, float]]:
        stats: dict[str, dict[str, float]] = {}
        for metric, series in (
            ("total_power_w", state.total_power_w),
            ("vibration_rms_g", state.vibration_rms_g),
            ("vibration_peak_g", state.vibration_peak_g),
            ("temperature_c", state.temperature_c),
        ):
            min_s = self.config.min_std.get(metric, 0.01)
            mean, std = _compute_mean_std(series, min_s)
            stats[metric] = {
                "mean": round(mean, 4),
                "std": round(std, 4),
                "count": float(len(series)),
            }
        return stats

    def evaluate_telemetry(
        self,
        payload: TelemetryPayload,
        policy_engine: PolicyEngine,
        now_mono: float | None = None,
    ) -> AnomalyResult:
        mono = now_mono if now_mono is not None else time.monotonic()

        with self._lock:
            state = self._get_or_create_state(payload.node)
            state.last_seen_mono = mono
            state.offline = False
            state.network_loss_alerted = False
            state.last_seq = payload.seq

            thresholds = policy_engine.config.thresholds
            effective_cap_w = policy_engine.effective_power_cap_w()

            baseline_stats = self._build_baseline_stats(state)
            z_scores: dict[str, float] = {}
            rate_of_change: dict[str, float] = {}
            findings: list[dict[str, Any]] = []

            # Compute pre-admission z-scores and rates of change
            power_n = len(state.total_power_w)
            power_mean, power_std = _compute_mean_std(
                state.total_power_w, self.config.min_std.get("total_power_w", 1.5)
            )
            if power_n > 0:
                z_scores["total_power_w"] = round(
                    (payload.total_power_w - power_mean) / power_std, 3
                )
            power_dt = _compute_dt_seconds(
                state.last_power_epoch_ms, payload.epoch_ms, state.last_power_mono, mono
            )
            if state.last_power_w is not None and power_dt is not None and power_dt > 0:
                rate_of_change["total_power_w_per_s"] = round(
                    (payload.total_power_w - state.last_power_w) / power_dt, 4
                )

            temp_valid = _is_valid_temperature(payload.temperature_c)
            temp_n = len(state.temperature_c)
            temp_mean, temp_std = _compute_mean_std(
                state.temperature_c, self.config.min_std.get("temperature_c", 0.3)
            )
            temp_z = 0.0
            temp_rate = 0.0
            if temp_valid and payload.temperature_c is not None:
                if temp_n > 0:
                    temp_z = (payload.temperature_c - temp_mean) / temp_std
                    z_scores["temperature_c"] = round(temp_z, 3)
                temp_dt = _compute_dt_seconds(
                    state.last_temp_epoch_ms, payload.epoch_ms, state.last_temp_mono, mono
                )
                if state.last_temp_c is not None and temp_dt is not None and temp_dt > 0:
                    temp_rate = (payload.temperature_c - state.last_temp_c) / temp_dt
                    rate_of_change["temperature_c_per_s"] = round(temp_rate, 4)

            vib_valid = _is_valid_vibration(payload)
            vib_n = len(state.vibration_rms_g)
            vib_mean, vib_std = _compute_mean_std(
                state.vibration_rms_g, self.config.min_std.get("vibration_rms_g", 0.01)
            )
            vib_z = 0.0
            if vib_valid:
                if vib_n > 0:
                    vib_z = (payload.vibration.rms_g - vib_mean) / vib_std
                    z_scores["vibration_rms_g"] = round(vib_z, 3)
                peak_mean, peak_std = _compute_mean_std(
                    state.vibration_peak_g,
                    self.config.min_std.get("vibration_peak_g", 0.02),
                )
                if len(state.vibration_peak_g) > 0:
                    z_scores["vibration_peak_g"] = round(
                        (payload.vibration.peak_g - peak_mean) / peak_std, 3
                    )
                rms_dt = _compute_dt_seconds(
                    state.last_rms_epoch_ms, payload.epoch_ms, state.last_rms_mono, mono
                )
                if state.last_rms_g is not None and rms_dt is not None and rms_dt > 0:
                    rate_of_change["vibration_rms_g_per_s"] = round(
                        (payload.vibration.rms_g - state.last_rms_g) / rms_dt, 4
                    )

            # 1. Sensor Dropout checks
            dropout_reasons: list[str] = []
            if not temp_valid:
                dropout_reasons.append("temperature_c missing or out of range")
            if not vib_valid:
                dropout_reasons.append("vibration sensor reported invalid")

            sensor_err_loads = [
                load.id for load in payload.loads if load.status == "sensor_error"
            ]
            if sensor_err_loads:
                dropout_reasons.append(
                    f"load sensor_error on {', '.join(sensor_err_loads)}"
                )

            motor_running = any(
                (load.id == "load_2" or "motor" in load.name.lower())
                and load.relay_on
                and load.current_a > 0.3
                for load in payload.loads
            )
            if motor_running and vib_valid and payload.vibration.rms_g == 0.0:
                state.motor_zero_vib_streak += 1
            else:
                state.motor_zero_vib_streak = 0

            if state.motor_zero_vib_streak >= self.config.motor_zero_vib_streak_threshold:
                dropout_reasons.append(
                    f"vibration rms_g stuck at 0.0 for {state.motor_zero_vib_streak} ticks while motor running"
                )

            if dropout_reasons:
                dropout_severity = (
                    Severity.CRITICAL
                    if (not temp_valid and not vib_valid) or len(sensor_err_loads) >= 2
                    else Severity.WARNING
                )
                findings.append(
                    {
                        "diagnosis": DiagnosisLabel.SENSOR_DROPOUT.value,
                        "severity": dropout_severity.value,
                        "confidence": 0.94,
                        "reason": "; ".join(dropout_reasons),
                    }
                )
            else:
                state.last_valid_sensor_mono = mono

            # 2. Overheating checks
            overheat_fault = False
            if temp_valid and payload.temperature_c is not None:
                temp_c = payload.temperature_c
                over_temp_tripped = (
                    payload.local_safety.tripped
                    and "temp" in payload.local_safety.reason.lower()
                ) or any(load.status == "tripped_over_temp" for load in payload.loads)

                if temp_c >= thresholds.temperature_critical_c or over_temp_tripped:
                    overheat_fault = True
                    findings.append(
                        {
                            "diagnosis": DiagnosisLabel.OVERHEATING.value,
                            "severity": Severity.CRITICAL.value,
                            "confidence": 0.96,
                            "reason": (
                                f"Critical temperature {temp_c:.1f}C >= "
                                f"{thresholds.temperature_critical_c:.1f}C"
                            ),
                        }
                    )
                elif temp_c >= thresholds.temperature_warn_c:
                    overheat_fault = True
                    findings.append(
                        {
                            "diagnosis": DiagnosisLabel.OVERHEATING.value,
                            "severity": Severity.WARNING.value,
                            "confidence": 0.88,
                            "reason": (
                                f"High temperature {temp_c:.1f}C >= "
                                f"{thresholds.temperature_warn_c:.1f}C"
                            ),
                        }
                    )
                elif (
                    temp_n >= self.config.min_warmup_samples
                    and temp_z >= self.config.z_threshold
                    and (temp_c - temp_mean) >= 5.0
                    and (temp_rate >= 0.4 or (temp_c - temp_mean) >= 10.0)
                ):
                    overheat_fault = True
                    findings.append(
                        {
                            "diagnosis": DiagnosisLabel.OVERHEATING.value,
                            "severity": Severity.WARNING.value,
                            "confidence": 0.86,
                            "reason": (
                                f"Statistical temperature spike {temp_c:.1f}C "
                                f"(baseline {temp_mean:.1f}C, z={temp_z:.2f}, rate={temp_rate:.2f}C/s)"
                            ),
                        }
                    )

            # 3. Rotor Imbalance checks
            vib_fault = False
            if vib_valid:
                rms_g = payload.vibration.rms_g
                if rms_g >= thresholds.vibration_rms_critical_g:
                    vib_fault = True
                    findings.append(
                        {
                            "diagnosis": DiagnosisLabel.ROTOR_IMBALANCE.value,
                            "severity": Severity.CRITICAL.value,
                            "confidence": 0.95,
                            "reason": (
                                f"Critical vibration {rms_g:.3f}g >= "
                                f"{thresholds.vibration_rms_critical_g:.3f}g "
                                f"(freq={payload.vibration.dominant_freq_hz:.1f}Hz)"
                            ),
                        }
                    )
                elif rms_g >= thresholds.vibration_rms_warn_g:
                    vib_fault = True
                    findings.append(
                        {
                            "diagnosis": DiagnosisLabel.ROTOR_IMBALANCE.value,
                            "severity": Severity.WARNING.value,
                            "confidence": 0.88,
                            "reason": (
                                f"Elevated vibration {rms_g:.3f}g >= "
                                f"{thresholds.vibration_rms_warn_g:.3f}g"
                            ),
                        }
                    )
                elif (
                    vib_n >= self.config.min_warmup_samples
                    and vib_z >= self.config.z_threshold
                    and (rms_g - vib_mean) >= 0.05
                    and rms_g >= vib_mean * 1.8
                ):
                    vib_fault = True
                    findings.append(
                        {
                            "diagnosis": DiagnosisLabel.ROTOR_IMBALANCE.value,
                            "severity": Severity.WARNING.value,
                            "confidence": 0.85,
                            "reason": (
                                f"Statistical vibration surge {rms_g:.3f}g "
                                f"(baseline {vib_mean:.3f}g, z={vib_z:.2f})"
                            ),
                        }
                    )

            # 4. Overload checks
            overload_fault = False
            overcurrent_loads: list[tuple[str, float, float]] = []
            for load in payload.loads:
                load_cfg = policy_engine.get_load_config(load.id)
                if load_cfg is not None and load.current_a > load_cfg.max_current_a:
                    overcurrent_loads.append(
                        (load.id, load.current_a, load_cfg.max_current_a)
                    )

            overcurrent_tripped = (
                payload.local_safety.tripped
                and any(
                    kw in payload.local_safety.reason.lower()
                    for kw in ("current", "overload", "power")
                )
            ) or any(load.status == "tripped_over_current" for load in payload.loads)

            if payload.total_power_w > effective_cap_w or overcurrent_loads or overcurrent_tripped:
                overload_fault = True
                is_critical_overload = (
                    payload.total_power_w >= effective_cap_w * 1.15
                    or overcurrent_tripped
                    or any(curr >= limit * 1.15 for _, curr, limit in overcurrent_loads)
                )
                reasons: list[str] = []
                if payload.total_power_w > effective_cap_w:
                    reasons.append(
                        f"total power {payload.total_power_w:.1f}W > cap {effective_cap_w:.1f}W"
                    )
                if overcurrent_loads:
                    reasons.append(
                        "over-current on "
                        + ", ".join(
                            f"{lid} ({curr:.2f}A>{lim:.2f}A)"
                            for lid, curr, lim in overcurrent_loads
                        )
                    )
                if overcurrent_tripped and not reasons:
                    reasons.append(f"local safety tripped: {payload.local_safety.reason}")

                findings.append(
                    {
                        "diagnosis": DiagnosisLabel.OVERLOAD.value,
                        "severity": (
                            Severity.CRITICAL.value
                            if is_critical_overload
                            else Severity.WARNING.value
                        ),
                        "confidence": 0.96 if is_critical_overload else 0.89,
                        "reason": "; ".join(reasons),
                    }
                )
            elif (
                power_n >= self.config.min_warmup_samples
                and z_scores.get("total_power_w", 0.0) >= self.config.z_threshold
                and payload.total_power_w >= effective_cap_w * 0.90
                and (payload.total_power_w - power_mean) >= 10.0
            ):
                overload_fault = True
                findings.append(
                    {
                        "diagnosis": DiagnosisLabel.OVERLOAD.value,
                        "severity": Severity.WARNING.value,
                        "confidence": 0.83,
                        "reason": (
                            f"Statistical power surge {payload.total_power_w:.1f}W "
                            f"(baseline {power_mean:.1f}W, z={z_scores['total_power_w']:.2f})"
                        ),
                    }
                )

            # Update tracking timestamps for rate-of-change
            state.last_power_w = payload.total_power_w
            state.last_power_epoch_ms = payload.epoch_ms
            state.last_power_mono = mono
            if temp_valid and payload.temperature_c is not None:
                state.last_temp_c = payload.temperature_c
                state.last_temp_epoch_ms = payload.epoch_ms
                state.last_temp_mono = mono
            if vib_valid:
                state.last_rms_g = payload.vibration.rms_g
                state.last_rms_epoch_ms = payload.epoch_ms
                state.last_rms_mono = mono

            # 5. Anti-Baseline-Poisoning: only admit clean samples to rolling windows
            if not overload_fault and not payload.local_safety.tripped:
                state.total_power_w.append(payload.total_power_w)
            if (
                vib_valid
                and not vib_fault
                and not (motor_running and payload.vibration.rms_g == 0.0)
            ):
                state.vibration_rms_g.append(payload.vibration.rms_g)
                state.vibration_peak_g.append(payload.vibration.peak_g)
            if temp_valid and payload.temperature_c is not None and not overheat_fault:
                state.temperature_c.append(payload.temperature_c)

            warmup_complete = (
                len(state.total_power_w) >= self.config.min_warmup_samples
            )

            if not findings:
                return AnomalyResult(
                    detected=False,
                    diagnosis=DiagnosisLabel.NORMAL,
                    confidence=0.95 if warmup_complete else 0.85,
                    severity=Severity.INFO,
                    summary="Telemetry within rolling baseline and policy limits",
                    evidence_timestamps=[payload.ts],
                    z_scores=z_scores,
                    baseline_stats=baseline_stats,
                    rate_of_change=rate_of_change,
                    findings=[],
                    is_ambiguous=False,
                    warmup_complete=warmup_complete,
                )

            findings.sort(
                key=lambda f: (
                    -SEVERITY_RANK.get(f["severity"], 0),
                    -DIAGNOSIS_PRIORITY.get(f["diagnosis"], 0),
                )
            )
            primary = findings[0]
            distinct_diagnoses = {f["diagnosis"] for f in findings}
            is_ambiguous = len(distinct_diagnoses) >= 2
            confidence = float(primary["confidence"])
            if is_ambiguous:
                confidence = min(confidence, 0.68)

            summary = "; ".join(f["reason"] for f in findings)
            return AnomalyResult(
                detected=True,
                diagnosis=DiagnosisLabel(primary["diagnosis"]),
                confidence=round(confidence, 3),
                severity=Severity(primary["severity"]),
                summary=summary,
                evidence_timestamps=[payload.ts],
                z_scores=z_scores,
                baseline_stats=baseline_stats,
                rate_of_change=rate_of_change,
                findings=findings,
                is_ambiguous=is_ambiguous,
                warmup_complete=warmup_complete,
            )

    def evaluate_status(
        self,
        node: str,
        status_payload: NodeStatusPayload,
        now_mono: float | None = None,
    ) -> AnomalyResult | None:
        mono = now_mono if now_mono is not None else time.monotonic()
        with self._lock:
            state = self._get_or_create_state(node)
            if status_payload.status == "offline":
                state.offline = True
                state.network_loss_alerted = True
                return AnomalyResult(
                    detected=True,
                    diagnosis=DiagnosisLabel.NETWORK_LOSS,
                    confidence=0.98,
                    severity=Severity.CRITICAL,
                    summary=f"Node {node} reported offline (MQTT LWT)",
                    evidence_timestamps=[utc_now_iso()],
                    z_scores={},
                    baseline_stats=self._build_baseline_stats(state),
                    rate_of_change={},
                    findings=[
                        {
                            "diagnosis": DiagnosisLabel.NETWORK_LOSS.value,
                            "severity": Severity.CRITICAL.value,
                            "confidence": 0.98,
                            "reason": f"Node {node} status offline via LWT",
                        }
                    ],
                    is_ambiguous=False,
                    warmup_complete=len(state.total_power_w) >= self.config.min_warmup_samples,
                )

            state.offline = False
            state.network_loss_alerted = False
            state.last_seen_mono = mono
            return None

    def check_timeouts(
        self,
        active_node: str,
        policy_engine: PolicyEngine,
        now_mono: float | None = None,
    ) -> AnomalyResult | None:
        mono = now_mono if now_mono is not None else time.monotonic()
        timeout_s = policy_engine.config.thresholds.network_loss_timeout_s

        with self._lock:
            state = self._states.get(active_node)
            if state is None or state.last_seen_mono is None:
                return None
            if state.network_loss_alerted:
                return None

            elapsed = mono - state.last_seen_mono
            if elapsed > timeout_s:
                state.offline = True
                state.network_loss_alerted = True
                return AnomalyResult(
                    detected=True,
                    diagnosis=DiagnosisLabel.NETWORK_LOSS,
                    confidence=0.95,
                    severity=Severity.CRITICAL,
                    summary=(
                        f"Node {active_node} telemetry timeout: silent for "
                        f"{elapsed:.1f}s (threshold {timeout_s:.1f}s)"
                    ),
                    evidence_timestamps=[utc_now_iso()],
                    z_scores={},
                    baseline_stats=self._build_baseline_stats(state),
                    rate_of_change={},
                    findings=[
                        {
                            "diagnosis": DiagnosisLabel.NETWORK_LOSS.value,
                            "severity": Severity.CRITICAL.value,
                            "confidence": 0.95,
                            "reason": (
                                f"No telemetry from {active_node} for {elapsed:.1f}s"
                            ),
                        }
                    ],
                    is_ambiguous=False,
                    warmup_complete=len(state.total_power_w) >= self.config.min_warmup_samples,
                )
            return None
