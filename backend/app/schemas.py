import math
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _ensure_finite(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Float value must be finite (NaN/Infinity rejected)")
    return value


def _ensure_finite_optional(value: float | None) -> float | None:
    if value is not None and not math.isfinite(value):
        raise ValueError("Float value must be finite (NaN/Infinity rejected)")
    return value


FiniteFloat = Annotated[float, AfterValidator(_ensure_finite)]
OptionalFiniteFloat = Annotated[float | None, AfterValidator(_ensure_finite_optional)]


class StrictBaseModel(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class SourceType(str, Enum):
    SIMULATOR = "simulator"
    ESP32 = "esp32"


class DiagnosisLabel(str, Enum):
    NORMAL = "normal"
    OVERLOAD = "overload"
    ROTOR_IMBALANCE = "rotor_imbalance"
    OVERHEATING = "overheating"
    SENSOR_DROPOUT = "sensor_dropout"
    NETWORK_LOSS = "network_loss"
    UNCERTAIN_ESCALATE = "uncertain, escalate"


class CommandAction(str, Enum):
    SHED_LOAD = "shed_load"
    RESTORE_LOAD = "restore_load"
    EMERGENCY_CUTOFF = "emergency_cutoff"
    PING = "ping"


class AckStatus(str, Enum):
    OK = "ok"
    REJECTED_EXPIRED = "rejected_expired"
    REJECTED_INVALID = "rejected_invalid"
    LOCAL_SAFETY_OVERRIDE = "local_safety_override"
    ERROR = "error"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class VibrationPayload(StrictBaseModel):
    rms_g: FiniteFloat
    peak_g: FiniteFloat
    dominant_freq_hz: FiniteFloat
    sample_rate_hz: FiniteFloat = 800.0
    valid: bool = True


class LoadTelemetryPayload(StrictBaseModel):
    id: str
    name: str
    priority: int
    voltage_v: FiniteFloat
    current_a: FiniteFloat
    power_w: FiniteFloat
    relay_on: bool
    status: str = "ok"


class LocalSafetyPayload(StrictBaseModel):
    tripped: bool = False
    reason: str = ""


class TelemetryPayload(StrictBaseModel):
    schema_version: str = "1.0"
    site: str
    node: str
    source: SourceType
    ts: str
    epoch_ms: int
    seq: int
    buffered: bool = False
    total_power_w: FiniteFloat
    bus_voltage_v: FiniteFloat
    temperature_c: OptionalFiniteFloat = None
    vibration: VibrationPayload
    loads: list[LoadTelemetryPayload]
    local_safety: LocalSafetyPayload = Field(default_factory=LocalSafetyPayload)


class NodeStatusPayload(StrictBaseModel):
    node: str
    status: Literal["online", "offline"]
    ts: int | str | None = None
    firmware_version: str | None = None


class CommandPayload(StrictBaseModel):
    cmd_id: str
    ts: str
    epoch_ms: int
    expires_at_ms: int
    ttl_ms: int
    action: CommandAction
    target_load_id: str | None = None
    reason: str = ""


class AckPayload(StrictBaseModel):
    cmd_id: str
    node: str
    ts: str
    epoch_ms: int
    status: AckStatus
    relay_states: dict[str, bool] = Field(default_factory=dict)
    detail: str = ""


class QuietHoursConfig(StrictBaseModel):
    enabled: bool = False
    start: str = "22:00"
    end: str = "06:00"
    timezone: str = "UTC"
    power_cap_w: FiniteFloat = 75.0
    restricted_loads: list[str] = Field(default_factory=list)


class BranchConfig(StrictBaseModel):
    id: str
    name: str
    parent_id: str = "main_bus"
    max_power_w: FiniteFloat = 60.0
    color: str = "#FACC15"


class BranchCreateRequest(StrictBaseModel):
    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=80)
    parent_id: str = Field(default="main_bus", min_length=1, max_length=64)
    max_power_w: FiniteFloat = Field(default=60.0, gt=0.0, le=5000.0)
    color: str = Field(default="#FACC15", min_length=1, max_length=32)


class LoadPolicyConfig(StrictBaseModel):
    id: str
    name: str
    priority: int
    max_current_a: FiniteFloat
    sheddable: bool = True
    critical: bool = False
    bus_branch: str = "Main Bus"
    branch_id: str = "main_bus"
    parent_id: str = "main_bus"
    gpio_pin: str = ""
    ina219_addr: str = ""


class CircuitCreateRequest(StrictBaseModel):
    id: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(..., min_length=1, max_length=80)
    priority: int = Field(..., ge=1, le=20)
    max_current_a: FiniteFloat = Field(..., gt=0.0, le=50.0)
    sheddable: bool = True
    critical: bool = False
    bus_branch: str = Field(default="Main Bus", min_length=1, max_length=64)
    branch_id: str = Field(default="main_bus", min_length=1, max_length=64)
    parent_id: str | None = Field(default=None, min_length=1, max_length=64)
    gpio_pin: str = Field(default="", max_length=32)
    ina219_addr: str = Field(default="", max_length=32)


class CircuitUpdateRequest(StrictBaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    priority: int | None = Field(default=None, ge=1, le=20)
    max_current_a: OptionalFiniteFloat = Field(default=None, gt=0.0, le=50.0)
    sheddable: bool | None = None
    critical: bool | None = None
    bus_branch: str | None = Field(default=None, min_length=1, max_length=64)
    branch_id: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: str | None = Field(default=None, min_length=1, max_length=64)
    gpio_pin: str | None = Field(default=None, max_length=32)
    ina219_addr: str | None = Field(default=None, max_length=32)


class ThresholdsConfig(StrictBaseModel):
    temperature_warn_c: FiniteFloat = 60.0
    temperature_critical_c: FiniteFloat = 75.0
    vibration_rms_warn_g: FiniteFloat = 0.35
    vibration_rms_critical_g: FiniteFloat = 0.70
    sensor_dropout_timeout_s: FiniteFloat = 10.0
    network_loss_timeout_s: FiniteFloat = 30.0


class ApprovalConfig(StrictBaseModel):
    timeout_seconds: int = 15
    safe_default_action: str = "shed_lowest_priority"


class PolicyConfig(StrictBaseModel):
    total_power_cap_w: FiniteFloat = 100.0
    quiet_hours: QuietHoursConfig = Field(default_factory=QuietHoursConfig)
    branches: list[BranchConfig] = Field(default_factory=list)
    loads: list[LoadPolicyConfig] = Field(default_factory=list)
    thresholds: ThresholdsConfig = Field(default_factory=ThresholdsConfig)
    approval: ApprovalConfig = Field(default_factory=ApprovalConfig)


class PolicyViolation(StrictBaseModel):
    code: str
    message: str
    load_id: str | None = None
    observed: float | None = None
    limit: float | None = None


class PolicyDecision(StrictBaseModel):
    allowed: bool
    action: CommandAction
    target_load_id: str | None = None
    reason: str
    violated_rules: list[str] = Field(default_factory=list)


class ProposedAction(StrictBaseModel):
    action: CommandAction
    target_load_id: str | None = None
    reason: str


class PolicyEvaluation(StrictBaseModel):
    quiet_hours_active: bool
    effective_power_cap_w: float
    total_power_w: float
    compliant: bool
    violations: list[PolicyViolation] = Field(default_factory=list)
    recommended_actions: list[ProposedAction] = Field(default_factory=list)


class AnomalyResult(StrictBaseModel):
    detected: bool
    diagnosis: DiagnosisLabel
    confidence: float
    severity: Severity
    summary: str
    evidence_timestamps: list[str] = Field(default_factory=list)
    z_scores: dict[str, float] = Field(default_factory=dict)
    baseline_stats: dict[str, dict[str, float]] = Field(default_factory=dict)
    rate_of_change: dict[str, float] = Field(default_factory=dict)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    is_ambiguous: bool = False
    warmup_complete: bool = False


class HealthResponse(BaseModel):
    status: str = "ok"
    app_env: str = "development"
    active_source: SourceType = SourceType.SIMULATOR
    active_node: str = "sim-01"
    mqtt_connected: bool = False
    database_ok: bool = True
    timestamp: str


class TelemetryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int | None = None
    schema_version: str = "1.0"
    site: str
    node: str
    source: str
    ts: str
    epoch_ms: int
    seq: int
    buffered: bool = False
    total_power_w: float
    bus_voltage_v: float
    temperature_c: float | None = None
    vib_rms_g: float
    vib_peak_g: float
    vib_dominant_freq_hz: float
    vib_sample_rate_hz: float = 800.0
    vib_valid: bool = True
    local_safety_tripped: bool = False
    local_safety_reason: str = ""
    loads: list[LoadTelemetryPayload] = Field(default_factory=list)
    anomaly_diagnosis: str = "normal"
    anomaly_severity: str = "info"
    created_at: datetime | str | None = None


class LoadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    load_id: str
    source: str
    node: str
    name: str
    priority: int
    critical: bool
    sheddable: bool
    max_current_a: float
    voltage_v: float
    current_a: float
    power_w: float
    relay_on: bool
    status: str
    updated_at: datetime | str | None = None


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ts: str
    epoch_ms: int
    event_type: str
    severity: str
    source: str | None = None
    node: str | None = None
    actor: str
    summary: str
    details: dict[str, Any] = Field(default_factory=dict)


class SourceSwitchRequest(BaseModel):
    source: SourceType


class SourceStateResponse(BaseModel):
    source: SourceType
    node: str
    available_sources: list[str]
    mqtt_site: str
    updated_at: str


class PolicyResponse(BaseModel):
    policy: PolicyConfig
    quiet_hours_active: bool
    effective_power_cap_w: float


class StreamEvent(BaseModel):
    type: str
    ts: str
    data: dict[str, Any] = Field(default_factory=dict)


class AgentDiagnosisOutput(StrictBaseModel):
    diagnosis: DiagnosisLabel
    confidence: FiniteFloat = Field(ge=0.0, le=1.0)
    evidence_timestamps: list[str] = Field(default_factory=list)
    recommended_action: Literal[
        "shed_load", "restore_load", "emergency_cutoff", "ping", "none"
    ]
    target_load_id: str | None = None
    reasoning: str
    mode: Literal[
        "groq", "gemini", "openrouter", "ollama", "offline_fallback"
    ] = "offline_fallback"


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: str
    updated_at: str | None = None
    resolved_at: str | None = None
    site: str
    node: str
    source: str
    status: str
    severity: str
    diagnosis: str
    confidence: float
    evidence_timestamps: list[str] = Field(default_factory=list)
    recommended_action: str
    target_load_id: str | None = None
    reasoning: str
    mode: str
    agent_mode: str
    recovery_status: str
    recovery_detail: str | None = None
    report_markdown: str
    summary: str = ""
    metrics: dict[str, Any] = Field(default_factory=dict)


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    incident_id: int | None = None
    source: str
    node: str
    created_at: str
    expires_at: str
    expires_at_epoch_ms: int
    remaining_seconds: int
    risk_level: str
    action: str
    target_load_id: str | None = None
    target_load_name: str | None = None
    reason: str
    diagnosis: str
    confidence: float
    safe_default_action: str
    timeout_seconds: int
    status: str
    decided_at: str | None = None
    decided_by: str | None = None
    decision_note: str | None = None
    policy_validated: bool = True
    policy_note: str | None = None


class ApprovalDecisionBody(BaseModel):
    actor: str | None = None
    decided_by: str | None = None
    note: str | None = None

    @property
    def resolved_actor(self) -> str:
        for candidate in (self.decided_by, self.actor):
            if candidate is not None and candidate.strip():
                return candidate.strip()
        return "operator"


class ApprovalDecisionResponse(BaseModel):
    approval: ApprovalOut
    command_dispatched: bool = False
    cmd_id: str | None = None
    message: str = ""


class LatencySampleOut(BaseModel):
    cmd_id: str
    action: str
    target_load_id: str | None = None
    node: str
    source: str
    dispatched_at: str
    acked_at: str | None = None
    latency_ms: float | None = None
    ack_status: str


class LatencyMetricsOut(BaseModel):
    latest_ms: float | None = None
    avg_ms: float | None = None
    p95_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    sample_count: int = 0
    samples: list[LatencySampleOut] = Field(default_factory=list)
    updated_at: str | None = None


class SimulatorScenarioRequest(BaseModel):
    scenario: Literal[
        "normal",
        "overload",
        "rotor_imbalance",
        "overheating",
        "sensor_dropout",
        "network_loss",
        "ambiguous_escalation",
    ]


class SimulatorScenarioResponse(BaseModel):
    scenario: str
    source: str
    node: str
    started_at: str
    status: str
    message: str = ""
