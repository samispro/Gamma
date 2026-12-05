from datetime import datetime, timezone

from sqlalchemy import BigInteger, Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TelemetryRecord(SQLModel, table=True):
    __tablename__ = "telemetry_records"

    id: int | None = Field(default=None, primary_key=True)
    schema_version: str = Field(default="1.0", max_length=16)
    site: str = Field(index=True, max_length=64)
    node: str = Field(index=True, max_length=64)
    source: str = Field(index=True, max_length=32)
    ts: str = Field(max_length=64)
    epoch_ms: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    seq: int = Field(default=0)
    buffered: bool = Field(default=False)
    total_power_w: float
    bus_voltage_v: float
    temperature_c: float | None = Field(default=None)
    vib_rms_g: float
    vib_peak_g: float
    vib_dominant_freq_hz: float
    vib_sample_rate_hz: float = Field(default=800.0)
    vib_valid: bool = Field(default=True)
    local_safety_tripped: bool = Field(default=False)
    local_safety_reason: str = Field(default="", max_length=255)
    loads_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    anomaly_diagnosis: str = Field(default="normal", index=True, max_length=64)
    anomaly_severity: str = Field(default="info", max_length=32)
    created_at: datetime = Field(default_factory=utcnow)


class LoadState(SQLModel, table=True):
    __tablename__ = "load_states"
    __table_args__ = (UniqueConstraint("source", "load_id", name="uq_load_states_source_load_id"),)

    id: int | None = Field(default=None, primary_key=True)
    source: str = Field(index=True, max_length=32)
    node: str = Field(index=True, max_length=64)
    load_id: str = Field(index=True, max_length=64)
    name: str = Field(max_length=128)
    priority: int
    critical: bool = Field(default=False)
    sheddable: bool = Field(default=True)
    max_current_a: float = Field(default=0.0)
    voltage_v: float = Field(default=0.0)
    current_a: float = Field(default=0.0)
    power_w: float = Field(default=0.0)
    relay_on: bool = Field(default=True)
    status: str = Field(default="ok", max_length=32)
    updated_at: datetime = Field(default_factory=utcnow)


class NodeStatus(SQLModel, table=True):
    __tablename__ = "node_statuses"

    node: str = Field(primary_key=True, max_length=64)
    source: str = Field(index=True, max_length=32)
    status: str = Field(default="offline", max_length=32)
    firmware_version: str | None = Field(default=None, max_length=64)
    last_seen_epoch_ms: int = Field(default=0, sa_column=Column(BigInteger, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow)


class Incident(SQLModel, table=True):
    __tablename__ = "incidents"

    id: int | None = Field(default=None, primary_key=True)
    source: str = Field(index=True, max_length=32)
    site: str = Field(default="lab1", max_length=64)
    node: str = Field(index=True, max_length=64)
    diagnosis: str = Field(index=True, max_length=64)
    severity: str = Field(default="warning", index=True, max_length=32)
    confidence: float = Field(default=0.0)
    status: str = Field(default="open", index=True, max_length=32)
    evidence_timestamps_json: str = Field(default="[]", sa_column=Column(Text, nullable=False))
    metrics_json: str = Field(default="{}", sa_column=Column(Text, nullable=False))
    recommended_action: str | None = Field(default=None, max_length=64)
    target_load_id: str | None = Field(default=None, max_length=64)
    reasoning: str = Field(default="", sa_column=Column(Text, nullable=False))
    agent_mode: str = Field(default="offline_fallback", max_length=32)
    report_markdown: str = Field(default="", sa_column=Column(Text, nullable=False))
    summary: str = Field(default="", max_length=512)
    recovery_status: str = Field(default="not_applicable", max_length=32)
    recovery_detail: str | None = Field(default=None, max_length=512)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    updated_at: datetime = Field(default_factory=utcnow)
    resolved_at: datetime | None = Field(default=None)


class ApprovalRequest(SQLModel, table=True):
    __tablename__ = "approval_requests"

    id: int | None = Field(default=None, primary_key=True)
    incident_id: int | None = Field(default=None, foreign_key="incidents.id", index=True)
    source: str = Field(index=True, max_length=32)
    node: str = Field(index=True, max_length=64)
    action: str = Field(max_length=64)
    target_load_id: str | None = Field(default=None, max_length=64)
    risk_level: str = Field(default="medium", index=True, max_length=32)
    status: str = Field(default="pending", index=True, max_length=32)
    reason: str = Field(default="", sa_column=Column(Text, nullable=False))
    diagnosis: str = Field(default="uncertain, escalate", max_length=64)
    confidence: float = Field(default=0.0)
    safe_default_action: str = Field(default="shed_lowest_priority", max_length=64)
    timeout_seconds: int = Field(default=15)
    expires_at_epoch_ms: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    decided_by: str | None = Field(default=None, max_length=64)
    decision_note: str | None = Field(default=None, max_length=255)
    policy_validated: bool = Field(default=True)
    policy_note: str | None = Field(default=None, max_length=255)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    decided_at: datetime | None = Field(default=None)


class CommandLog(SQLModel, table=True):
    __tablename__ = "command_logs"

    id: int | None = Field(default=None, primary_key=True)
    cmd_id: str = Field(index=True, unique=True, max_length=64)
    incident_id: int | None = Field(default=None, foreign_key="incidents.id", index=True)
    approval_id: int | None = Field(default=None, foreign_key="approval_requests.id", index=True)
    source: str = Field(index=True, max_length=32)
    site: str = Field(default="lab1", max_length=64)
    node: str = Field(index=True, max_length=64)
    action: str = Field(max_length=64)
    target_load_id: str | None = Field(default=None, max_length=64)
    reason: str = Field(default="", max_length=255)
    ttl_ms: int = Field(default=10000)
    sent_epoch_ms: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    expires_at_ms: int = Field(sa_column=Column(BigInteger, nullable=False))
    ack_epoch_ms: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    latency_ms: float | None = Field(default=None)
    ack_status: str | None = Field(default=None, index=True, max_length=64)
    ack_detail: str = Field(default="", max_length=255)
    retry_count: int = Field(default=0)
    delivery_status: str = Field(default="sent", index=True, max_length=32)
    verified: bool | None = Field(default=None)
    verification_detail: str = Field(default="", max_length=255)
    created_at: datetime = Field(default_factory=utcnow)


class AuditLog(SQLModel, table=True):
    __tablename__ = "audit_logs"

    id: int | None = Field(default=None, primary_key=True)
    ts: str = Field(max_length=64)
    epoch_ms: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    event_type: str = Field(index=True, max_length=64)
    severity: str = Field(default="info", index=True, max_length=32)
    source: str | None = Field(default=None, index=True, max_length=32)
    node: str | None = Field(default=None, index=True, max_length=64)
    actor: str = Field(default="system", max_length=64)
    summary: str = Field(max_length=512)
    details_json: str = Field(default="{}", sa_column=Column(Text, nullable=False))


class SystemState(SQLModel, table=True):
    __tablename__ = "system_state"

    key: str = Field(primary_key=True, max_length=128)
    value: str = Field(sa_column=Column(Text, nullable=False))
    updated_at: datetime = Field(default_factory=utcnow)
