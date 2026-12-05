import type {
  ApprovalDecisionResponse,
  ApprovalItem,
  ApprovalStatus,
  AuditLogEntry,
  AuditQueryParams,
  BranchCreateInput,
  CircuitCreateInput,
  CircuitUpdateInput,
  HealthResponse,
  Incident,
  LatencyMetrics,
  LoadState,
  PolicyApiEnvelope,
  PolicyConfig,
  SimulatorScenario,
  SimulatorScenarioResponse,
  SourceState,
  TelemetryPayload,
  TelemetrySource,
  TopologyExportFormat,
  TopologyExportResponse,
  TopologyResponse,
} from "@/lib/types";

const DEFAULT_API_BASE_URL = "http://localhost:8000";

function readNonEmptyEnv(value: string | undefined): string | undefined {
  if (!value) return undefined;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : undefined;
}

export function getApiBaseUrl(): string {
  const raw =
    readNonEmptyEnv(process.env.NEXT_PUBLIC_API_URL) ??
    readNonEmptyEnv(process.env.NEXT_PUBLIC_API_BASE_URL) ??
    DEFAULT_API_BASE_URL;
  return raw.replace(/\/+$/, "");
}

export class ApiError extends Error {
  readonly status: number;
  readonly statusText: string;
  readonly endpoint: string;
  readonly detail: string;
  readonly isNetworkError: boolean;

  constructor(opts: {
    status: number;
    statusText: string;
    endpoint: string;
    detail: string;
    isNetworkError?: boolean;
  }) {
    super(opts.detail || `${opts.status} ${opts.statusText} (${opts.endpoint})`);
    this.name = "ApiError";
    this.status = opts.status;
    this.statusText = opts.statusText;
    this.endpoint = opts.endpoint;
    this.detail = opts.detail;
    this.isNetworkError = Boolean(opts.isNetworkError);
  }
}

export function unwrapList<T>(payload: unknown): T[] {
  if (Array.isArray(payload)) {
    return payload as T[];
  }
  if (payload !== null && typeof payload === "object") {
    const record = payload as Record<string, unknown>;
    const candidateKeys = ["items", "data", "entries", "results"] as const;
    for (const key of candidateKeys) {
      const candidate = record[key];
      if (Array.isArray(candidate)) {
        return candidate as T[];
      }
    }
  }
  return [];
}

function buildQueryString(
  params: Record<string, string | number | boolean | undefined | null>
): string {
  const searchParams = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    const str = String(value).trim();
    if (str === "") continue;
    searchParams.set(key, str);
  }
  const qs = searchParams.toString();
  return qs ? `?${qs}` : "";
}

async function extractErrorDetail(res: Response): Promise<string> {
  const fallback = `${res.status} ${res.statusText}`.trim();
  try {
    const text = await res.text();
    if (!text) return fallback;
    try {
      const parsed = JSON.parse(text) as Record<string, unknown>;
      if (typeof parsed.detail === "string" && parsed.detail.trim()) {
        return parsed.detail;
      }
      if (typeof parsed.message === "string" && parsed.message.trim()) {
        return parsed.message;
      }
      if (typeof parsed.error === "string" && parsed.error.trim()) {
        return parsed.error;
      }
    } catch {
      // Response body was plain text, not JSON
    }
    return text.trim() || fallback;
  } catch {
    return fallback;
  }
}

