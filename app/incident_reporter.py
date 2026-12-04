from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.engine import Engine
from sqlmodel import select

from app.audit import log_audit_event
from app.database import session_scope
from app.models import CommandLog, Incident, utcnow
from app.schemas import (
    AgentDiagnosisOutput,
    AnomalyResult,
    DiagnosisLabel,
    IncidentOut,
    TelemetryPayload,
)
from app.stream import StreamManager, utc_now_iso

_SEVERITY_RANK: dict[str, int] = {
    "info": 0,
    "warning": 1,
    "critical": 2,
}


def _dt_to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    resolved = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return resolved.isoformat().replace("+00:00", "Z")


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _merge_timestamps(existing: list[str], incoming: list[str], limit: int = 50) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for item in [*existing, *incoming]:
        if item and item not in seen:
            seen.add(item)
            merged.append(item)
    if len(merged) > limit:
        return merged[-limit:]
    return merged


class IncidentReporter:
    """Creates, deduplicates, updates, and formats GridGuard incident reports."""

    def __init__(
        self,
        stream_manager: StreamManager,
        engine: Engine | None = None,
        dedup_window_s: float = 30.0,
    ) -> None:
        self.stream_manager = stream_manager
        self._engine = engine
        self.dedup_window_s = float(dedup_window_s)
        self._lock = threading.RLock()

    def serialize_incident(self, row: Incident) -> IncidentOut:
        evidence = _safe_json_loads(row.evidence_timestamps_json, [])
        if not isinstance(evidence, list):
            evidence = []
        metrics = _safe_json_loads(row.metrics_json, {})
        if not isinstance(metrics, dict):
            metrics = {}

        return IncidentOut(
            id=int(row.id or 0),
            created_at=_dt_to_iso(row.created_at) or utc_now_iso(),
            updated_at=_dt_to_iso(row.updated_at),
            resolved_at=_dt_to_iso(row.resolved_at),
            site=row.site,
            node=row.node,
            source=row.source,
            status=row.status,
            severity=row.severity,
            diagnosis=row.diagnosis,
            confidence=float(row.confidence),
            evidence_timestamps=[str(t) for t in evidence],
            recommended_action=row.recommended_action or "none",
            target_load_id=row.target_load_id,
            reasoning=row.reasoning,
            mode=row.agent_mode,
            agent_mode=row.agent_mode,
            recovery_status=row.recovery_status,
            recovery_detail=row.recovery_detail,
            report_markdown=row.report_markdown,
            summary=row.summary,
            metrics=metrics,
        )

    def generate_markdown_report(
        self,
        *,
        incident: Incident,
        anomaly: AnomalyResult | None = None,
        diagnosis_output: AgentDiagnosisOutput | None = None,
        telemetry: TelemetryPayload | None = None,
        command_log: CommandLog | None = None,
    ) -> str:
        evidence = _safe_json_loads(incident.evidence_timestamps_json, [])
        if not isinstance(evidence, list):
            evidence = []
        if anomaly is not None:
            evidence = _merge_timestamps([str(t) for t in evidence], anomaly.evidence_timestamps)
        if diagnosis_output is not None:
            evidence = _merge_timestamps([str(t) for t in evidence], diagnosis_output.evidence_timestamps)

        metrics = _safe_json_loads(incident.metrics_json, {})
        if not isinstance(metrics, dict):
            metrics = {}

        z_scores = anomaly.z_scores if anomaly is not None else metrics.get("z_scores", {})
        baseline_stats = (
            anomaly.baseline_stats if anomaly is not None else metrics.get("baseline_stats", {})
        )
        rate_of_change = (
            anomaly.rate_of_change if anomaly is not None else metrics.get("rate_of_change", {})
        )
        findings = anomaly.findings if anomaly is not None else metrics.get("findings", [])

        inc_id = incident.id if incident.id is not None else "pending"
        created_iso = _dt_to_iso(incident.created_at) or "N/A"
        updated_iso = _dt_to_iso(incident.updated_at) or "N/A"
        resolved_iso = _dt_to_iso(incident.resolved_at) or "Unresolved"

        lines: list[str] = [
            f"# Incident #{inc_id}: {incident.diagnosis}",
            "",
            f"**Summary:** {incident.summary or incident.diagnosis}",
            "",
            "## Metadata",
            f"- **Site:** `{incident.site}`",
            f"- **Node:** `{incident.node}`",
            f"- **Source:** `{incident.source}`",
            f"- **Status:** `{incident.status}`",
            f"- **Severity:** `{incident.severity}`",
            f"- **Created At:** `{created_iso}`",
            f"- **Updated At:** `{updated_iso}`",
            f"- **Resolved At:** `{resolved_iso}`",
            "",
            "## AI Diagnosis & Policy Action",
            f"- **Diagnosis:** `{incident.diagnosis}`",
            f"- **Confidence:** `{incident.confidence:.2f}`",
            f"- **Agent Mode:** `{incident.agent_mode}`",
            f"- **Recommended Action:** `{incident.recommended_action or 'none'}`",
            f"- **Target Load:** `{incident.target_load_id or 'none'}`",
            f"- **Reasoning:** {incident.reasoning or 'No additional reasoning recorded.'}",
            "",
            "## Evidence Timestamps",
        ]

        if evidence:
            for ts in evidence[-10:]:
                lines.append(f"- `{ts}`")
        else:
            lines.append("- None recorded")

        lines.extend(["", "## Telemetry & Statistical Metrics"])
        if telemetry is not None:
            temp_str = f"{telemetry.temperature_c:.2f} C" if telemetry.temperature_c is not None else "null"
            lines.extend(
                [
                    f"- **Total Power:** `{telemetry.total_power_w:.2f} W` (Bus `{telemetry.bus_voltage_v:.2f} V`)",
                    f"- **Temperature:** `{temp_str}`",
                    f"- **Vibration:** `rms={telemetry.vibration.rms_g:.4f} g`, `peak={telemetry.vibration.peak_g:.4f} g`, `freq={telemetry.vibration.dominant_freq_hz:.1f} Hz`, `valid={telemetry.vibration.valid}`",
                    f"- **Local Safety Tripped:** `{telemetry.local_safety.tripped}` ({telemetry.local_safety.reason or 'none'})",
                ]
            )
        elif isinstance(metrics.get("latest_telemetry"), dict):
            lt = metrics["latest_telemetry"]
            lines.extend(
                [
                    f"- **Total Power:** `{lt.get('total_power_w', 'N/A')} W`",
                    f"- **Temperature:** `{lt.get('temperature_c', 'N/A')} C`",
                    f"- **Vibration RMS:** `{lt.get('vib_rms_g', 'N/A')} g` (`valid={lt.get('vib_valid', 'N/A')}`)",
                ]
            )

        if z_scores:
            z_fmt = ", ".join(f"{k}={v:.2f}" for k, v in z_scores.items())
            lines.append(f"- **Rolling Z-Scores:** {z_fmt}")
        if rate_of_change:
            roc_fmt = ", ".join(f"{k}={v:.3f}/s" for k, v in rate_of_change.items())
            lines.append(f"- **Rate of Change:** {roc_fmt}")
        if baseline_stats:
            b_fmt = ", ".join(
                f"{k}(mean={stats.get('mean', 0.0):.2f}, std={stats.get('std', 0.0):.2f})"
                for k, stats in baseline_stats.items()
                if isinstance(stats, dict)
            )
            if b_fmt:
                lines.append(f"- **Baseline Stats:** {b_fmt}")
        if findings:
            lines.append(f"- **Detector Findings ({len(findings)}):**")
            for item in findings[:6]:
                if isinstance(item, dict):
                    desc = item.get("summary") or item.get("metric") or json.dumps(item)
                    lines.append(f"  - {desc}")

        lines.extend(
            [
                "",
                "## Recovery Verification",
                f"- **Recovery Status:** `{incident.recovery_status}`",
                f"- **Recovery Detail:** {incident.recovery_detail or 'Pending or not applicable.'}",
            ]
        )

        if command_log is not None:
            lines.extend(
                [
                    "",
                    "## Command Execution",
                    f"- **Command ID:** `{command_log.cmd_id}`",
                    f"- **Action:** `{command_log.action}` (`target={command_log.target_load_id or 'none'}`)",
                    f"- **Delivery Status:** `{command_log.delivery_status}` (`retries={command_log.retry_count}`)",
                    f"- **Ack Status:** `{command_log.ack_status or 'pending'}` (`latency_ms={command_log.latency_ms}`)",
                    f"- **Verified:** `{command_log.verified}` ({command_log.verification_detail or 'N/A'})",
                ]
            )

        return "\n".join(lines)

    def create_or_update_incident(
        self,
        *,
        source: str,
        node: str,
        site: str,
        anomaly: AnomalyResult,
        diagnosis_output: AgentDiagnosisOutput,
        telemetry: TelemetryPayload | None = None,
    ) -> tuple[Incident, bool]:
        diag_str = (
            diagnosis_output.diagnosis.value
            if hasattr(diagnosis_output.diagnosis, "value")
            else str(diagnosis_output.diagnosis)
        )
        sev_str = (
            anomaly.severity.value
            if hasattr(anomaly.severity, "value")
            else str(anomaly.severity)
        )
        mode_str = str(diagnosis_output.mode)
        action_str = str(diagnosis_output.recommended_action or "none")
        summary_text = (anomaly.summary or f"{diag_str} detected on {node}")[:512]
        merged_ts = _merge_timestamps(
            anomaly.evidence_timestamps, diagnosis_output.evidence_timestamps
        )
        metrics_payload: dict[str, Any] = {
            "z_scores": anomaly.z_scores,
            "baseline_stats": anomaly.baseline_stats,
            "rate_of_change": anomaly.rate_of_change,
            "findings": anomaly.findings,
        }
        if telemetry is not None:
            metrics_payload["latest_telemetry"] = {
                "ts": telemetry.ts,
                "epoch_ms": telemetry.epoch_ms,
                "total_power_w": telemetry.total_power_w,
                "bus_voltage_v": telemetry.bus_voltage_v,
                "temperature_c": telemetry.temperature_c,
                "vib_rms_g": telemetry.vibration.rms_g,
                "vib_peak_g": telemetry.vibration.peak_g,
                "vib_dominant_freq_hz": telemetry.vibration.dominant_freq_hz,
                "vib_valid": telemetry.vibration.valid,
                "local_safety_tripped": telemetry.local_safety.tripped,
            }

        now_dt = utcnow()

        with self._lock:
            with session_scope(self._engine) as session:
                stmt = (
                    select(Incident)
                    .where(
                        Incident.source == source,
                        Incident.node == node,
                        Incident.diagnosis == diag_str,
                        Incident.status.in_(["open", "mitigating", "escalated"]),
                    )
                    .order_by(Incident.id.desc())
                    .limit(1)
                )
                existing = session.exec(stmt).first()

                should_update = False
                if existing is not None:
                    if existing.status == "mitigating":
                        should_update = True
                    elif self.dedup_window_s > 0:
                        ref_dt = existing.updated_at or existing.created_at
                        if ref_dt.tzinfo is None:
                            ref_dt = ref_dt.replace(tzinfo=timezone.utc)
                        elapsed_s = (now_dt - ref_dt).total_seconds()
                        if elapsed_s <= self.dedup_window_s:
                            should_update = True

                if should_update and existing is not None:
                    prev_ts = _safe_json_loads(existing.evidence_timestamps_json, [])
                    if not isinstance(prev_ts, list):
                        prev_ts = []
                    combined_ts = _merge_timestamps([str(t) for t in prev_ts], merged_ts)
                    existing.evidence_timestamps_json = json.dumps(
                        combined_ts, allow_nan=False, separators=(",", ":")
                    )
                    existing.metrics_json = json.dumps(
                        metrics_payload, allow_nan=False, separators=(",", ":")
                    )
                    if _SEVERITY_RANK.get(sev_str, 0) >= _SEVERITY_RANK.get(existing.severity, 0):
                        existing.severity = sev_str
                    existing.confidence = float(diagnosis_output.confidence)
                    existing.recommended_action = action_str
                    existing.target_load_id = diagnosis_output.target_load_id
                    existing.reasoning = diagnosis_output.reasoning
                    existing.agent_mode = mode_str
                    existing.summary = summary_text
                    existing.updated_at = now_dt
                    existing.report_markdown = self.generate_markdown_report(
                        incident=existing,
                        anomaly=anomaly,
                        diagnosis_output=diagnosis_output,
                        telemetry=telemetry,
                    )
                    session.add(existing)
                    session.commit()
                    session.refresh(existing)
                    out_payload = self.serialize_incident(existing).model_dump(mode="json")
                    session.expunge(existing)
                    self.stream_manager.publish_sync("incident", out_payload)
                    return existing, False

                initial_status = (
                    "escalated"
                    if diag_str == DiagnosisLabel.UNCERTAIN_ESCALATE.value
                    and action_str == "none"
                    else "open"
                )
                row = Incident(
                    source=source,
                    site=site,
                    node=node,
                    diagnosis=diag_str,
                    severity=sev_str,
                    confidence=float(diagnosis_output.confidence),
                    status=initial_status,
                    evidence_timestamps_json=json.dumps(
                        merged_ts, allow_nan=False, separators=(",", ":")
                    ),
                    metrics_json=json.dumps(
                        metrics_payload, allow_nan=False, separators=(",", ":")
                    ),
                    recommended_action=action_str,
                    target_load_id=diagnosis_output.target_load_id,
                    reasoning=diagnosis_output.reasoning,
                    agent_mode=mode_str,
                    summary=summary_text,
                    recovery_status="not_applicable",
                    recovery_detail=None,
                    created_at=now_dt,
                    updated_at=now_dt,
                )
                session.add(row)
                session.flush()
                row.report_markdown = self.generate_markdown_report(
                    incident=row,
                    anomaly=anomaly,
                    diagnosis_output=diagnosis_output,
                    telemetry=telemetry,
                )
                session.add(row)
                session.flush()
                log_audit_event(
                    session,
                    event_type="incident_created",
                    severity=sev_str,
                    source=source,
                    node=node,
                    actor="incident_reporter",
                    summary=f"Incident #{row.id} created: {diag_str} ({sev_str})",
                    details={
                        "incident_id": row.id,
                        "diagnosis": diag_str,
                        "confidence": float(diagnosis_output.confidence),
                        "recommended_action": action_str,
                        "target_load_id": diagnosis_output.target_load_id,
                        "mode": mode_str,
                    },
                    commit=True,
                    stream_manager=self.stream_manager,
                )
                session.refresh(row)
                out_payload = self.serialize_incident(row).model_dump(mode="json")
                session.expunge(row)

            self.stream_manager.publish_sync("incident", out_payload)
            return row, True

    def update_incident_recovery(
        self,
        incident_id: int,
        recovery_status: str,
        recovery_detail: str,
        status: str | None = None,
        command_log: CommandLog | None = None,
    ) -> Incident | None:
        now_dt = utcnow()
        with self._lock:
            with session_scope(self._engine) as session:
                row = session.get(Incident, incident_id)
                if row is None:
                    return None
                row.recovery_status = recovery_status[:32]
                row.recovery_detail = recovery_detail[:512] if recovery_detail else None
                row.updated_at = now_dt
                if status is not None:
                    row.status = status[:32]
                    if status == "resolved" and row.resolved_at is None:
                        row.resolved_at = now_dt
                row.report_markdown = self.generate_markdown_report(
                    incident=row,
                    command_log=command_log,
                )
                session.add(row)
                if status == "resolved":
                    log_audit_event(
                        session,
                        event_type="incident_resolved",
                        severity="info",
                        source=row.source,
                        node=row.node,
                        actor="incident_reporter",
                        summary=f"Incident #{row.id} resolved ({row.diagnosis})",
                        details={
                            "incident_id": row.id,
                            "recovery_status": row.recovery_status,
                            "recovery_detail": row.recovery_detail,
                        },
                        commit=False,
                    )
                session.commit()
                session.refresh(row)
                out_payload = self.serialize_incident(row).model_dump(mode="json")
                session.expunge(row)

            self.stream_manager.publish_sync("incident", out_payload)
            return row

    def get_incident(self, incident_id: int) -> IncidentOut | None:
        with session_scope(self._engine) as session:
            row = session.get(Incident, incident_id)
            if row is None:
                return None
            return self.serialize_incident(row)

    def list_incidents(
        self,
        status: str | None = None,
        source: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[IncidentOut]:
        with session_scope(self._engine) as session:
            stmt = select(Incident)
            if status:
                stmt = stmt.where(Incident.status == status)
            if source:
                stmt = stmt.where(Incident.source == source)
            stmt = stmt.order_by(Incident.id.desc()).offset(offset).limit(limit)
            rows = list(session.exec(stmt).all())
            return [self.serialize_incident(r) for r in rows]
