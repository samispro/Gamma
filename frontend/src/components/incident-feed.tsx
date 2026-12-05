"use client";

import * as React from "react";
import { AlertTriangle, Bot, CheckCircle2, Clock, FileText, ShieldAlert } from "lucide-react";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type {
  DiagnosisLabel,
  Incident,
  IncidentFeedProps,
  RecoveryStatus,
} from "@/lib/types";
import { cn, formatConfidence, formatTimestamp } from "@/lib/utils";

function getDiagnosisBadgeVariant(
  diagnosis: DiagnosisLabel
): BadgeProps["variant"] {
  switch (diagnosis) {
    case "normal":
      return "success";
    case "overload":
    case "overheating":
      return "destructive";
    case "rotor_imbalance":
    case "sensor_dropout":
    case "network_loss":
    case "uncertain, escalate":
      return "warning";
    default:
      return "secondary";
  }
}

function getRecoveryBadgeVariant(
  status: RecoveryStatus
): BadgeProps["variant"] {
  switch (status) {
    case "verified":
      return "success";
    case "failed":
      return "destructive";
    case "pending":
      return "warning";
    case "not_applicable":
    default:
      return "outline";
  }
}

function getIncidentStatusVariant(
  status: Incident["status"]
): BadgeProps["variant"] {
  switch (status) {
    case "resolved":
      return "success";
    case "escalated":
      return "destructive";
    case "mitigating":
      return "warning";
    case "open":
    default:
      return "default";
  }
}

export function IncidentFeed({
  incidents,
  selectedIncidentId,
  judgeMode,
}: IncidentFeedProps) {
  return (
    <Card data-testid="incident-feed-card">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 text-primary" />
              Incident Feed &amp; AI Diagnoses
            </CardTitle>
            <CardDescription>
              Structured anomaly diagnoses, evidence timestamps, recovery verification, and incident reports.
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant="outline">
              {incidents.length} {incidents.length === 1 ? "incident" : "incidents"}
            </Badge>
            {judgeMode && <Badge variant="secondary">Read-Only</Badge>}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {incidents.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
            No incidents recorded. System telemetry is operating within normal baseline bounds.
          </div>
        ) : (
          incidents.map((incident) => {
            const isSelected = selectedIncidentId === incident.id;
            return (
              <div
                key={incident.id}
                data-testid={`incident-item-${incident.id}`}
                className={cn(
                  "rounded-lg border border-border bg-background/60 p-4 transition-colors",
                  isSelected && "border-primary ring-1 ring-primary/40"
                )}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge
                      variant={getDiagnosisBadgeVariant(incident.diagnosis)}
                      data-testid={`incident-diagnosis-${incident.id}`}
                      className="font-mono"
                    >
                      {incident.diagnosis}
                    </Badge>
                    <Badge
                      variant="outline"
                      data-testid={`incident-confidence-${incident.id}`}
                    >
                      Confidence: {formatConfidence(incident.confidence)}
                    </Badge>
                    <Badge
                      variant="secondary"
                      data-testid={`incident-mode-${incident.id}`}
                      className="gap-1 font-mono"
                    >
                      <Bot className="h-3 w-3" />
                      {incident.mode}
                    </Badge>
                    <Badge variant={getIncidentStatusVariant(incident.status)}>
                      {incident.status}
                    </Badge>
                  </div>
                  <div className="flex items-center gap-2 text-xs text-muted-foreground">
                    <span className="font-mono">
                      {incident.source} · {incident.node}
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <Clock className="h-3 w-3" />
                      {formatTimestamp(incident.created_at, { includeDate: true })}
                    </span>
                  </div>
                </div>

                {incident.summary && (
                  <p className="mt-2 text-sm font-medium text-foreground">
                    {incident.summary}
                  </p>
                )}

                <p className="mt-1.5 text-sm text-muted-foreground">
                  {incident.reasoning}
                </p>

                <div className="mt-3 grid gap-2 rounded-md border border-border/70 bg-muted/30 p-3 text-xs sm:grid-cols-3">
                  <div>
                    <span className="font-semibold uppercase tracking-wide text-muted-foreground">
                      Recommended Action
                    </span>
                    <div className="mt-1 font-mono text-foreground">
                      {incident.recommended_action}
                      {incident.target_load_id ? ` -> ${incident.target_load_id}` : ""}
                    </div>
                  </div>
                  <div>
                    <span className="font-semibold uppercase tracking-wide text-muted-foreground">
                      Recovery Status
                    </span>
                    <div className="mt-1 flex items-center gap-1.5">
                      <Badge
                        variant={getRecoveryBadgeVariant(incident.recovery_status)}
                        data-testid={`incident-recovery-${incident.id}`}
                        className="font-mono"
                      >
                        {incident.recovery_status === "verified" && (
                          <CheckCircle2 className="mr-1 h-3 w-3" />
                        )}
                        {incident.recovery_status === "failed" && (
                          <AlertTriangle className="mr-1 h-3 w-3" />
                        )}
                        {incident.recovery_status}
                      </Badge>
                      {incident.recovery_detail && (
                        <span className="text-muted-foreground">
                          {incident.recovery_detail}
                        </span>
                      )}
                    </div>
                  </div>
                  <div>
                    <span className="font-semibold uppercase tracking-wide text-muted-foreground">
                      Evidence Timestamps
                    </span>
                    <div className="mt-1 flex flex-wrap gap-1 font-mono text-foreground">
                      {incident.evidence_timestamps.length > 0 ? (
                        incident.evidence_timestamps.map((ts, idx) => (
                          <span
                            key={`${incident.id}-ev-${idx}`}
                            title={ts}
                            className="rounded bg-background px-1.5 py-0.5 border border-border"
                          >
                            {formatTimestamp(ts)}
                          </span>
                        ))
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </div>
                  </div>
                </div>

                <details
                  open={isSelected}
                  className="mt-3 rounded-md border border-border/80 bg-card/70"
                  data-testid={`incident-report-details-${incident.id}`}
                >
                  <summary className="flex cursor-pointer select-none items-center gap-2 px-3 py-2 text-xs font-medium text-foreground hover:bg-muted/50">
                    <FileText className="h-3.5 w-3.5 text-muted-foreground" />
                    <span>Incident Report (Markdown)</span>
                  </summary>
                  <div className="border-t border-border/70 px-3 py-2.5">
                    <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-foreground">
                      {incident.report_markdown || "No report markdown provided."}
                    </pre>
                  </div>
                </details>
              </div>
            );
          })
        )}
      </CardContent>
    </Card>
  );
}
