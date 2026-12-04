from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from app.schemas import (
    CommandAction,
    DiagnosisLabel,
    LoadPolicyConfig,
    NodeStatusPayload,
    PolicyConfig,
    Severity,
    TelemetryPayload,
)


def _coerce_policy_config(policy_config: PolicyConfig | Any | str | Path | None) -> PolicyConfig:
    if policy_config is None:
        default_path = Path("config/policy.yaml")
        if default_path.exists():
            with default_path.open("r", encoding="utf-8") as fh:
                return PolicyConfig.model_validate(yaml.safe_load(fh) or {})
        return PolicyConfig()
    if isinstance(policy_config, PolicyConfig):
        return policy_config
    if hasattr(policy_config, "config") and isinstance(policy_config.config, PolicyConfig):
        return policy_config.config
    if isinstance(policy_config, (str, Path)):
        path = Path(policy_config)
        with path.open("r", encoding="utf-8") as fh:
            return PolicyConfig.model_validate(yaml.safe_load(fh) or {})
    return PolicyConfig.model_validate(policy_config)


class BaselineEvaluation(BaseModel):
    detected: bool
    diagnosis: DiagnosisLabel
    severity: Severity
    recommended_action: CommandAction | None = None
    target_load_id: str | None = None
    reason: str = ""
    verified: bool = False


