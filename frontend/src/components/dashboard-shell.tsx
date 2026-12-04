"use client";

import * as React from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  Eye,
  Radio,
  RefreshCw,
  ShieldCheck,
  WifiOff,
  Zap,
} from "lucide-react";
import { ApprovalQueue } from "@/components/approval-queue";
import { AuditLog } from "@/components/audit-log";
import { AutomationFlow } from "@/components/automation-flow";
import { CircuitTopology } from "@/components/circuit-topology";
import { IncidentFeed } from "@/components/incident-feed";
import { LoadCards } from "@/components/load-cards";
import { MachineHealthCharts } from "@/components/machine-health-charts";
import { OperatorConsole } from "@/components/operator-console";
import { PolicyView } from "@/components/policy-view";
import { PowerCapChart } from "@/components/power-cap-chart";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import {
  ApiError,
  addTopologyCircuit,
  approveAction,
  deleteTopologyCircuit,
  denyAction,
  getApiBaseUrl,
  getApprovals,
  getAuditLog,
  getHealth,
  getIncidents,
  getLatencyMetrics,
  getLatestTelemetry,
  getLoads,
  getPolicy,
  getSource,
  getTelemetryHistory,
  getTopology,
  setSource,
  triggerSimulatorScenario,
} from "@/lib/api";
import type {
  ApprovalItem,
  AuditLogEntry,
  AuditQueryParams,
  CircuitCreateInput,
  DashboardShellProps,
  HealthResponse,
  Incident,
  LatencyMetrics,
  LoadState,
  PolicyConfig,
  SimulatorScenario,
  SourceState,
  StreamConnectionStatus,
  StreamEvent,
  StreamTransport,
  TelemetryPayload,
  TelemetrySource,
  TopologyResponse,
} from "@/lib/types";
import { formatTimestamp } from "@/lib/utils";
import { GridGuardStreamClient, getSseUrl, getWsUrl } from "@/lib/ws";

const MAX_HISTORY_POINTS = 120;
const MAX_AUDIT_ENTRIES = 200;
const MAX_INCIDENTS = 50;
const DEFAULT_POLL_INTERVAL_MS = 2000;

function resolvePollIntervalMs(): number {
  const raw = process.env.NEXT_PUBLIC_POLL_INTERVAL_MS;
  if (!raw) return DEFAULT_POLL_INTERVAL_MS;
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < 500) {
    return DEFAULT_POLL_INTERVAL_MS;
  }
  return parsed;
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

function extractErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.detail;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return "Backend API unreachable";
}

function mergeTelemetryHistory(
  prev: TelemetryPayload[],
  incoming: TelemetryPayload
): TelemetryPayload[] {
  const map = new Map<string, TelemetryPayload>();
  for (const item of prev) {
    map.set(`${item.node}:${item.epoch_ms}:${item.seq}`, item);
  }
  map.set(`${incoming.node}:${incoming.epoch_ms}:${incoming.seq}`, incoming);
  const sorted = Array.from(map.values()).sort(
    (a, b) => a.epoch_ms - b.epoch_ms || a.seq - b.seq
  );
  if (sorted.length > MAX_HISTORY_POINTS) {
    return sorted.slice(sorted.length - MAX_HISTORY_POINTS);
  }
  return sorted;
}

function upsertById<T extends { id: string | number }>(
  prev: T[],
  incoming: T,
  maxItems: number
): T[] {
  const key = String(incoming.id);
  const filtered = prev.filter((item) => String(item.id) !== key);
  return [incoming, ...filtered].slice(0, maxItems);
}