async function requestJson<T>(
  endpoint: string,
  init: RequestInit = {}
): Promise<T> {
  const url = `${getApiBaseUrl()}${endpoint}`;
  const headers = new Headers(init.headers);
  if (!headers.has("Accept")) {
    headers.set("Accept", "application/json");
  }
  if (init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let res: Response;
  try {
    res = await fetch(url, {
      ...init,
      headers,
      cache: "no-store",
    });
  } catch (err) {
    if (err instanceof Error && err.name === "AbortError") {
      throw err;
    }
    const detail =
      err instanceof Error && err.message
        ? `Backend API unreachable: ${err.message}`
        : "Backend API unreachable";
    throw new ApiError({
      status: 0,
      statusText: "Network Error",
      endpoint,
      detail,
      isNetworkError: true,
    });
  }

  if (!res.ok) {
    const detail = await extractErrorDetail(res);
    throw new ApiError({
      status: res.status,
      statusText: res.statusText || "HTTP Error",
      endpoint,
      detail,
      isNetworkError: false,
    });
  }

  if (res.status === 204) {
    return null as T;
  }

  try {
    return (await res.json()) as T;
  } catch (err) {
    throw new ApiError({
      status: res.status,
      statusText: res.statusText || "Invalid JSON",
      endpoint,
      detail:
        err instanceof Error
          ? `Invalid JSON response: ${err.message}`
          : "Invalid JSON response",
      isNetworkError: false,
    });
  }
}

function normalizeSourceState(raw: SourceState): SourceState {
  if (raw.active_node) {
    return raw;
  }
  return {
    ...raw,
    active_node: raw.node ?? (raw.source === "esp32" ? "esp32-01" : "sim-01"),
  };
}

function normalizePolicy(raw: PolicyConfig | PolicyApiEnvelope): PolicyConfig {
  if (
    raw !== null &&
    typeof raw === "object" &&
    "policy" in raw &&
    raw.policy !== null &&
    typeof raw.policy === "object"
  ) {
    const envelope = raw as PolicyApiEnvelope;
    const base = envelope.policy;
    return {
      ...base,
      quiet_hours: {
        ...base.quiet_hours,
        active_now: envelope.quiet_hours_active ?? base.quiet_hours?.active_now,
      },
      effective_power_cap_w:
        envelope.effective_power_cap_w ?? base.effective_power_cap_w,
    };
  }
  return raw as PolicyConfig;
}

function normalizeApprovalDecision(
  raw: ApprovalDecisionResponse | ApprovalItem
): ApprovalDecisionResponse {
  if (
    raw !== null &&
    typeof raw === "object" &&
    "approval" in raw &&
    raw.approval !== null
  ) {
    return raw as ApprovalDecisionResponse;
  }
  return {
    approval: raw as ApprovalItem,
  };
}

export async function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health", { signal });
}

export async function getLatestTelemetry(
  signal?: AbortSignal
): Promise<TelemetryPayload | null> {
  try {
    const data = await requestJson<TelemetryPayload | null>(
      "/api/telemetry/latest",
      { signal }
    );
    return data ?? null;
  } catch (err) {
    if (err instanceof ApiError && (err.status === 404 || err.status === 204)) {
      return null;
    }
    throw err;
  }
}

export interface TelemetryHistoryParams {
  limit?: number;
  source?: TelemetrySource;
  since?: string | number;
  since_epoch_ms?: number;
}

export async function getTelemetryHistory(
  params: TelemetryHistoryParams = {},
  signal?: AbortSignal
): Promise<TelemetryPayload[]> {
  const sinceEpochMs =
    params.since_epoch_ms ??
    (typeof params.since === "number" ? params.since : undefined);
  const sinceString = typeof params.since === "string" ? params.since : undefined;

  const qs = buildQueryString({
    limit: params.limit,
    source: params.source,
    since: sinceString,
    since_epoch_ms: sinceEpochMs,
  });
  const payload = await requestJson<unknown>(`/api/telemetry/history${qs}`, {
    signal,
  });
  return unwrapList<TelemetryPayload>(payload);
}

export async function getLoads(signal?: AbortSignal): Promise<LoadState[]> {
  const payload = await requestJson<unknown>("/api/loads", { signal });
  return unwrapList<LoadState>(payload);
}

export interface IncidentsQueryParams {
  limit?: number;
  status?: Incident["status"] | string;
}

export async function getIncidents(
  params: IncidentsQueryParams = {},
  signal?: AbortSignal
): Promise<Incident[]> {
  const qs = buildQueryString({
    limit: params.limit,
    status: params.status,
  });
  const payload = await requestJson<unknown>(`/api/incidents${qs}`, { signal });
  return unwrapList<Incident>(payload);
}

export async function getIncidentById(
  id: string,
  signal?: AbortSignal
): Promise<Incident> {
  return requestJson<Incident>(`/api/incidents/${encodeURIComponent(id)}`, {
    signal,
  });
}

export interface ApprovalsQueryParams {
  status?: ApprovalStatus | string;
}

