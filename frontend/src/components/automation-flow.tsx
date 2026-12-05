"use client";

import * as React from "react";
import { animate } from "animejs";
import {
  Activity,
  Brain,
  CheckCircle2,
  FileText,
  Gauge,
  Radio,
  ShieldCheck,
  Sliders,
  Zap,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type { AutomationFlowProps } from "@/lib/types";
import { formatTimestamp, formatWatts } from "@/lib/utils";

type StageKey =
  | "measure"
  | "govern"
  | "detect"
  | "diagnose"
  | "act"
  | "verify"
  | "report";

type StageStatus = "idle" | "active" | "warning" | "critical" | "verified";

interface InspectorMetric {
  label: string;
  value: string;
  highlight?: "yellow" | "red" | "white";
}

interface FlowStage {
  key: StageKey;
  step: number;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  status: StageStatus;
  badgeText: string;
  detail: string;
  inspectorTitle: string;
  inspectorSummary: string;
  metrics: InspectorMetric[];
}

function stageBadgeClasses(status: StageStatus, isFiring: boolean): string {
  if (status === "critical") {
    return "border-[#EF4444] bg-[#EF4444] text-white font-semibold";
  }
  if (isFiring || status === "warning") {
    return "border-[#FACC15] bg-[#FACC15] text-black font-semibold";
  }
  if (status === "verified") {
    return "border-white/40 bg-white/10 text-white";
  }
  if (status === "active") {
    return "border-[#FACC15]/50 bg-[#FACC15]/10 text-[#FACC15]";
  }
  return "border-[#262626] bg-[#141414] text-[#8A8A8A]";
}

function stageCardClasses(
  status: StageStatus,
  isFiring: boolean,
  isInspected: boolean
): string {
  if (status === "critical") {
    return isInspected
      ? "border-[#EF4444] bg-[#1C0808] ring-1 ring-[#EF4444]/60"
      : "border-[#EF4444]/80 bg-[#180707]";
  }
  if (isFiring) {
    return "border-[#FACC15] bg-[#171405] ring-1 ring-[#FACC15]/50";
  }
  if (isInspected) {
    return "border-white/70 bg-[#121212]";
  }
  if (status === "verified") {
    return "border-white/30 bg-[#0D0D0D] hover:border-white/60";
  }
  if (status === "active" || status === "warning") {
    return "border-[#262626] bg-[#0D0D0D] hover:border-[#FACC15]/60";
  }
  return "border-[#262626] bg-[#080808] opacity-80 hover:border-[#404040]";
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
  const conduitSvgRef = React.useRef<SVGSVGElement | null>(null);
  const [pinnedStage, setPinnedStage] = React.useState<StageKey | null>(null);
  const [hoveredStage, setHoveredStage] = React.useState<StageKey | null>(null);

  const effectiveCap =
    policy?.effective_power_cap_w ?? policy?.total_power_cap_w ?? 100;
  const totalPower = latestTelemetry?.total_power_w ?? null;
  const capBreached = totalPower !== null && totalPower > effectiveCap;
  const safetyTripped = Boolean(latestTelemetry?.local_safety?.tripped);
  const headroomW = totalPower !== null ? effectiveCap - totalPower : null;

  const openIncidents = incidents.filter((inc) => inc.status !== "resolved");
  const latestIncident = incidents[0] ?? null;
  const pendingApprovals = approvals.filter((a) => a.status === "pending");
  const latestActionAudit = auditEntries.find((e) =>
    [
      "command_dispatched",
      "action_auto_executed",
      "approval_approved",
      "approval_timeout_default",
      "policy_shed",
    ].includes(e.event_type)
  );
  const latestVerifyAudit = auditEntries.find((e) =>
    ["recovery_verified", "recovery_failed", "incident_resolved"].includes(
      e.event_type
    )
  );

  // Determine currently firing / highest-priority stage automatically
  const firingStageKey: StageKey = React.useMemo(() => {
    if (pendingApprovals.length > 0) return "act";
    if (safetyTripped) return "govern";
    if (openIncidents.length > 0 && openIncidents[0].status === "mitigating") {
      return "act";
    }
    if (openIncidents.length > 0) return "diagnose";
    if (capBreached) return "govern";
    if (
      latestVerifyAudit &&
      latestVerifyAudit.event_type === "recovery_verified" &&
      auditEntries[0]?.id === latestVerifyAudit.id
    ) {
      return "verify";
    }
    if (
      latestActionAudit &&
      auditEntries[0]?.id === latestActionAudit.id
    ) {
      return "act";
    }
    if (latestTelemetry?.anomaly_detected) return "detect";
    if (latestTelemetry) return "measure";
    return "measure";
  }, [
    pendingApprovals.length,
    safetyTripped,
    openIncidents,
    capBreached,
    latestVerifyAudit,
    latestActionAudit,
    auditEntries,
    latestTelemetry,
  ]);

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
      inspectorTitle: "Stage 1 · Real-Time Sensor Ingestion",
      inspectorSummary: latestTelemetry
        ? `Streaming live 12 V DC bus & multi-sensor telemetry from ${latestTelemetry.node} (${latestTelemetry.source}).`
        : "Awaiting live telemetry packets over MQTT / WebSocket bridge.",
      metrics: [
        {
          label: "Sequence",
          value: latestTelemetry ? `#${latestTelemetry.seq}` : "—",
          highlight: "yellow",
        },
        {
          label: "Bus Voltage",
          value: latestTelemetry
            ? `${latestTelemetry.bus_voltage_v.toFixed(2)} V`
            : "—",
        },
        {
          label: "Total Power",
          value:
            totalPower !== null ? formatWatts(totalPower) : "—",
          highlight: capBreached ? "red" : "white",
        },
        {
          label: "Temperature",
          value:
            latestTelemetry?.temperature_c !== null &&
            latestTelemetry?.temperature_c !== undefined
              ? `${latestTelemetry.temperature_c.toFixed(1)} °C`
              : "—",
        },
      ],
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
      inspectorTitle: "Stage 2 · Deterministic Policy & Cap Governance",
      inspectorSummary: safetyTripped
        ? `Hardware safety interlock tripped: ${latestTelemetry?.local_safety?.reason || "Local cutoff"}`
        : capBreached
          ? `Power draw exceeds effective policy cap by ${formatWatts(Math.abs(headroomW ?? 0))}. Shedding order engaged.`
          : "Deterministic power cap, priority ranking, and quiet-hours envelopes are actively enforced.",
      metrics: [
        {
          label: "Effective Cap",
          value: formatWatts(effectiveCap),
          highlight: "yellow",
        },
        {
          label: "Headroom",
          value:
            headroomW !== null
              ? `${headroomW >= 0 ? "+" : ""}${headroomW.toFixed(1)} W`
              : "—",
          highlight: headroomW !== null && headroomW < 0 ? "red" : "white",
        },
        {
          label: "Quiet Hours",
          value: policy?.quiet_hours?.active_now ? "Active" : "Inactive",
        },
        {
          label: "Local Safety",
          value: safetyTripped ? "TRIPPED" : "Nominal",
          highlight: safetyTripped ? "red" : "white",
        },
      ],
    },
    {
      key: "detect",
      step: 3,
      label: "Detect",
      icon: Activity,
      status:
        openIncidents.length > 0 || latestTelemetry?.anomaly_detected
          ? "warning"
          : latestTelemetry
            ? "active"
            : "idle",
      badgeText:
        openIncidents.length > 0
          ? `${openIncidents.length} active`
          : latestTelemetry?.anomaly_detected
            ? "anomaly"
            : "nominal",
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
      inspectorTitle: "Stage 3 · Rolling Anomaly & Fault Detection",
      inspectorSummary:
        openIncidents.length > 0
          ? `Active anomaly flags detected on ${openIncidents[0].node}: ${openIncidents[0].diagnosis}.`
          : "Evaluating rolling vibration RMS, thermal ramp, over-current, and sensor liveness windows.",
      metrics: [
        {
          label: "Vibration RMS",
          value: latestTelemetry
            ? `${latestTelemetry.vibration.rms_g.toFixed(3)} g`
            : "—",
          highlight:
            latestTelemetry &&
            policy &&
            latestTelemetry.vibration.rms_g >= policy.thresholds.vibration_rms_warn_g
              ? "yellow"
              : "white",
        },
        {
          label: "Peak Freq",
          value: latestTelemetry
            ? `${latestTelemetry.vibration.dominant_freq_hz.toFixed(1)} Hz`
            : "—",
        },
        {
          label: "Open Incidents",
          value: String(openIncidents.length),
          highlight: openIncidents.length > 0 ? "yellow" : "white",
        },
        {
          label: "Sensor Valid",
          value: latestTelemetry
            ? latestTelemetry.vibration.valid
              ? "Valid"
              : "Invalid"
            : "—",
          highlight:
            latestTelemetry && !latestTelemetry.vibration.valid ? "red" : "white",
        },
      ],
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
      inspectorTitle: "Stage 4 · Root-Cause Diagnosis Engine",
      inspectorSummary: latestIncident
        ? latestIncident.reasoning || `Classified ${latestIncident.diagnosis} with ${Math.round(latestIncident.confidence * 100)}% confidence.`
        : "Diagnostic engine stays dormant during nominal operation and activates only on confirmed anomaly triggers.",
      metrics: [
        {
          label: "Diagnosis",
          value: latestIncident ? latestIncident.diagnosis : "none",
          highlight: openIncidents.length > 0 ? "red" : "yellow",
        },
        {
          label: "Confidence",
          value: latestIncident
            ? `${Math.round(latestIncident.confidence * 100)}%`
            : "—",
        },
        {
          label: "Mode",
          value: latestIncident ? latestIncident.mode : "standby",
        },
        {
          label: "Target Load",
          value: latestIncident?.target_load_id ?? "—",
        },
      ],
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
      inspectorTitle: "Stage 5 · Risk-Gated Action & Human Approval",
      inspectorSummary:
        pendingApprovals.length > 0
          ? `Approval required for ${pendingApprovals[0].action} on ${pendingApprovals[0].target_load_name ?? pendingApprovals[0].target_load_id ?? "bus"}. Safe default: ${pendingApprovals[0].safe_default_action}.`
          : latestActionAudit
            ? `Last action: ${latestActionAudit.summary} (${latestActionAudit.event_type}).`
            : "Low-risk sheddable actions execute automatically; critical or uncertain actions route to the approval queue.",
      metrics: [
        {
          label: "Pending Approvals",
          value: String(pendingApprovals.length),
          highlight: pendingApprovals.length > 0 ? "red" : "white",
        },
        {
          label: "Last Action",
          value: latestActionAudit?.event_type ?? "ready",
          highlight: "yellow",
        },
        {
          label: "Safe Default",
          value: policy?.approval?.safe_default_action ?? "shed_lowest_priority",
        },
        {
          label: "Approval Timeout",
          value: `${policy?.approval?.timeout_seconds ?? 15}s`,
        },
      ],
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
      inspectorTitle: "Stage 6 · Closed-Loop Recovery Verification",
      inspectorSummary: latestVerifyAudit
        ? latestVerifyAudit.summary
        : "Confirms relay acknowledgments and verifies that bus draw, temperature, and vibration return inside policy envelopes.",
      metrics: [
        {
          label: "Recovery Status",
          value: latestIncident?.recovery_status ?? "standby",
          highlight:
            latestIncident?.recovery_status === "verified" ? "yellow" : "white",
        },
        {
          label: "Latest RTT",
          value:
            latency?.latest_ms !== null && latency?.latest_ms !== undefined
              ? `${latency.latest_ms.toFixed(0)} ms`
              : "—",
          highlight: "yellow",
        },
        {
          label: "Avg RTT",
          value:
            latency?.avg_ms !== null && latency?.avg_ms !== undefined
              ? `${latency.avg_ms.toFixed(0)} ms`
              : "—",
        },
        {
          label: "P95 RTT",
          value:
            latency?.p95_ms !== null && latency?.p95_ms !== undefined
              ? `${latency.p95_ms.toFixed(0)} ms`
              : "—",
        },
      ],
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
      inspectorTitle: "Stage 7 · Immutable Audit & Incident Reporting",
      inspectorSummary:
        auditEntries.length > 0
          ? `Recorded ${auditEntries.length} audit events and ${incidents.length} incident dossiers. Most recent: ${auditEntries[0].summary}.`
          : "All autonomous decisions, approvals, and command acknowledgments are persisted for full traceability.",
      metrics: [
        {
          label: "Total Incidents",
          value: String(incidents.length),
          highlight: "yellow",
        },
        {
          label: "Audit Entries",
          value: String(auditEntries.length),
        },
        {
          label: "Latest Event",
          value: auditEntries[0]?.event_type ?? "none",
        },
        {
          label: "Updated",
          value: auditEntries[0] ? formatTimestamp(auditEntries[0].ts) : "—",
        },
      ],
    },
  ];

  const activeStageKey = pinnedStage ?? hoveredStage ?? firingStageKey;
  const inspectedStage =
    stages.find((s) => s.key === activeStageKey) ?? stages[0];
  const firingIndex = Math.max(
    0,
    stages.findIndex((s) => s.key === firingStageKey)
  );
  const firingStage = stages[firingIndex];

  // Anime.js v5 signal conduit animations
  React.useEffect(() => {
    if (typeof window === "undefined") return;
    const svg = conduitSvgRef.current;
    if (!svg) return;

    const anims: Array<{ pause: () => unknown; cancel?: () => unknown }> = [];
    try {
      const packets = svg.querySelectorAll(".gg-flow-packet");
      if (packets.length > 0) {
        anims.push(
          animate(packets, {
            strokeDashoffset: [120, 0],
            duration: 1500,
            ease: "linear",
            loop: true,
          })
        );
      }

      const activeHalo = svg.querySelectorAll(".gg-active-stage-halo");
      if (activeHalo.length > 0) {
        anims.push(
          animate(activeHalo, {
            opacity: [0.25, 1, 0.25],
            r: [8, 13, 8],
            duration: firingStage.status === "critical" ? 850 : 1600,
            ease: "inOutSine",
            loop: true,
          })
        );
      }
    } catch {
      // Safe fallback in jsdom/headless test environments
    }

    return () => {
      for (const a of anims) {
        try {
          a.pause();
          a.cancel?.();
        } catch {
          // ignore cleanup errors
        }
      }
    };
  }, [firingStageKey, firingStage.status, latestTelemetry?.seq]);

  const recentFlowEvents = auditEntries.slice(0, 5);
  const isStreamLive =
    streamStatus === "connected" || streamStatus === "fallback_sse";

  // Conduit geometry: 7 evenly spaced centers across 1050px
  const conduitW = 1050;
  const stageCenters = stages.map((_, idx) => (conduitW / 7) * idx + conduitW / 14);
  const firingX = stageCenters[firingIndex] ?? stageCenters[0];

  return (
    <Card
      data-testid="automation-flow"
      className="border-[#262626] bg-[#0A0A0A] text-white shadow-none"
    >
      <CardHeader className="border-b border-[#262626] pb-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-base font-semibold tracking-tight text-white">
              <span className="flex h-6 w-6 items-center justify-center rounded border border-[#FACC15]/50 bg-[#FACC15]/10 text-[#FACC15]">
                <Gauge className="h-3.5 w-3.5" />
              </span>
              Live Autonomous Control Loop
            </CardTitle>
            <CardDescription className="mt-0.5 text-xs text-[#A3A3A3]">
              7-stage GridGuard automation pipeline · click or hover any stage to inspect live loop telemetry
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant="outline"
              className={`font-mono text-[11px] ${
                isStreamLive
                  ? "border-[#FACC15]/60 bg-[#FACC15]/10 text-[#FACC15]"
                  : "border-[#262626] bg-[#121212] text-[#A3A3A3]"
              }`}
            >
              Source: {sourceState?.source ?? "unknown"} (
              {sourceState?.active_node ?? "—"})
            </Badge>
            <Badge
              variant="outline"
              className="border-[#262626] bg-[#121212] font-mono text-[11px] text-white"
            >
              <Zap className="mr-1 h-3 w-3 text-[#FACC15]" />
              Active: {firingStage.step}. {firingStage.label}
            </Badge>
            {pendingApprovals.length > 0 && (
              <Badge
                variant="destructive"
                className="bg-[#EF4444] font-mono text-[11px] text-white"
              >
                Human Decision Required ({pendingApprovals.length})
              </Badge>
            )}
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-4 pt-4">
        {/* Animated Horizontal SVG Signal Conduit */}
        <div
          className="hidden rounded-lg border border-[#262626] bg-[#050505] px-2 py-1.5 lg:block"
          aria-hidden="true"
        >
          <svg
            ref={conduitSvgRef}
            viewBox={`0 0 ${conduitW} 34`}
            className="h-8 w-full"
            data-testid="automation-flow-conduit"
          >
            {/* Base dark conduit track */}
            <line
              x1={stageCenters[0]}
              y1={17}
              x2={stageCenters[stageCenters.length - 1]}
              y2={17}
              stroke="#262626"
              strokeWidth="2.5"
              strokeLinecap="round"
            />
            {/* Energized conduit up to firing stage */}
            <line
              x1={stageCenters[0]}
              y1={17}
              x2={firingX}
              y2={17}
              stroke={firingStage.status === "critical" ? "#EF4444" : "#FACC15"}
              strokeWidth="2.5"
              strokeLinecap="round"
              strokeOpacity="0.85"
            />
            {/* Moving electric-yellow data packets across full loop */}
            {latestTelemetry && (
              <line
                x1={stageCenters[0]}
                y1={17}
                x2={stageCenters[stageCenters.length - 1]}
                y2={17}
                stroke="#FFE600"
                strokeWidth="3"
                strokeLinecap="round"
                strokeDasharray="14 106"
                className="gg-flow-packet"
              />
            )}
            {/* Junction nodes for each of the 7 stages */}
            {stages.map((stage, idx) => {
              const cx = stageCenters[idx];
              const isFiring = stage.key === firingStageKey;
              const isPast = idx <= firingIndex;
              const isCrit = stage.status === "critical";
              const dotFill = isCrit
                ? "#EF4444"
                : isFiring
                  ? "#FFE600"
                  : isPast && latestTelemetry
                    ? "#FACC15"
                    : "#262626";
              return (
                <g key={`conduit-node-${stage.key}`}>
                  {isFiring && (
                    <circle
                      cx={cx}
                      cy={17}
                      r="10"
                      fill="none"
                      stroke={isCrit ? "#EF4444" : "#FACC15"}
                      strokeWidth="2"
                      className="gg-active-stage-halo"
                    />
                  )}
                  <circle
                    cx={cx}
                    cy={17}
                    r={isFiring ? 5.5 : 4}
                    fill={dotFill}
                    stroke="#050505"
                    strokeWidth="1.5"
                  />
                </g>
              );
            })}
          </svg>
        </div>

        {/* 7 Interactive Pipeline Stage Cards (non-button divs for strict Judge Mode compliance) */}
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-7">
          {stages.map((stage) => {
            const Icon = stage.icon;
            const isFiring = stage.key === firingStageKey;
            const isInspected = stage.key === activeStageKey;
            return (
              <div
                key={stage.key}
                data-testid={`flow-stage-${stage.key}`}
                data-firing={isFiring ? "true" : "false"}
                onClick={() =>
                  setPinnedStage((prev) => (prev === stage.key ? null : stage.key))
                }
                onMouseEnter={() => setHoveredStage(stage.key)}
                onMouseLeave={() => setHoveredStage(null)}
                className={`flex cursor-pointer flex-col justify-between rounded-lg border p-2.5 transition-all ${stageCardClasses(
                  stage.status,
                  isFiring,
                  isInspected
                )}`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="flex items-center gap-1.5 text-xs font-semibold text-white">
                    <Icon
                      className={`h-3.5 w-3.5 shrink-0 ${
                        stage.status === "critical"
                          ? "text-[#EF4444]"
                          : isFiring || stage.status === "active" || stage.status === "warning"
                            ? "text-[#FACC15]"
                            : "text-[#8A8A8A]"
                      }`}
                    />
                    {stage.step}. {stage.label}
                  </span>
                  {isFiring && (
                    <span
                      className={`h-2 w-2 shrink-0 rounded-full ${
                        stage.status === "critical"
                          ? "bg-[#EF4444]"
                          : "bg-[#FACC15]"
                      }`}
                    />
                  )}
                </div>

                <div className="mt-2">
                  <Badge
                    variant="outline"
                    className={`font-mono text-[10px] ${stageBadgeClasses(
                      stage.status,
                      isFiring
                    )}`}
                  >
                    {stage.badgeText}
                  </Badge>
                </div>

                <p className="mt-1.5 line-clamp-2 text-[11px] leading-snug text-[#A3A3A3]">
                  {stage.detail}
                </p>
              </div>
            );
          })}
        </div>

        {/* Sleek Live Stage Inspector Strip */}
        <div
          data-testid="automation-stage-inspector"
          className="rounded-lg border border-[#262626] bg-[#050505] p-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#262626] pb-2">
            <div className="flex items-center gap-2">
              <span className="inline-block h-2 w-2 rounded-full bg-[#FACC15]" />
              <span className="text-xs font-semibold text-white">
                {inspectedStage.inspectorTitle}
              </span>
              {pinnedStage && (
                <span
                  onClick={() => setPinnedStage(null)}
                  className="cursor-pointer rounded border border-[#FACC15]/40 bg-[#FACC15]/10 px-1.5 py-0.5 font-mono text-[10px] text-[#FACC15]"
                >
                  Pinned · click to auto-follow
                </span>
              )}
            </div>
            <span className="font-mono text-[10px] uppercase tracking-wider text-[#8A8A8A]">
              {inspectedStage.key === firingStageKey
                ? "Currently Firing"
                : "Stage Inspector"}
            </span>
          </div>

          <p className="mt-2 text-xs text-[#D4D4D4]">
            {inspectedStage.inspectorSummary}
          </p>

          <div className="mt-2.5 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            {inspectedStage.metrics.map((m) => (
              <div
                key={m.label}
                className="rounded border border-[#262626] bg-[#0D0D0D] px-2.5 py-1.5"
              >
                <div className="text-[10px] uppercase tracking-wide text-[#8A8A8A]">
                  {m.label}
                </div>
                <div
                  className={`mt-0.5 truncate font-mono text-xs font-semibold ${
                    m.highlight === "red"
                      ? "text-[#EF4444]"
                      : m.highlight === "yellow"
                        ? "text-[#FACC15]"
                        : "text-white"
                  }`}
                >
                  {m.value}
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* Live Action Flow Event Stream */}
        <div className="rounded-lg border border-[#262626] bg-[#0D0D0D] p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-[#A3A3A3]">
              Action Flow Event Stream
            </span>
            <span className="font-mono text-[10px] text-[#737373]">
              {recentFlowEvents.length} recent transitions
            </span>
          </div>
          {recentFlowEvents.length === 0 ? (
            <p className="text-xs text-[#8A8A8A]">
              No automation events recorded yet. Trigger a fault scenario or stream live ESP32 data to watch each stage fire.
            </p>
          ) : (
            <div className="space-y-1.5">
              {recentFlowEvents.map((ev) => {
                const isCrit =
                  ev.severity === "critical" || ev.severity === "error";
                const isWarn = ev.severity === "warning";
                return (
                  <div
                    key={ev.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border border-[#262626] bg-[#050505] px-2.5 py-1.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                          isCrit
                            ? "bg-[#EF4444]"
                            : isWarn
                              ? "bg-[#FACC15]"
                              : "bg-white"
                        }`}
                      />
                      <Badge
                        variant="outline"
                        className={`font-mono text-[10px] ${
                          isCrit
                            ? "border-[#EF4444]/70 bg-[#EF4444]/15 text-[#EF4444]"
                            : isWarn
                              ? "border-[#FACC15]/60 bg-[#FACC15]/10 text-[#FACC15]"
                              : "border-[#262626] bg-[#141414] text-[#D4D4D4]"
                        }`}
                      >
                        {ev.event_type}
                      </Badge>
                      {(ev.actor || ev.source) && (
                        <span className="font-mono text-[10px] text-[#8A8A8A]">
                          [{ev.actor || ev.source}]
                        </span>
                      )}
                      <span className="text-[#E5E5E5]">{ev.summary}</span>
                    </div>
                    <span className="font-mono text-[11px] text-[#737373]">
                      {formatTimestamp(ev.ts)}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