class ThresholdOnlyBaseline:
    """Naive static-threshold baseline comparator.

    Evaluates only fixed power/current, temperature, vibration, and offline
    thresholds. Intentionally lacks rolling z-scores, rate-of-change detection,
    sensor-dropout checks, multi-fault ambiguity escalation, and recovery
    verification.
    """

    def __init__(
        self,
        policy_config: PolicyConfig | Any | str | Path | None = None,
    ) -> None:
        self.policy: PolicyConfig = _coerce_policy_config(policy_config)
        self._loads_by_id: dict[str, LoadPolicyConfig] = {
            cfg.id: cfg for cfg in self.policy.loads
        }

    def _lowest_priority_active_sheddable(self, telemetry: TelemetryPayload) -> str | None:
        candidates: list[tuple[int, str]] = []
        for load in telemetry.loads:
            if not load.relay_on:
                continue
            cfg = self._loads_by_id.get(load.id)
            if cfg is not None:
                if cfg.critical or not cfg.sheddable:
                    continue
                candidates.append((cfg.priority, load.id))
            elif load.priority > 1:
                candidates.append((load.priority, load.id))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (-item[0], item[1]))
        return candidates[0][1]

    def evaluate_status(self, status: NodeStatusPayload) -> BaselineEvaluation:
        if status.status == "offline":
            return BaselineEvaluation(
                detected=True,
                diagnosis=DiagnosisLabel.NETWORK_LOSS,
                severity=Severity.CRITICAL,
                recommended_action=None,
                target_load_id=None,
                reason=f"Node {status.node} reported offline",
                verified=False,
            )
        return BaselineEvaluation(
            detected=False,
            diagnosis=DiagnosisLabel.NORMAL,
            severity=Severity.INFO,
            reason=f"Node {status.node} online",
            verified=False,
        )

    def check_timeout(self, silence_s: float) -> BaselineEvaluation:
        limit_s = self.policy.thresholds.network_loss_timeout_s
        if silence_s > limit_s:
            return BaselineEvaluation(
                detected=True,
                diagnosis=DiagnosisLabel.NETWORK_LOSS,
                severity=Severity.CRITICAL,
                recommended_action=None,
                target_load_id=None,
                reason=f"Silence {silence_s:.1f}s exceeds static network_loss_timeout_s {limit_s:.1f}s",
                verified=False,
            )
        return BaselineEvaluation(
            detected=False,
            diagnosis=DiagnosisLabel.NORMAL,
            severity=Severity.INFO,
            reason="Telemetry within network timeout",
            verified=False,
        )

    def evaluate_telemetry(self, telemetry: TelemetryPayload) -> BaselineEvaluation:
        cap_w = self.policy.total_power_cap_w
        over_current_loads: list[str] = []
        for load in telemetry.loads:
            cfg = self._loads_by_id.get(load.id)
            if cfg is not None and load.relay_on and load.current_a > cfg.max_current_a:
                over_current_loads.append(load.id)

        # 1. Static power cap / per-load current cap
        if telemetry.total_power_w > cap_w or over_current_loads:
            target = self._lowest_priority_active_sheddable(telemetry)
            is_critical = telemetry.total_power_w >= cap_w * 1.15
            return BaselineEvaluation(
                detected=True,
                diagnosis=DiagnosisLabel.OVERLOAD,
                severity=Severity.CRITICAL if is_critical else Severity.WARNING,
                recommended_action=CommandAction.SHED_LOAD if target else None,
                target_load_id=target,
                reason=(
                    f"Static power {telemetry.total_power_w:.1f}W > cap {cap_w:.1f}W"
                    if telemetry.total_power_w > cap_w
                    else f"Static over-current on {', '.join(over_current_loads)}"
                ),
                verified=False,
            )

        # 2. Static temperature warn / critical (ignores temperature_c is None)
        if telemetry.temperature_c is not None:
            warn_c = self.policy.thresholds.temperature_warn_c
            crit_c = self.policy.thresholds.temperature_critical_c
            if telemetry.temperature_c >= crit_c:
                return BaselineEvaluation(
                    detected=True,
                    diagnosis=DiagnosisLabel.OVERHEATING,
                    severity=Severity.CRITICAL,
                    recommended_action=CommandAction.EMERGENCY_CUTOFF,
                    target_load_id=None,
                    reason=f"Static temperature {telemetry.temperature_c:.1f}C >= critical {crit_c:.1f}C",
                    verified=False,
                )
            if telemetry.temperature_c >= warn_c:
                target = self._lowest_priority_active_sheddable(telemetry)
                return BaselineEvaluation(
                    detected=True,
                    diagnosis=DiagnosisLabel.OVERHEATING,
                    severity=Severity.WARNING,
                    recommended_action=CommandAction.SHED_LOAD if target else None,
                    target_load_id=target,
                    reason=f"Static temperature {telemetry.temperature_c:.1f}C >= warn {warn_c:.1f}C",
                    verified=False,
                )

        # 3. Static vibration RMS warn / critical (ignores vibration.valid & stuck-zero)
        rms_g = telemetry.vibration.rms_g
        vib_warn = self.policy.thresholds.vibration_rms_warn_g
        vib_crit = self.policy.thresholds.vibration_rms_critical_g
        if rms_g >= vib_warn:
            motor_active = any(
                load.id == "load_2" and load.relay_on for load in telemetry.loads
            )
            target = "load_2" if motor_active else self._lowest_priority_active_sheddable(telemetry)
            return BaselineEvaluation(
                detected=True,
                diagnosis=DiagnosisLabel.ROTOR_IMBALANCE,
                severity=Severity.CRITICAL if rms_g >= vib_crit else Severity.WARNING,
                recommended_action=CommandAction.SHED_LOAD if target else None,
                target_load_id=target,
                reason=f"Static vibration {rms_g:.3f}g >= warn {vib_warn:.3f}g",
                verified=False,
            )

        return BaselineEvaluation(
            detected=False,
            diagnosis=DiagnosisLabel.NORMAL,
            severity=Severity.INFO,
            recommended_action=None,
            target_load_id=None,
            reason="All readings within static thresholds",
            verified=False,
        )

    def evaluate(
        self,
        telemetry: TelemetryPayload | None = None,
        *,
        status: NodeStatusPayload | None = None,
        silence_s: float = 0.0,
    ) -> BaselineEvaluation:
        if status is not None and status.status == "offline":
            return self.evaluate_status(status)
        if telemetry is None:
            return self.check_timeout(silence_s)
        return self.evaluate_telemetry(telemetry)