export async function getApprovals(
  params: ApprovalsQueryParams = {},
  signal?: AbortSignal
): Promise<ApprovalItem[]> {
  const qs = buildQueryString({
    status: params.status,
  });
  const payload = await requestJson<unknown>(`/api/approvals${qs}`, { signal });
  return unwrapList<ApprovalItem>(payload);
}

export async function approveAction(
  id: string
): Promise<ApprovalDecisionResponse> {
  const raw = await requestJson<ApprovalDecisionResponse | ApprovalItem>(
    `/api/approvals/${encodeURIComponent(id)}/approve`,
    {
      method: "POST",
      body: JSON.stringify({}),
    }
  );
  return normalizeApprovalDecision(raw);
}

export async function denyAction(
  id: string
): Promise<ApprovalDecisionResponse> {
  const raw = await requestJson<ApprovalDecisionResponse | ApprovalItem>(
    `/api/approvals/${encodeURIComponent(id)}/deny`,
    {
      method: "POST",
      body: JSON.stringify({}),
    }
  );
  return normalizeApprovalDecision(raw);
}

export async function getAuditLog(
  params: AuditQueryParams = {},
  signal?: AbortSignal
): Promise<AuditLogEntry[]> {
  const qs = buildQueryString({
    event_type: params.event_type,
    severity: params.severity === "all" ? undefined : params.severity,
    source: params.source,
    search: params.search,
    limit: params.limit,
    offset: params.offset,
  });
  const payload = await requestJson<unknown>(`/api/audit${qs}`, { signal });
  return unwrapList<AuditLogEntry>(payload);
}

export async function getLatencyMetrics(
  signal?: AbortSignal
): Promise<LatencyMetrics> {
  return requestJson<LatencyMetrics>("/api/metrics/latency", { signal });
}

export async function getPolicy(signal?: AbortSignal): Promise<PolicyConfig> {
  const raw = await requestJson<PolicyConfig | PolicyApiEnvelope>(
    "/api/policy",
    { signal }
  );
  return normalizePolicy(raw);
}

export async function getSource(signal?: AbortSignal): Promise<SourceState> {
  const raw = await requestJson<SourceState>("/api/source", { signal });
  return normalizeSourceState(raw);
}

export async function setSource(
  source: TelemetrySource
): Promise<SourceState> {
  const raw = await requestJson<SourceState>("/api/source", {
    method: "POST",
    body: JSON.stringify({ source }),
  });
  return normalizeSourceState(raw);
}

export async function triggerSimulatorScenario(
  scenario: SimulatorScenario
): Promise<SimulatorScenarioResponse> {
  return requestJson<SimulatorScenarioResponse>("/api/simulator/scenario", {
    method: "POST",
    body: JSON.stringify({ scenario }),
  });
}

export async function getTopology(
  signal?: AbortSignal
): Promise<TopologyResponse> {
  return requestJson<TopologyResponse>("/api/topology", { signal });
}

export async function addTopologyCircuit(
  input: CircuitCreateInput
): Promise<TopologyResponse> {
  return requestJson<TopologyResponse>("/api/topology/circuits", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export async function updateTopologyCircuit(
  loadId: string,
  patch: CircuitUpdateInput
): Promise<TopologyResponse> {
  return requestJson<TopologyResponse>(
    `/api/topology/circuits/${encodeURIComponent(loadId)}`,
    {
      method: "PATCH",
      body: JSON.stringify(patch),
    }
  );
}

export async function deleteTopologyCircuit(
  loadId: string
): Promise<TopologyResponse> {
  return requestJson<TopologyResponse>(
    `/api/topology/circuits/${encodeURIComponent(loadId)}`,
    { method: "DELETE" }
  );
}

export async function addTopologyBranch(
  input: BranchCreateInput
): Promise<TopologyResponse> {
  return requestJson<TopologyResponse>("/api/topology/branches", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export async function deleteTopologyBranch(
  branchId: string
): Promise<TopologyResponse> {
  return requestJson<TopologyResponse>(
    `/api/topology/branches/${encodeURIComponent(branchId)}`,
    { method: "DELETE" }
  );
}

export async function exportTopologyCode(
  format: TopologyExportFormat
): Promise<TopologyExportResponse> {
  const qs = buildQueryString({ format });
  return requestJson<TopologyExportResponse>(`/api/topology/export${qs}`);
}
