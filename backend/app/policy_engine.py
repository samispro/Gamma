from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from app.config import get_settings
from app.schemas import (
    BranchConfig,
    CircuitUpdateRequest,
    CommandAction,
    LoadPolicyConfig,
    PolicyConfig,
    PolicyDecision,
    PolicyEvaluation,
    PolicyViolation,
    ProposedAction,
    TelemetryPayload,
)


class TopologyConflictError(ValueError):
    """Raised when adding a branch or circuit with an ID that already exists."""


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time string: {value!r}")
    hour = int(parts[0])
    minute = int(parts[1])
    return time(hour=hour, minute=minute)


class PolicyEngine:
    def __init__(self, policy_path: str | Path | None = None) -> None:
        self._policy_path = Path(policy_path or get_settings().policy_path)
        self._config: PolicyConfig
        self._loads_by_id: dict[str, LoadPolicyConfig] = {}
        self._branches_by_id: dict[str, BranchConfig] = {}
        self.reload(self._policy_path)

    @property
    def config(self) -> PolicyConfig:
        return self._config

    def reload(self, policy_path: str | Path | None = None) -> PolicyConfig:
        if policy_path is not None:
            self._policy_path = Path(policy_path)
        if not self._policy_path.exists():
            raise FileNotFoundError(f"Policy YAML not found: {self._policy_path}")

        with self._policy_path.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}

        cfg = PolicyConfig.model_validate(raw)
        # Validate timezone and HH:MM strings upfront
        ZoneInfo(cfg.quiet_hours.timezone)
        _parse_hhmm(cfg.quiet_hours.start)
        _parse_hhmm(cfg.quiet_hours.end)

        self._config = cfg
        self._loads_by_id = {load.id: load for load in cfg.loads}
        self._branches_by_id = {branch.id: branch for branch in cfg.branches}
        return self._config

    def get_load_config(self, load_id: str) -> LoadPolicyConfig | None:
        return self._loads_by_id.get(load_id)

    def get_branch_config(self, branch_id: str) -> BranchConfig | None:
        return self._branches_by_id.get(branch_id)

    def save(self) -> None:
        payload = self._config.model_dump(mode="json")
        with self._policy_path.open("w", encoding="utf-8") as fh:
            yaml.safe_dump(payload, fh, sort_keys=False)

    def add_branch(self, branch_cfg: BranchConfig, persist: bool = True) -> BranchConfig:
        bid = branch_cfg.id.strip()
        if bid == "main_bus":
            raise ValueError("Branch ID 'main_bus' is reserved for the root bus")
        if bid in self._branches_by_id or bid in self._loads_by_id:
            raise TopologyConflictError(f"Branch or node '{bid}' already exists in topology")
        parent_id = (branch_cfg.parent_id or "main_bus").strip()
        if parent_id != "main_bus" and parent_id not in self._branches_by_id:
            raise ValueError(f"Parent branch '{parent_id}' not found in topology")

        normalized = branch_cfg.model_copy(
            update={
                "id": bid,
                "name": branch_cfg.name.strip(),
                "parent_id": parent_id,
                "color": branch_cfg.color.strip() or "#FACC15",
            }
        )
        updated_branches = [*self._config.branches, normalized]
        self._config = self._config.model_copy(update={"branches": updated_branches})
        self._branches_by_id = {b.id: b for b in self._config.branches}
        if persist:
            self.save()
        return normalized

    def remove_branch(self, branch_id: str, persist: bool = True) -> BranchConfig:
        existing = self._branches_by_id.get(branch_id)
        if existing is None:
            raise KeyError(f"Branch '{branch_id}' not found in topology")

        updated_branches: list[BranchConfig] = []
        for branch in self._config.branches:
            if branch.id == branch_id:
                continue
            if branch.parent_id == branch_id:
                updated_branches.append(branch.model_copy(update={"parent_id": "main_bus"}))
            else:
                updated_branches.append(branch)

        updated_loads: list[LoadPolicyConfig] = []
        for load in self._config.loads:
            if load.branch_id == branch_id or load.parent_id == branch_id:
                updated_loads.append(
                    load.model_copy(
                        update={
                            "branch_id": "main_bus",
                            "parent_id": "main_bus",
                            "bus_branch": "Main Bus",
                        }
                    )
                )
            else:
                updated_loads.append(load)

        self._config = self._config.model_copy(
            update={"branches": updated_branches, "loads": updated_loads}
        )
        self._branches_by_id = {b.id: b for b in self._config.branches}
        self._loads_by_id = {load.id: load for load in self._config.loads}
        if persist:
            self.save()
        return existing

    def add_load(self, load_cfg: LoadPolicyConfig, persist: bool = True) -> LoadPolicyConfig:
        if load_cfg.id == "main_bus":
            raise ValueError("Circuit ID 'main_bus' is reserved for the root bus")
        if load_cfg.id in self._loads_by_id or load_cfg.id in self._branches_by_id:
            raise TopologyConflictError(f"Circuit '{load_cfg.id}' already exists in topology")
        if load_cfg.branch_id != "main_bus" and load_cfg.branch_id not in self._branches_by_id:
            raise ValueError(f"Branch '{load_cfg.branch_id}' not found in topology")
        if (
            load_cfg.parent_id != "main_bus"
            and load_cfg.parent_id not in self._branches_by_id
            and load_cfg.parent_id not in self._loads_by_id
        ):
            raise ValueError(f"Parent node '{load_cfg.parent_id}' not found in topology")

        updated_loads = sorted(
            [*self._config.loads, load_cfg],
            key=lambda item: (item.priority, item.id),
        )
        self._config = self._config.model_copy(update={"loads": updated_loads})
        self._loads_by_id = {load.id: load for load in self._config.loads}
        if persist:
            self.save()
        return load_cfg

    def update_load(
        self,
        load_id: str,
        patch: CircuitUpdateRequest | dict[str, Any],
        persist: bool = True,
    ) -> LoadPolicyConfig:
        existing = self._loads_by_id.get(load_id)
        if existing is None:
            raise KeyError(f"Circuit '{load_id}' not found in topology")

        if isinstance(patch, CircuitUpdateRequest):
            raw_updates = patch.model_dump(exclude_none=True)
        else:
            raw_updates = {k: v for k, v in patch.items() if v is not None}

        updates: dict[str, Any] = {}
        for key, value in raw_updates.items():
            if isinstance(value, str):
                updates[key] = value.strip()
            else:
                updates[key] = value

        if "branch_id" in updates:
            new_branch = updates["branch_id"] or "main_bus"
            if new_branch != "main_bus" and new_branch not in self._branches_by_id:
                raise ValueError(f"Branch '{new_branch}' not found in topology")
            updates["branch_id"] = new_branch
            if "parent_id" not in updates:
                updates["parent_id"] = new_branch
            if "bus_branch" not in updates:
                if new_branch == "main_bus":
                    updates["bus_branch"] = "Main Bus"
                else:
                    updates["bus_branch"] = self._branches_by_id[new_branch].name

        if "parent_id" in updates:
            new_parent = updates["parent_id"] or "main_bus"
            if new_parent == load_id:
                raise ValueError(f"Circuit '{load_id}' cannot be its own parent")
            if (
                new_parent != "main_bus"
                and new_parent not in self._branches_by_id
                and new_parent not in self._loads_by_id
            ):
                raise ValueError(f"Parent node '{new_parent}' not found in topology")
            updates["parent_id"] = new_parent
            if "branch_id" not in updates and (
                new_parent == "main_bus" or new_parent in self._branches_by_id
            ):
                updates["branch_id"] = new_parent
                if "bus_branch" not in updates:
                    updates["bus_branch"] = (
                        "Main Bus"
                        if new_parent == "main_bus"
                        else self._branches_by_id[new_parent].name
                    )

        merged = existing.model_copy(update=updates)
        if merged.critical and merged.sheddable:
            merged = merged.model_copy(update={"sheddable": False})

        updated_loads = sorted(
            [merged if item.id == load_id else item for item in self._config.loads],
            key=lambda item: (item.priority, item.id),
        )
        self._config = self._config.model_copy(update={"loads": updated_loads})
        self._loads_by_id = {load.id: load for load in self._config.loads}
        if persist:
            self.save()
        return merged

    def remove_load(self, load_id: str, persist: bool = True) -> LoadPolicyConfig:
        existing = self._loads_by_id.get(load_id)
        if existing is None:
            raise KeyError(f"Circuit '{load_id}' not found in topology")
        if len(self._config.loads) <= 1:
            raise ValueError("Cannot remove the last remaining circuit from topology")
        updated_loads = []
        for load in self._config.loads:
            if load.id == load_id:
                continue
            if load.parent_id == load_id:
                updated_loads.append(load.model_copy(update={"parent_id": load.branch_id or "main_bus"}))
            else:
                updated_loads.append(load)
        restricted = [lid for lid in self._config.quiet_hours.restricted_loads if lid != load_id]
        updated_qh = self._config.quiet_hours.model_copy(
            update={"restricted_loads": restricted}
        )
        self._config = self._config.model_copy(
            update={"loads": updated_loads, "quiet_hours": updated_qh}
        )
        self._loads_by_id = {load.id: load for load in self._config.loads}
        if persist:
            self.save()
        return existing

    def is_quiet_hours(self, now: datetime | None = None) -> bool:
        qh = self._config.quiet_hours
        if not qh.enabled:
            return False

        dt = now or datetime.now(timezone.utc)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local_dt = dt.astimezone(ZoneInfo(qh.timezone))
        local_time = local_dt.time().replace(tzinfo=None)

        start_t = _parse_hhmm(qh.start)
        end_t = _parse_hhmm(qh.end)

        if start_t == end_t:
            return False
        if start_t < end_t:
            return start_t <= local_time < end_t
        # Overnight window (e.g. 22:00 -> 06:00)
        return local_time >= start_t or local_time < end_t

    def effective_power_cap_w(self, now: datetime | None = None) -> float:
        if self.is_quiet_hours(now=now):
            return min(self._config.total_power_cap_w, self._config.quiet_hours.power_cap_w)
        return self._config.total_power_cap_w

    def evaluate_telemetry(
        self,
        telemetry: TelemetryPayload,
        now: datetime | None = None,
    ) -> PolicyEvaluation:
        quiet_active = self.is_quiet_hours(now=now)
        eff_cap = self.effective_power_cap_w(now=now)
        violations: list[PolicyViolation] = []
        recommended: list[ProposedAction] = []
        scheduled_sheds: set[str] = set()
        projected_reduction_w = 0.0

        def _schedule_shed(load_id: str, power_w: float, reason: str) -> None:
            nonlocal projected_reduction_w
            if load_id in scheduled_sheds:
                return
            load_cfg = self.get_load_config(load_id)
            if load_cfg is not None and (load_cfg.critical or not load_cfg.sheddable):
                return
            scheduled_sheds.add(load_id)
            projected_reduction_w += max(power_w, 0.0)
            recommended.append(
                ProposedAction(
                    action=CommandAction.SHED_LOAD,
                    target_load_id=load_id,
                    reason=reason,
                )
            )

        # 1. Per-load over-current checks
        for load in telemetry.loads:
            load_cfg = self.get_load_config(load.id)
            if load_cfg is not None and load.relay_on and load.current_a > load_cfg.max_current_a:
                msg = (
                    f"Load {load.id} ({load_cfg.name}) current {load.current_a:.2f}A "
                    f"exceeds max_current_a {load_cfg.max_current_a:.2f}A"
                )
                violations.append(
                    PolicyViolation(
                        code="OVER_CURRENT",
                        message=msg,
                        load_id=load.id,
                        observed=load.current_a,
                        limit=load_cfg.max_current_a,
                    )
                )
                _schedule_shed(load.id, load.power_w, msg)

        # 2. Quiet-hours restricted load checks
        if quiet_active:
            restricted = set(self._config.quiet_hours.restricted_loads)
            for load in telemetry.loads:
                if load.relay_on and load.id in restricted:
                    msg = f"Load {load.id} is restricted during quiet hours"
                    violations.append(
                        PolicyViolation(
                            code="QUIET_HOURS_RESTRICTED_LOAD",
                            message=msg,
                            load_id=load.id,
                        )
                    )
                    _schedule_shed(load.id, load.power_w, msg)

        # 3. Total / quiet-hours power cap check & deterministic lowest-priority load shedding
        if telemetry.total_power_w > eff_cap:
            code = "QUIET_HOURS_POWER_CAP_EXCEEDED" if quiet_active else "POWER_CAP_EXCEEDED"
            violations.append(
                PolicyViolation(
                    code=code,
                    message=(
                        f"Total power {telemetry.total_power_w:.2f}W exceeds effective cap "
                        f"{eff_cap:.2f}W"
                    ),
                    observed=telemetry.total_power_w,
                    limit=eff_cap,
                )
            )
            projected_power = telemetry.total_power_w - projected_reduction_w
            if projected_power > eff_cap:
                candidates = []
                for load in telemetry.loads:
                    if not load.relay_on or load.id in scheduled_sheds:
                        continue
                    load_cfg = self.get_load_config(load.id)
                    if load_cfg is None or load_cfg.critical or not load_cfg.sheddable:
                        continue
                    candidates.append((load_cfg.priority, load.power_w, load.id))

                # Highest priority integer first (e.g. 4 -> 3 -> 2), then highest power draw
                candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
                for priority, power_w, load_id in candidates:
                    if projected_power <= eff_cap:
                        break
                    _schedule_shed(
                        load_id,
                        power_w,
                        (
                            f"Shed lowest-priority sheddable load {load_id} (priority={priority}) "
                            f"to reduce total power below {eff_cap:.1f}W cap"
                        ),
                    )
                    projected_power -= max(power_w, 0.0)

        # 4. Critical thermal threshold & local safety trip awareness
        if (
            telemetry.temperature_c is not None
            and telemetry.temperature_c >= self._config.thresholds.temperature_critical_c
        ):
            violations.append(
                PolicyViolation(
                    code="TEMPERATURE_CRITICAL",
                    message=(
                        f"Temperature {telemetry.temperature_c:.2f}C reached critical threshold "
                        f"{self._config.thresholds.temperature_critical_c:.2f}C"
                    ),
                    observed=telemetry.temperature_c,
                    limit=self._config.thresholds.temperature_critical_c,
                )
            )

        if telemetry.local_safety.tripped:
            violations.append(
                PolicyViolation(
                    code="LOCAL_SAFETY_TRIPPED",
                    message=f"Local hardware safety cutoff tripped: {telemetry.local_safety.reason or 'unspecified'}",
                )
            )

        return PolicyEvaluation(
            quiet_hours_active=quiet_active,
            effective_power_cap_w=eff_cap,
            total_power_w=telemetry.total_power_w,
            compliant=len(violations) == 0,
            violations=violations,
            recommended_actions=recommended,
        )

    def validate_action(
        self,
        action: CommandAction | str,
        target_load_id: str | None = None,
        telemetry: TelemetryPayload | None = None,
        now: datetime | None = None,
    ) -> PolicyDecision:
        try:
            cmd_action = action if isinstance(action, CommandAction) else CommandAction(action)
        except ValueError:
            return PolicyDecision(
                allowed=False,
                action=CommandAction.PING,
                target_load_id=target_load_id,
                reason=f"Invalid command action: {action!r}",
                violated_rules=["INVALID_ACTION"],
            )

        if cmd_action == CommandAction.PING:
            return PolicyDecision(
                allowed=True,
                action=cmd_action,
                target_load_id=None,
                reason="Ping command permitted by policy",
                violated_rules=[],
            )

        if cmd_action == CommandAction.EMERGENCY_CUTOFF:
            return PolicyDecision(
                allowed=True,
                action=cmd_action,
                target_load_id=target_load_id,
                reason="Emergency cutoff permitted by safety policy",
                violated_rules=[],
            )

        violated_rules: list[str] = []
        reasons: list[str] = []

        if not target_load_id:
            violated_rules.append("MISSING_TARGET_LOAD")
            reasons.append(f"Action {cmd_action.value} requires a target_load_id")
            return PolicyDecision(
                allowed=False,
                action=cmd_action,
                target_load_id=target_load_id,
                reason="; ".join(reasons),
                violated_rules=violated_rules,
            )

        load_cfg = self.get_load_config(target_load_id)
        if load_cfg is None:
            violated_rules.append("UNKNOWN_LOAD")
            reasons.append(f"Unknown target load {target_load_id!r}")
            return PolicyDecision(
                allowed=False,
                action=cmd_action,
                target_load_id=target_load_id,
                reason="; ".join(reasons),
                violated_rules=violated_rules,
            )

        target_telem = None
        if telemetry is not None:
            for item in telemetry.loads:
                if item.id == target_load_id:
                    target_telem = item
                    break

        if cmd_action == CommandAction.SHED_LOAD:
            if load_cfg.critical:
                violated_rules.append("CRITICAL_LOAD_PROTECTED")
                reasons.append(f"Load {target_load_id} ({load_cfg.name}) is critical and protected")
            if not load_cfg.sheddable:
                violated_rules.append("NON_SHEDDABLE_LOAD")
                reasons.append(f"Load {target_load_id} ({load_cfg.name}) is non-sheddable")

            if telemetry is not None and not load_cfg.critical and load_cfg.sheddable:
                target_over_current = (
                    target_telem is not None
                    and target_telem.relay_on
                    and target_telem.current_a > load_cfg.max_current_a
                )
                target_quiet_restricted = (
                    self.is_quiet_hours(now=now)
                    and target_load_id in self._config.quiet_hours.restricted_loads
                    and (target_telem is None or target_telem.relay_on)
                )
                if not target_over_current and not target_quiet_restricted:
                    lower_priority_active = [
                        other.id
                        for other in telemetry.loads
                        if other.relay_on
                        and other.id != target_load_id
                        and (other_cfg := self.get_load_config(other.id)) is not None
                        and other_cfg.sheddable
                        and not other_cfg.critical
                        and other_cfg.priority > load_cfg.priority
                    ]
                    if lower_priority_active:
                        violated_rules.append("PRIORITY_ORDER_VIOLATION")
                        reasons.append(
                            f"Cannot shed priority-{load_cfg.priority} load {target_load_id} while "
                            f"lower-priority sheddable loads remain active: {', '.join(lower_priority_active)}"
                        )

        elif cmd_action == CommandAction.RESTORE_LOAD:
            if self.is_quiet_hours(now=now) and target_load_id in self._config.quiet_hours.restricted_loads:
                violated_rules.append("QUIET_HOURS_RESTRICTED_LOAD")
                reasons.append(f"Load {target_load_id} cannot be restored during quiet hours")

            if telemetry is not None:
                if telemetry.local_safety.tripped:
                    violated_rules.append("LOCAL_SAFETY_TRIPPED")
                    reasons.append(
                        f"Cannot restore {target_load_id} while local safety cutoff is tripped"
                    )

                if (
                    telemetry.temperature_c is not None
                    and telemetry.temperature_c >= self._config.thresholds.temperature_critical_c
                ):
                    violated_rules.append("TEMPERATURE_CRITICAL")
                    reasons.append(
                        f"Cannot restore {target_load_id} while temperature {telemetry.temperature_c:.2f}C "
                        f"is at/above critical threshold {self._config.thresholds.temperature_critical_c:.2f}C"
                    )

                eff_cap = self.effective_power_cap_w(now=now)
                nominal_v = (
                    telemetry.bus_voltage_v
                    if telemetry.bus_voltage_v > 0
                    else (
                        target_telem.voltage_v
                        if target_telem is not None and target_telem.voltage_v > 0
                        else 12.0
                    )
                )
                rated_w = max(load_cfg.max_current_a * nominal_v, 0.0)
                estimated_added_w = 0.0
                if target_telem is None:
                    estimated_added_w = rated_w
                elif not target_telem.relay_on:
                    if target_telem.power_w >= 1.0:
                        estimated_added_w = target_telem.power_w
                    else:
                        estimated_added_w = rated_w
                if telemetry.total_power_w >= eff_cap or (
                    telemetry.total_power_w + estimated_added_w > eff_cap
                ):
                    violated_rules.append("POWER_CAP_WOULD_EXCEED")
                    reasons.append(
                        f"Cannot restore {target_load_id}: total power {telemetry.total_power_w:.2f}W "
                        f"(+ est. {estimated_added_w:.2f}W) would reach/exceed effective cap {eff_cap:.2f}W"
                    )

                if target_telem is not None and target_telem.status in (
                    "fault",
                    "tripped",
                    "over_current",
                    "error",
                    "tripped_over_current",
                    "tripped_over_temp",
                    "sensor_error",
                ):
                    violated_rules.append("LOAD_IN_FAULT_STATE")
                    reasons.append(
                        f"Cannot restore {target_load_id} while in fault state ({target_telem.status})"
                    )

        return PolicyDecision(
            allowed=len(violated_rules) == 0,
            action=cmd_action,
            target_load_id=target_load_id,
            reason="; ".join(reasons) if reasons else "Action complies with deterministic safety policy",
            violated_rules=violated_rules,
        )