function mergeTelemetryLoadsIntoLoadState(
  existing: LoadState[],
  telemetry: TelemetryPayload,
  policy: PolicyConfig | null
): LoadState[] {
  if (!Array.isArray(telemetry.loads) || telemetry.loads.length === 0) {
    return existing;
  }
  const existingMap = new Map(existing.map((l) => [l.id, l]));
  const policyMap = new Map((policy?.loads ?? []).map((l) => [l.id, l]));

  return telemetry.loads.map((tLoad) => {
    const prev = existingMap.get(tLoad.id);
    const pol = policyMap.get(tLoad.id);
    return {
      ...prev,
      ...tLoad,
      source: telemetry.source,
      node: telemetry.node,
      max_current_a:
        tLoad.max_current_a ?? prev?.max_current_a ?? pol?.max_current_a ?? 0,
      critical: tLoad.critical ?? prev?.critical ?? pol?.critical ?? false,
      sheddable:
        tLoad.sheddable ??
        prev?.sheddable ??
        pol?.sheddable ??
        !(tLoad.critical ?? pol?.critical ?? false),
      updated_at: telemetry.ts,
    };
  });
}

export function DashboardShell({
  initialJudgeMode = false,
  lockedJudgeRoute = false,
}: DashboardShellProps) {
  const judgeMode = Boolean(lockedJudgeRoute || initialJudgeMode);

  const [health, setHealth] = React.useState<HealthResponse | null>(null);
  const [latestTelemetry, setLatestTelemetry] =
    React.useState<TelemetryPayload | null>(null);
  const [telemetryHistory, setTelemetryHistory] = React.useState<
    TelemetryPayload[]
  >([]);
  const [loads, setLoads] = React.useState<LoadState[]>([]);
  const [incidents, setIncidents] = React.useState<Incident[]>([]);
  const [approvals, setApprovals] = React.useState<ApprovalItem[]>([]);
  const [auditEntries, setAuditEntries] = React.useState<AuditLogEntry[]>([]);
  const [latencyMetrics, setLatencyMetrics] =
    React.useState<LatencyMetrics | null>(null);
  const [policy, setPolicy] = React.useState<PolicyConfig | null>(null);
  const [sourceState, setSourceState] = React.useState<SourceState | null>(null);
  const [topology, setTopology] = React.useState<TopologyResponse | null>(null);

  const [streamStatus, setStreamStatus] =
    React.useState<StreamConnectionStatus>("disconnected");
  const [streamTransport, setStreamTransport] =
    React.useState<StreamTransport>("none");

  const [isLoading, setIsLoading] = React.useState<boolean>(true);
  const [isRefreshing, setIsRefreshing] = React.useState<boolean>(false);
  const [backendReachable, setBackendReachable] = React.useState<
    boolean | null
  >(null);
  const [connectionError, setConnectionError] = React.useState<string | null>(
    null
  );
  const [lastUpdatedAt, setLastUpdatedAt] = React.useState<string | null>(null);

  const [auditFilters, setAuditFilters] = React.useState<AuditQueryParams>({
    severity: "all",
  });
  const auditFiltersRef = React.useRef<AuditQueryParams>(auditFilters);
  React.useEffect(() => {
    auditFiltersRef.current = auditFilters;
  }, [auditFilters]);

  const policyRef = React.useRef<PolicyConfig | null>(policy);
  React.useEffect(() => {
    policyRef.current = policy;
  }, [policy]);

  const activeSourceRef = React.useRef<TelemetrySource | null>(
    sourceState?.source ?? null
  );
  React.useEffect(() => {
    activeSourceRef.current = sourceState?.source ?? null;
  }, [sourceState]);

  const mountedRef = React.useRef<boolean>(true);
  const unmountControllerRef = React.useRef<AbortController | null>(null);
  const activeSnapshotControllerRef = React.useRef<AbortController | null>(null);
  React.useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    unmountControllerRef.current = controller;
    return () => {
      mountedRef.current = false;
      controller.abort();
      unmountControllerRef.current = null;
      activeSnapshotControllerRef.current?.abort();
      activeSnapshotControllerRef.current = null;
    };
  }, []);

  const [pendingApprovalId, setPendingApprovalId] = React.useState<
    string | null
  >(null);
  const [operatorBusy, setOperatorBusy] = React.useState<boolean>(false);
  const [activeScenario, setActiveScenario] =
    React.useState<SimulatorScenario | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);
  const [actionFeedback, setActionFeedback] = React.useState<string | null>(
    null
  );

  const fetchSnapshot = React.useCallback(
    async (signal?: AbortSignal, showSpinner = false) => {
      if (!mountedRef.current || signal?.aborted) {
        return;
      }

      const snapshotController = new AbortController();
      activeSnapshotControllerRef.current?.abort();
      activeSnapshotControllerRef.current = snapshotController;

      const onExternalAbort = () => {
        snapshotController.abort();
      };
      if (signal) {
        if (signal.aborted) {
          snapshotController.abort();
        } else {
          signal.addEventListener("abort", onExternalAbort, { once: true });
        }
      }

      if (showSpinner && mountedRef.current) {
        setIsRefreshing(true);
      }

      try {
        const activeAuditParams = judgeMode
          ? { limit: 50 }
          : { ...auditFiltersRef.current, limit: 50 };

        const results = await Promise.allSettled([
          getHealth(snapshotController.signal),
          getLatestTelemetry(snapshotController.signal),
          getTelemetryHistory({ limit: 60 }, snapshotController.signal),
          getLoads(snapshotController.signal),
          getIncidents({ limit: 25 }, snapshotController.signal),
          getApprovals(undefined, snapshotController.signal),
          getAuditLog(activeAuditParams, snapshotController.signal),
          getLatencyMetrics(snapshotController.signal),
          getPolicy(snapshotController.signal),
          getSource(snapshotController.signal),
          getTopology(snapshotController.signal),
        ]);

        if (!mountedRef.current || snapshotController.signal.aborted) {
          return;
        }

        const [
          healthRes,
          latestRes,
          historyRes,
          loadsRes,
          incidentsRes,
          approvalsRes,
          auditRes,
          latencyRes,
          policyRes,
          sourceRes,
          topologyRes,
        ] = results;

        const hasTelemetryPayload =
          latestRes.status === "fulfilled" && latestRes.value !== null;
        const nonLatestResults = [
          healthRes,
          historyRes,
          loadsRes,
          incidentsRes,
          approvalsRes,
          auditRes,
          latencyRes,
          policyRes,
          sourceRes,
        ];
        const nonLatestFulfilledCount = nonLatestResults.filter(
          (r) => r.status === "fulfilled"
        ).length;
        const isReachable =
          healthRes.status === "fulfilled" ||
          hasTelemetryPayload ||
          nonLatestFulfilledCount > 0;

        const nonAbortErrors = results
          .filter((r): r is PromiseRejectedResult => r.status === "rejected")
          .map((r) => r.reason)
          .filter((reason) => !isAbortError(reason));

        if (!isReachable && nonAbortErrors.length > 0) {
          setBackendReachable(false);
          setConnectionError(extractErrorMessage(nonAbortErrors[0]));
          setLatestTelemetry(null);
          setTelemetryHistory([]);
          setLoads([]);
          setHealth(null);
          setLatencyMetrics(null);
          setSourceState(null);
          setIsLoading(false);
          setIsRefreshing(false);
          return;
        }

        if (isReachable) {
          setBackendReachable(true);
          setConnectionError(null);
          setLastUpdatedAt(new Date().toISOString());
        }

        if (healthRes.status === "fulfilled") {
          setHealth(healthRes.value);
        }
        if (policyRes.status === "fulfilled") {
          setPolicy(policyRes.value);
        }
        if (sourceRes.status === "fulfilled") {
          setSourceState(sourceRes.value);
        }
        if (latestRes.status === "fulfilled") {
          setLatestTelemetry(latestRes.value);
        }
        if (historyRes.status === "fulfilled") {
          const sortedHistory = [...historyRes.value]
            .sort((a, b) => a.epoch_ms - b.epoch_ms || a.seq - b.seq)
            .slice(-MAX_HISTORY_POINTS);
          setTelemetryHistory(sortedHistory);
        }
        if (loadsRes.status === "fulfilled") {
          setLoads(loadsRes.value);
        }
        if (incidentsRes.status === "fulfilled") {
          setIncidents(incidentsRes.value);
        }
        if (approvalsRes.status === "fulfilled") {
          setApprovals(approvalsRes.value);
        }
        if (auditRes.status === "fulfilled") {
          setAuditEntries(auditRes.value);
        }
        if (latencyRes.status === "fulfilled") {
          setLatencyMetrics(latencyRes.value);
        }
        if (topologyRes.status === "fulfilled") {
          setTopology(topologyRes.value);
        }

        setIsLoading(false);
        setIsRefreshing(false);
      } finally {
        signal?.removeEventListener("abort", onExternalAbort);
        if (activeSnapshotControllerRef.current === snapshotController) {
          activeSnapshotControllerRef.current = null;
        }
      }
    },
    [judgeMode]
  );

  React.useEffect(() => {
    const controller = new AbortController();
    void fetchSnapshot(controller.signal, false);

    const pollMs = resolvePollIntervalMs();
    const timer = setInterval(() => {
      void fetchSnapshot(controller.signal, false);
    }, pollMs);

    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [fetchSnapshot]);

  const fetchSnapshotRef = React.useRef(fetchSnapshot);
  React.useEffect(() => {
    fetchSnapshotRef.current = fetchSnapshot;
  }, [fetchSnapshot]);

  React.useEffect(() => {
    let active = true;
    let prevStreamStatus: StreamConnectionStatus = "disconnected";

    const handleStreamEvent = (event: StreamEvent) => {
      if (!active) return;
      switch (event.type) {
        case "connected":
        case "heartbeat": {
          setBackendReachable(true);
          setConnectionError(null);
          break;
        }
        case "telemetry": {
          const payload = event.data;
          const expectedSource = activeSourceRef.current;
          if (expectedSource && payload.source !== expectedSource) {
            break;
          }
          setBackendReachable(true);
          setConnectionError(null);
          setLatestTelemetry(payload);
          setTelemetryHistory((prev) => mergeTelemetryHistory(prev, payload));
          setLoads((prev) =>
            mergeTelemetryLoadsIntoLoadState(prev, payload, policyRef.current)
          );
          setLastUpdatedAt(payload.ts || event.ts);
          break;
        }
        case "incident": {
          setIncidents((prev) => upsertById(prev, event.data, MAX_INCIDENTS));
          break;
        }
        case "approval": {
          setApprovals((prev) => upsertById(prev, event.data, 100));
          break;
        }
        case "audit": {
          setAuditEntries((prev) =>
            upsertById(prev, event.data, MAX_AUDIT_ENTRIES)
          );
          break;
        }
        case "latency": {
          setLatencyMetrics(event.data);
          break;
        }
        case "source_changed": {
          activeSourceRef.current = event.data.source;
          setSourceState(event.data);
          break;
        }
        case "topology_updated": {
          setTopology(event.data);
          break;
        }
        default:
          break;
      }
    };

    const client = new GridGuardStreamClient({
      wsUrl: getWsUrl(),
      sseUrl: getSseUrl(),
      onEvent: handleStreamEvent,
      onStatusChange: (status, transport) => {
        if (!active) return;
        const wasLive =
          prevStreamStatus === "connected" ||
          prevStreamStatus === "fallback_sse";
        prevStreamStatus = status;
        setStreamStatus(status);
        setStreamTransport(transport);
        if (wasLive && (status === "reconnecting" || status === "error")) {
          void fetchSnapshotRef.current(
            unmountControllerRef.current?.signal ?? undefined,
            false
          );
        }
      },
    });

    client.connect();
    return () => {
      active = false;
      client.disconnect();
    };
  }, []);

  const handleApprove = React.useCallback(
    async (id: string) => {
      if (judgeMode) return;
      setPendingApprovalId(id);
      setActionError(null);
      setActionFeedback(null);
      try {
        const res = await approveAction(id);
        if (!mountedRef.current) return;
        setApprovals((prev) => upsertById(prev, res.approval, 100));
        setActionFeedback(
          res.message ?? `Approved action ${res.approval.action} (${id}).`
        );
        void fetchSnapshot(
          unmountControllerRef.current?.signal ?? undefined,
          false
        );
      } catch (err) {
        if (!mountedRef.current) return;
        setActionError(extractErrorMessage(err));
      } finally {
        if (mountedRef.current) {
          setPendingApprovalId(null);
        }
      }
    },
    [judgeMode, fetchSnapshot]
  );

  const handleDeny = React.useCallback(
    async (id: string) => {
      if (judgeMode) return;
      setPendingApprovalId(id);
      setActionError(null);
      setActionFeedback(null);
      try {
        const res = await denyAction(id);
        if (!mountedRef.current) return;
        setApprovals((prev) => upsertById(prev, res.approval, 100));
        setActionFeedback(
          res.message ?? `Denied action ${res.approval.action} (${id}).`
        );
        void fetchSnapshot(
          unmountControllerRef.current?.signal ?? undefined,
          false
        );
      } catch (err) {
        if (!mountedRef.current) return;
        setActionError(extractErrorMessage(err));
      } finally {
        if (mountedRef.current) {
          setPendingApprovalId(null);
        }
      }
    },
    [judgeMode, fetchSnapshot]
  );

  const handleSourceChange = React.useCallback(
    async (source: TelemetrySource) => {
      if (judgeMode) return;
      setOperatorBusy(true);
      setActionError(null);
      setActionFeedback(null);
      try {
        const updated = await setSource(source);
        if (!mountedRef.current) return;
        activeSourceRef.current = updated.source;
        setSourceState(updated);
        setLatestTelemetry(null);
        setTelemetryHistory([]);
        setActionFeedback(
          `Active telemetry source switched to ${updated.source} (${updated.active_node}).`
        );
        void fetchSnapshot(
          unmountControllerRef.current?.signal ?? undefined,
          false
        );
      } catch (err) {
        if (!mountedRef.current) return;
        setActionError(extractErrorMessage(err));
      } finally {
        if (mountedRef.current) {
          setOperatorBusy(false);
        }
      }
    },
    [judgeMode, fetchSnapshot]
  );

  const handleTriggerScenario = React.useCallback(
    async (scenario: SimulatorScenario) => {
      if (judgeMode) return;
      setOperatorBusy(true);
      setActionError(null);
      setActionFeedback(null);
      try {
        const res = await triggerSimulatorScenario(scenario);
        if (!mountedRef.current) return;
        setActiveScenario(res.scenario);
        setActionFeedback(
          res.message ??
            `Simulator scenario "${res.scenario}" started on ${res.node}.`
        );
        void fetchSnapshot(
          unmountControllerRef.current?.signal ?? undefined,
          false
        );
      } catch (err) {
        if (!mountedRef.current) return;
        setActionError(extractErrorMessage(err));
      } finally {
        if (mountedRef.current) {
          setOperatorBusy(false);
        }
      }
    },
    [judgeMode, fetchSnapshot]
  );

  const handleAuditFiltersChange = React.useCallback(
    (next: AuditQueryParams) => {
      if (judgeMode) return;
      setAuditFilters(next);
      auditFiltersRef.current = next;
      void getAuditLog({ ...next, limit: 50 })
        .then((entries) => {
          if (!mountedRef.current) return;
          setAuditEntries(entries);
        })
        .catch(() => {
          // Local client-side filter remains responsive even if request fails
        });
    },
    [judgeMode]
  );

  const handleAddCircuit = React.useCallback(
    async (input: CircuitCreateInput) => {
      if (judgeMode) return;
      setOperatorBusy(true);
      setActionError(null);
      setActionFeedback(null);
      try {
        const updated = await addTopologyCircuit(input);
        if (!mountedRef.current) return;
        setTopology(updated);
        setActionFeedback(
          `Added circuit "${input.name}" (${input.id}) to ${input.bus_branch}.`
        );
        void fetchSnapshot(
          unmountControllerRef.current?.signal ?? undefined,
          false
        );
      } catch (err) {
        if (!mountedRef.current) return;
        const msg = extractErrorMessage(err);
        setActionError(msg);
        throw new Error(msg);
      } finally {
        if (mountedRef.current) {
          setOperatorBusy(false);
        }
      }
    },
    [judgeMode, fetchSnapshot]
  );

  const handleRemoveCircuit = React.useCallback(
    async (loadId: string) => {
      if (judgeMode) return;
      setOperatorBusy(true);
      setActionError(null);
      setActionFeedback(null);
      try {
        const updated = await deleteTopologyCircuit(loadId);
        if (!mountedRef.current) return;
        setTopology(updated);
        setActionFeedback(`Removed circuit "${loadId}" from topology.`);
        void fetchSnapshot(
          unmountControllerRef.current?.signal ?? undefined,
          false
        );
      } catch (err) {
        if (!mountedRef.current) return;
        setActionError(extractErrorMessage(err));
      } finally {
        if (mountedRef.current) {
          setOperatorBusy(false);
        }
      }
    },
    [judgeMode, fetchSnapshot]
  );

  const apiBaseUrl = getApiBaseUrl();
  const hasTelemetry =
    latestTelemetry !== null || telemetryHistory.length > 0 || loads.length > 0;

  return (
    <div
      className="min-h-screen bg-background text-foreground"
      data-testid="gridguard-dashboard"
      data-mode={judgeMode ? "judge" : "operator"}
    >
      <header className="sticky top-0 z-30 border-b border-border bg-background/95 backdrop-blur">
        <div className="container mx-auto flex flex-wrap items-center justify-between gap-3 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-primary/40 bg-primary/10 text-primary">
              <Zap className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-lg font-bold tracking-tight">GridGuard</h1>
                {judgeMode ? (
                  <Badge
                    variant="secondary"
                    data-testid="judge-mode-badge"
                    className="gap-1"
                  >
                    <Eye className="h-3 w-3" aria-hidden="true" />
                    Read-Only Judge Mode
                  </Badge>
                ) : (
                  <Badge
                    variant="default"
                    data-testid="operator-mode-badge"
                    className="gap-1"
                  >
                    <ShieldCheck className="h-3 w-3" aria-hidden="true" />
                    Operator Mode
                  </Badge>
                )}
                {backendReachable === false ? (
                  <Badge
                    variant="destructive"
                    data-testid="backend-status-badge"
                    className="gap-1"
                  >
                    <WifiOff className="h-3 w-3" aria-hidden="true" />
                    Backend Disconnected
                  </Badge>
                ) : backendReachable === true ? (
                  <Badge
                    variant="success"
                    data-testid="backend-status-badge"
                    className="gap-1"
                  >
                    <Radio className="h-3 w-3" aria-hidden="true" />
                    Backend Connected
                  </Badge>
                ) : (
                  <Badge variant="outline" data-testid="backend-status-badge">
                    Connecting...
                  </Badge>
                )}
              </div>
              <p className="text-xs text-muted-foreground">
                Autonomous Electrical Load Governor &amp; Machine-Health Engineer
              </p>
            </div>
          </div>

          <nav
            aria-label="Dashboard Navigation"
            className="flex flex-wrap items-center gap-2 text-xs"
          >
            <a
              href="#power-telemetry"
              className="rounded-md px-2.5 py-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
            >
              Power &amp; Loads
            </a>
            <a
              href="#machine-health"
              className="rounded-md px-2.5 py-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
            >
              Machine Health
            </a>
            <a
              href="#governance"
              className="rounded-md px-2.5 py-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
            >
              Approvals &amp; Incidents
            </a>
            <a
              href="#audit-policy"
              className="rounded-md px-2.5 py-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground"
            >
              Audit &amp; Policy
            </a>

            <Separator orientation="vertical" className="mx-1 hidden h-5 sm:block" />

            {lastUpdatedAt && (
              <span
                data-testid="last-updated-readout"
                className="hidden font-mono text-[11px] text-muted-foreground md:inline"
              >
                Synced {formatTimestamp(lastUpdatedAt, { utc: true })}
              </span>
            )}

            {!judgeMode && (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={isRefreshing}
                  data-testid="refresh-dashboard-btn"
                  onClick={() =>
                    void fetchSnapshot(
                      unmountControllerRef.current?.signal ?? undefined,
                      true
                    )
                  }
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${
                      isRefreshing ? "animate-spin" : ""
                    }`}
                    aria-hidden="true"
                  />
                  Refresh
                </Button>
                <Link
                  href="/judge"
                  data-testid="enter-judge-mode-link"
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-input bg-background px-3 text-xs font-medium text-foreground shadow-sm transition-colors hover:bg-accent hover:text-accent-foreground"
                >
                  <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                  Judge Mode
                </Link>
              </>
            )}

            {judgeMode && !lockedJudgeRoute && (
              <Link
                href="/"
                data-testid="exit-judge-mode-link"
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-input bg-background px-3 text-xs font-medium text-foreground shadow-sm transition-colors hover:bg-accent hover:text-accent-foreground"
              >
                Exit Judge Mode
              </Link>
            )}
          </nav>
        </div>
      </header>

      <main className="container mx-auto space-y-6 py-6">
        {judgeMode && (
          <Alert
            variant="default"
            data-testid="judge-mode-banner"
            className="border-primary/40 bg-primary/5"
          >
            <Eye className="h-4 w-4 text-primary" aria-hidden="true" />
            <AlertTitle>Read-Only Judge Mode Active</AlertTitle>
            <AlertDescription>
              All operator controls (Approve, Deny, Source Toggle, Simulator
              Scenario Trigger, and Audit Filters) are omitted from the DOM.
              Live telemetry, machine-health charts, incidents, latency metrics,
              and policy configuration remain observable in real time.
            </AlertDescription>
          </Alert>
        )}

        {backendReachable === false && (
          <Alert
            variant="destructive"
            data-testid="backend-disconnected-banner"
          >
            <WifiOff className="h-4 w-4" aria-hidden="true" />
            <AlertTitle>
              Backend Disconnected — Waiting for Live GridGuard API
            </AlertTitle>
            <AlertDescription className="space-y-1">
              <p>
                Unable to reach the GridGuard backend at{" "}
                <span className="font-mono font-semibold">{apiBaseUrl}</span>
                {connectionError ? ` (${connectionError})` : ""}.
              </p>
              <p className="text-xs opacity-90">
                No synthetic or mock live telemetry is displayed while
                disconnected. Start the backend service and refresh or wait for
                automatic reconnection.
              </p>
            </AlertDescription>
          </Alert>
        )}

        {backendReachable === true && !isLoading && !hasTelemetry && (
          <Alert variant="warning" data-testid="awaiting-telemetry-banner">
            <Activity className="h-4 w-4" aria-hidden="true" />
            <AlertTitle>
              Backend Online — Waiting for Telemetry Packets
            </AlertTitle>
            <AlertDescription>
              Connected to GridGuard API at{" "}
              <span className="font-mono font-semibold">{apiBaseUrl}</span>, but
              no live telemetry samples have been recorded yet. Start the sensor
              simulator or power on the ESP32 node.
            </AlertDescription>
          </Alert>
        )}

        {!judgeMode && actionError && (
          <Alert variant="destructive" data-testid="operator-action-error">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            <AlertTitle>Action Failed</AlertTitle>
            <AlertDescription>{actionError}</AlertDescription>
          </Alert>
        )}

        {!judgeMode && actionFeedback && (
          <Alert variant="success" data-testid="operator-action-feedback">
            <ShieldCheck className="h-4 w-4" aria-hidden="true" />
            <AlertTitle>Action Recorded</AlertTitle>
            <AlertDescription>{actionFeedback}</AlertDescription>
          </Alert>
        )}

        <section aria-label="Operator Console" className="space-y-4">
          <OperatorConsole
            sourceState={sourceState}
            health={health}
            streamStatus={streamStatus}
            streamTransport={streamTransport}
            judgeMode={judgeMode}
            busy={operatorBusy}
            activeScenario={activeScenario}
            onSourceChange={judgeMode ? undefined : handleSourceChange}
            onTriggerScenario={judgeMode ? undefined : handleTriggerScenario}
          />
          {sourceState?.source === "esp32" && latestTelemetry === null && backendReachable === true && (
            <Alert variant="default" data-testid="esp32-waiting-banner" className="border-amber-500/40 bg-amber-500/5">
              <Radio className="h-4 w-4 text-amber-500" aria-hidden="true" />
              <AlertTitle>Live ESP32 Mode Active — Simulator Muted</AlertTitle>
              <AlertDescription>
                Listening exclusively for hardware MQTT telemetry on{" "}
                <span className="font-mono font-semibold">
                  gridguard/lab1/{sourceState.active_node}/telemetry
                </span>
                . Power on and connect your ESP32 node, or switch back to Simulator in the Operator Console.
              </AlertDescription>
            </Alert>
          )}
        </section>

        <section
          id="automation-flow"
          aria-label="Autonomous Control Loop"
          className="space-y-4"
        >
          <AutomationFlow
            latestTelemetry={latestTelemetry}
            policy={policy}
            incidents={incidents}
            approvals={approvals}
            auditEntries={auditEntries}
            latency={latencyMetrics}
            sourceState={sourceState}
            streamStatus={streamStatus}
          />
        </section>

        <section
          id="circuit-topology"
          aria-label="Circuit Topology"
          className="space-y-4"
        >
          <CircuitTopology
            topology={topology}
            loads={loads}
            latestTelemetry={latestTelemetry}
            policy={policy}
            sourceState={sourceState}
            judgeMode={judgeMode}
            busy={operatorBusy}
            onAddCircuit={judgeMode ? undefined : handleAddCircuit}
            onRemoveCircuit={judgeMode ? undefined : handleRemoveCircuit}
          />
        </section>

        <section
          id="power-telemetry"
          aria-label="Power and Load Telemetry"
          className="space-y-6"
        >
          <PowerCapChart
            history={telemetryHistory}
            policy={policy}
            latest={latestTelemetry}
          />
          <LoadCards
            loads={loads}
            latestTelemetry={latestTelemetry}
            policyLoads={policy?.loads}
          />
        </section>

        <section
          id="machine-health"
          aria-label="Machine Health Trends"
          className="space-y-4"
        >
          <MachineHealthCharts
            history={telemetryHistory}
            incidents={incidents}
            thresholds={policy?.thresholds}
          />
        </section>

        <section
          id="governance"
          aria-label="Approvals and Incidents"
          className="grid grid-cols-1 gap-6 xl:grid-cols-12"
        >
          <div className="xl:col-span-5">
            <ApprovalQueue
              approvals={approvals}
              judgeMode={judgeMode}
              pendingActionId={pendingApprovalId}
              onApprove={judgeMode ? undefined : handleApprove}
              onDeny={judgeMode ? undefined : handleDeny}
            />
          </div>
          <div className="xl:col-span-7">
            <IncidentFeed incidents={incidents} judgeMode={judgeMode} />
          </div>
        </section>

        <section
          id="audit-policy"
          aria-label="Audit Log and Policy Configuration"
          className="space-y-6"
        >
          <AuditLog
            entries={auditEntries}
            latency={latencyMetrics}
            judgeMode={judgeMode}
            filters={judgeMode ? undefined : auditFilters}
            onFiltersChange={judgeMode ? undefined : handleAuditFiltersChange}
          />
          <PolicyView policy={policy} />
        </section>
      </main>
    </div>
  );
}
