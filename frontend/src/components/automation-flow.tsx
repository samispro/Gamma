"use client";

import * as React from "react";
import {
  Activity,
  ArrowRight,
  Brain,
  CheckCircle2,
  FileText,
  Gauge,
  Radio,
  ShieldCheck,
  Sliders,
} from "lucide-react";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type { AutomationFlowProps } from "@/lib/types";
import { formatTimestamp, formatWatts } from "@/lib/utils";

type StageStatus = "idle" | "active" | "warning" | "critical" | "verified";

interface FlowStage {
  key: string;
  step: number;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  status: StageStatus;
  badgeText: string;
  detail: string;
}

function stageBadgeVariant(status: StageStatus): BadgeProps["variant"] {
  switch (status) {
    case "critical":
      return "destructive";
    case "warning":
      return "warning";
    case "verified":
    case "active":
      return "success";
    default:
      return "outline";
  }
}

function stageCardStyle(status: StageStatus): string {
  switch (status) {
    case "critical":
      return "border-destructive/70 bg-destructive/10";
    case "warning":
      return "border-amber-500/70 bg-amber-500/10";
    case "verified":
    case "active":
      return "border-emerald-500/50 bg-emerald-500/5";
    default:
      return "border-border bg-muted/20";
  }
}

export function AutomationFlow({
  latestTelemetry,
  policy,
  incidents,
  approvals,
  auditEntries,
  latency,
  sourceState,
  streamStatus,
}: AutomationFlowProps) {
  const effectiveCap = policy?.effective_power_cap_w ?? policy?.total_power_cap_w ?? 100;
  const totalPower = latestTelemetry?.total_power_w ?? null;
  const capBreached = totalPower !== null && totalPower > effectiveCap;
  const safetyTripped = Boolean(latestTelemetry?.local_safety?.tripped);

  const openIncidents = incidents.filter((inc) => inc.status !== "resolved");
  const latestIncident = incidents[0] ?? null;
  const pendingApprovals = approvals.filter((a) => a.status === "pending");
  const latestActionAudit = auditEntries.find((e) =>
    ["command_dispatched", "action_auto_executed", "approval_approved", "approval_timeout_default", "policy_shed"].includes(
      e.event_type
    )
  );
  const latestVerifyAudit = auditEntries.find((e) =>
    ["recovery_verified", "recovery_failed", "incident_resolved"].includes(e.event_type)
  );

  const stages: FlowStage[] = [
    {
      key: "measure",
      step: 1,
      label: "Measure",
      icon: Radio,
      status: latestTelemetry ? "active" : "idle",
      badgeText: latestTelemetry ? `seq #${latestTelemetry.seq}` : "waiting",
      detail: latestTelemetry
        ? `${formatWatts(latestTelemetry.total_power_w)} · ${latestTelemetry.bus_voltage_v.toFixed(1)} V · ${latestTelemetry.node}`
        : `Waiting for ${sourceState?.active_node ?? "node"} telemetry`,
    },
    {
      key: "govern",
      step: 2,
      label: "Govern",
      icon: Sliders,
      status: safetyTripped
        ? "critical"
        : capBreached
          ? "warning"
          : policy
            ? "active"
            : "idle",
      badgeText: safetyTripped
        ? "safety trip"
        : capBreached
          ? "cap breach"
          : "enforcing",
      detail: safetyTripped
        ? latestTelemetry?.local_safety?.reason || "Local hardware cutoff active"
        : `Cap ${formatWatts(effectiveCap)} · ${policy?.loads.length ?? 0} circuits`,
    },
    {
      key: "detect",
      step: 3,
      label: "Detect",
      icon: Activity,
      status: openIncidents.length > 0 ? "warning" : latestTelemetry ? "active" : "idle",
      badgeText: openIncidents.length > 0 ? `${openIncidents.length} active` : "nominal",
      detail:
        openIncidents.length > 0
          ? `Flagged: ${openIncidents[0].diagnosis}`
          : latestTelemetry
            ? `Vib ${latestTelemetry.vibration.rms_g.toFixed(3)} g · ${
                latestTelemetry.temperature_c !== null
                  ? `${latestTelemetry.temperature_c.toFixed(1)} °C`
                  : "—"
              }`
            : "Rolling baseline standby",
    },
    {
      key: "diagnose",
      step: 4,
      label: "Diagnose",
      icon: Brain,
      status:
        openIncidents.length > 0
          ? openIncidents[0].confidence < 0.6
            ? "warning"
            : "critical"
          : latestIncident
            ? "verified"
            : "idle",
      badgeText: latestIncident
        ? `${Math.round(latestIncident.confidence * 100)}% conf`
        : "standby",
      detail: latestIncident
        ? `${latestIncident.diagnosis} (${latestIncident.mode ?? "agent"})`
        : "Agent triggered only on anomaly",
    },
    {
      key: "act",
      step: 5,
      label: "Act",
      icon: ShieldCheck,
      status:
        pendingApprovals.length > 0
          ? "critical"
          : latestActionAudit
            ? "active"
            : "idle",
      badgeText:
        pendingApprovals.length > 0
          ? `${pendingApprovals.length} pending`
          : latestActionAudit
            ? "executed"
            : "ready",
      detail:
        pendingApprovals.length > 0
          ? `Awaiting approval: ${pendingApprovals[0].action}`
          : latestActionAudit
            ? latestActionAudit.summary
            : "Action gate & relay dispatcher ready",
    },
    {
      key: "verify",
      step: 6,
      label: "Verify",
      icon: CheckCircle2,
      status:
        latestVerifyAudit?.event_type === "recovery_failed"
          ? "warning"
          : latestVerifyAudit
            ? "verified"
            : "idle",
      badgeText: latestVerifyAudit
        ? latestVerifyAudit.event_type === "recovery_failed"
          ? "unverified"
          : "verified"
        : latency?.latest_ms !== null && latency?.latest_ms !== undefined
          ? `${latency.latest_ms.toFixed(0)} ms RTT`
          : "standby",
      detail: latestVerifyAudit
        ? latestVerifyAudit.summary
        : "Watches post-action telemetry window",
    },
    {
      key: "report",
      step: 7,
      label: "Report",
      icon: FileText,
      status: auditEntries.length > 0 ? "active" : "idle",
      badgeText: `${incidents.length} inc · ${auditEntries.length} logs`,
      detail:
        auditEntries.length > 0
          ? `Latest: ${auditEntries[0].event_type} @ ${formatTimestamp(auditEntries[0].ts)}`
          : "Audit trail & incident reports ready",
    },
  ];

  const recentFlowEvents = auditEntries.slice(0, 4);

  return (
    <Card data-testid="automation-flow">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <Gauge className="h-4 w-4 text-primary" />
              Live Autonomous Control Loop
            </CardTitle>
            <CardDescription>
              Real-time 7-stage GridGuard automation pipeline from sensor ingestion to verified incident report
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant={streamStatus === "connected" || streamStatus === "fallback_sse" ? "success" : "outline"} className="font-mono">
              Source: {sourceState?.source ?? "unknown"} ({sourceState?.active_node ?? "—"})
            </Badge>
            {pendingApprovals.length > 0 && (
              <Badge variant="destructive">
                Human Decision Required ({pendingApprovals.length})
              </Badge>
            )}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-7">
          {stages.map((stage, idx) => {
            const Icon = stage.icon;
            return (
              <div key={stage.key} className="relative flex items-stretch">
                <div
                  data-testid={`flow-stage-${stage.key}`}
                  className={`flex w-full flex-col justify-between rounded-lg border p-2.5 transition-colors ${stageCardStyle(
                    stage.status
                  )}`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="flex items-center gap-1.5 text-xs font-semibold">
                      <Icon className="h-3.5 w-3.5 text-primary" />
                      {stage.step}. {stage.label}
                    </span>
                  </div>
                  <div className="mt-1.5">
                    <Badge
                      variant={stageBadgeVariant(stage.status)}
                      className="text-[10px] font-mono"
                    >
                      {stage.badgeText}
                    </Badge>
                  </div>
                  <p className="mt-1.5 line-clamp-2 text-[11px] leading-snug text-muted-foreground">
                    {stage.detail}
                  </p>
                </div>
                {idx < stages.length - 1 && (
                  <div className="hidden items-center px-0.5 text-muted-foreground/60 lg:flex">
                    <ArrowRight className="h-3.5 w-3.5 shrink-0" />
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <div className="rounded-lg border border-border bg-muted/20 p-3">
          <div className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Recent Automation Trace
          </div>
          {recentFlowEvents.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              No automation events recorded yet. Trigger a fault scenario or stream live ESP32 data to watch each stage fire.
            </p>
          ) : (
            <div className="space-y-1">
              {recentFlowEvents.map((ev) => (
                <div
                  key={ev.id}
                  className="flex flex-wrap items-center justify-between gap-2 text-xs"
                >
                  <div className="flex items-center gap-2">
                    <Badge
                      variant={
                        ev.severity === "critical"
                          ? "destructive"
                          : ev.severity === "warning"
                            ? "warning"
                            : "outline"
                      }
                      className="font-mono text-[10px]"
                    >
                      {ev.event_type}
                    </Badge>
                    <span className="text-foreground">{ev.summary}</span>
                  </div>
                  <span className="font-mono text-[11px] text-muted-foreground">
                    {formatTimestamp(ev.ts)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
