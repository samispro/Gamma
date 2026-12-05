import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  approveAction,
  denyAction,
  getApiBaseUrl,
  getApprovals,
  getAuditLog,
  getHealth,
  getIncidentById,
  getIncidents,
  getLatencyMetrics,
  getLatestTelemetry,
  getLoads,
  getPolicy,
  getSource,
  getTelemetryHistory,
  setSource,
  triggerSimulatorScenario,
  unwrapList,
} from "@/lib/api";
import type {
  ApprovalItem,
  Incident,
  PolicyConfig,
  StreamConnectionStatus,
  StreamEvent,
  StreamTransport,
  TelemetryPayload,
} from "@/lib/types";
import { GridGuardStreamClient, getSseUrl, getWsUrl } from "@/lib/ws";

const SAMPLE_TELEMETRY: TelemetryPayload = {
  schema_version: "1.0",
  site: "lab1",
  node: "sim-01",
  source: "simulator",
  ts: "2026-12-03T07:30:00Z",
  epoch_ms: 1796283000000,
  seq: 42,
  buffered: false,
  total_power_w: 64.5,
  bus_voltage_v: 12.02,
  temperature_c: 38.4,
  vibration: {
    rms_g: 0.11,
    peak_g: 0.24,
    dominant_freq_hz: 24.5,
    sample_rate_hz: 800,
    valid: true,
  },
  loads: [
    {
      id: "load_1",
      name: "Cooling Fan",
      priority: 1,
      voltage_v: 12.01,
      current_a: 1.2,
      power_w: 14.4,
      relay_on: true,
      status: "on",
    },
  ],
  local_safety: {
    tripped: false,
    reason: "",
  },
};

function makeJsonResponse(
  body: unknown,
  init: { status?: number; statusText?: string } = {}
): Response {
  const status = init.status ?? 200;
  const statusText = init.statusText ?? "OK";
  return new Response(body === null ? null : JSON.stringify(body), {
    status,
    statusText,
    headers: { "Content-Type": "application/json" },
  });
}

describe("api.ts base URL, helpers, endpoints & error propagation", () => {
  const originalEnv = { ...process.env };
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    process.env = { ...originalEnv };
    delete process.env.NEXT_PUBLIC_API_URL;
    delete process.env.NEXT_PUBLIC_API_BASE_URL;
    delete process.env.NEXT_PUBLIC_WS_URL;
    delete process.env.NEXT_PUBLIC_SSE_URL;
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    process.env = { ...originalEnv };
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("resolves getApiBaseUrl() with NEXT_PUBLIC_API_URL ?? NEXT_PUBLIC_API_BASE_URL ?? default", () => {
    expect(getApiBaseUrl()).toBe("http://localhost:8000");

    process.env.NEXT_PUBLIC_API_BASE_URL = "http://127.0.0.1:9001///";
    expect(getApiBaseUrl()).toBe("http://127.0.0.1:9001");

    process.env.NEXT_PUBLIC_API_URL = "https://gridguard.example.com/";
    expect(getApiBaseUrl()).toBe("https://gridguard.example.com");
  });

  it("resolves getWsUrl() and getSseUrl() from env or API base URL", () => {
    process.env.NEXT_PUBLIC_API_URL = "https://api.gridguard.local:8443/";
    expect(getWsUrl()).toBe("wss://api.gridguard.local:8443/ws/stream");
    expect(getSseUrl()).toBe("https://api.gridguard.local:8443/api/stream");

    process.env.NEXT_PUBLIC_WS_URL = "ws://custom-ws:8080/ws/stream/";
    process.env.NEXT_PUBLIC_SSE_URL = "http://custom-sse:8080/api/stream/";
    expect(getWsUrl()).toBe("ws://custom-ws:8080/ws/stream");
    expect(getSseUrl()).toBe("http://custom-sse:8080/api/stream");
  });

  it("normalizes arrays and wrapped collections via unwrapList()", () => {
    expect(unwrapList([1, 2, 3])).toEqual([1, 2, 3]);
    expect(unwrapList({ items: ["a", "b"], count: 2 })).toEqual(["a", "b"]);
    expect(unwrapList({ data: [{ id: 1 }] })).toEqual([{ id: 1 }]);
    expect(unwrapList({ entries: [{ id: 2 }] })).toEqual([{ id: 2 }]);
    expect(unwrapList({ results: [{ id: 3 }] })).toEqual([{ id: 3 }]);
    expect(unwrapList(null)).toEqual([]);
    expect(unwrapList({ unexpected: true })).toEqual([]);
  });

  it("propagates ApiError on network failures and 5xx errors with zero mock telemetry fallback", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(getLatestTelemetry()).rejects.toMatchObject({
      name: "ApiError",
      status: 0,
      endpoint: "/api/telemetry/latest",
      isNetworkError: true,
    });

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse(
        { detail: "Internal broker pipeline error" },
        { status: 500, statusText: "Internal Server Error" }
      )
    );
    await expect(getLatestTelemetry()).rejects.toThrow(ApiError);

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse(
        { detail: "Service temporarily unavailable" },
        { status: 503, statusText: "Service Unavailable" }
      )
    );
    await expect(getLatestTelemetry()).rejects.toMatchObject({
      status: 503,
      detail: "Service temporarily unavailable",
      isNetworkError: false,
    });

    fetchMock.mockRejectedValueOnce(new TypeError("Connection refused"));
    await expect(getLoads()).rejects.toMatchObject({
      status: 0,
      isNetworkError: true,
      endpoint: "/api/loads",
    });
  });

  it("returns null from getLatestTelemetry() ONLY on HTTP 404 or 204", async () => {
    fetchMock.mockResolvedValueOnce(
      makeJsonResponse(
        { detail: "No telemetry recorded yet" },
        { status: 404, statusText: "Not Found" }
      )
    );
    await expect(getLatestTelemetry()).resolves.toBeNull();

    fetchMock.mockResolvedValueOnce(
      new Response(null, { status: 204, statusText: "No Content" })
    );
    await expect(getLatestTelemetry()).resolves.toBeNull();

    fetchMock.mockResolvedValueOnce(makeJsonResponse(SAMPLE_TELEMETRY));
    await expect(getLatestTelemetry()).resolves.toEqual(SAMPLE_TELEMETRY);
  });

  it("calls REST endpoints with exact URLs, query parameters, and response unwrapping", async () => {
    process.env.NEXT_PUBLIC_API_URL = "http://localhost:8000";

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({ status: "ok", active_source: "simulator" })
    );
    const health = await getHealth();
    expect(health.status).toBe("ok");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/health",
      expect.objectContaining({ cache: "no-store" })
    );

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({ count: 1, items: [SAMPLE_TELEMETRY] })
    );
    const history = await getTelemetryHistory({
      limit: 50,
      source: "esp32",
      since_epoch_ms: 1700000000000,
    });
    expect(history).toEqual([SAMPLE_TELEMETRY]);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/telemetry/history?limit=50&source=esp32&since_epoch_ms=1700000000000",
      expect.any(Object)
    );

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        items: [
          {
            id: "load_1",
            name: "Cooling Fan",
            priority: 1,
            voltage_v: 12.0,
            current_a: 1.2,
            power_w: 14.4,
            relay_on: true,
            status: "on",
            max_current_a: 2.5,
            critical: true,
            sheddable: false,
          },
        ],
      })
    );
    const loads = await getLoads();
    expect(loads).toHaveLength(1);
    expect(loads[0]?.id).toBe("load_1");

    const sampleIncident: Incident = {
      id: "inc-1",
      created_at: "2026-12-03T07:30:00Z",
      site: "lab1",
      node: "sim-01",
      source: "simulator",
      status: "open",
      diagnosis: "overload",
      confidence: 0.91,
      evidence_timestamps: ["2026-12-03T07:29:59Z"],
      recommended_action: "shed_load",
      target_load_id: "load_4",
      reasoning: "Total power exceeded 100 W cap.",
      mode: "offline_fallback",
      recovery_status: "pending",
      report_markdown: "## Overload Incident",
    };

    fetchMock.mockResolvedValueOnce(makeJsonResponse([sampleIncident]));
    const incidents = await getIncidents({ limit: 10, status: "open" });
    expect(incidents).toEqual([sampleIncident]);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/incidents?limit=10&status=open",
      expect.any(Object)
    );

    fetchMock.mockResolvedValueOnce(makeJsonResponse(sampleIncident));
    const singleIncident = await getIncidentById("inc/1");
    expect(singleIncident).toEqual(sampleIncident);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/incidents/inc%2F1",
      expect.any(Object)
    );

    fetchMock.mockResolvedValueOnce(makeJsonResponse({ items: [] }));
    await getApprovals({ status: "pending" });
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/approvals?status=pending",
      expect.any(Object)
    );

    fetchMock.mockResolvedValueOnce(makeJsonResponse({ items: [] }));
    await getAuditLog({
      event_type: "command_dispatched",
      severity: "all",
      source: "operator",
      search: "heater",
      limit: 25,
    });
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/audit?event_type=command_dispatched&source=operator&search=heater&limit=25",
      expect.any(Object)
    );

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        latest_ms: 42,
        avg_ms: 48,
        p95_ms: 65,
        sample_count: 5,
      })
    );
    const latency = await getLatencyMetrics();
    expect(latency.p95_ms).toBe(65);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/metrics/latency",
      expect.any(Object)
    );
  });

  it("normalizes getPolicy(), getSource(), POST /api/source, POST /api/approvals/{id}/approve|deny, and triggerSimulatorScenario()", async () => {
    const policyPayload: PolicyConfig = {
      total_power_cap_w: 100,
      quiet_hours: {
        enabled: true,
        start: "22:00",
        end: "06:00",
        timezone: "UTC",
        power_cap_w: 75,
        restricted_loads: ["load_3", "load_4"],
      },
      loads: [
        {
          id: "load_1",
          name: "Cooling Fan",
          priority: 1,
          max_current_a: 2.5,
          sheddable: false,
          critical: true,
        },
      ],
      thresholds: {
        temperature_warn_c: 60,
        temperature_critical_c: 75,
        vibration_rms_warn_g: 0.35,
        vibration_rms_critical_g: 0.7,
        sensor_dropout_timeout_s: 10,
        network_loss_timeout_s: 30,
      },
      approval: {
        timeout_seconds: 15,
        safe_default_action: "shed_lowest_priority",
      },
    };

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        policy: policyPayload,
        quiet_hours_active: true,
        effective_power_cap_w: 75,
      })
    );
    const policy = await getPolicy();
    expect(policy.total_power_cap_w).toBe(100);
    expect(policy.effective_power_cap_w).toBe(75);
    expect(policy.quiet_hours.active_now).toBe(true);

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        source: "simulator",
        node: "sim-01",
        available_sources: ["simulator", "esp32"],
        mqtt_site: "lab1",
        updated_at: "2026-12-03T07:30:00Z",
      })
    );
    const currentSource = await getSource();
    expect(currentSource.source).toBe("simulator");
    expect(currentSource.active_node).toBe("sim-01");

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        source: "esp32",
        node: "esp32-01",
        updated_at: "2026-12-03T07:31:00Z",
      })
    );
    const updatedSource = await setSource("esp32");
    expect(updatedSource).toMatchObject({
      source: "esp32",
      active_node: "esp32-01",
    });
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/source",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ source: "esp32" }),
      })
    );

    const approvalItem: ApprovalItem = {
      id: "apr-1",
      incident_id: "inc-1",
      created_at: "2026-12-03T07:31:00Z",
      expires_at: "2026-12-03T07:31:15Z",
      risk_level: "medium",
      action: "shed_load",
      target_load_id: "load_2",
      reason: "Overload on primary motor",
      safe_default_action: "shed_lowest_priority",
      status: "approved",
      policy_validated: true,
    };

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        approval: approvalItem,
        command_dispatched: true,
        cmd_id: "cmd-99",
      })
    );
    const approved = await approveAction("apr-1");
    expect(approved.approval.status).toBe("approved");
    expect(approved.cmd_id).toBe("cmd-99");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/approvals/apr-1/approve",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({}),
      })
    );

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({ ...approvalItem, id: "apr-2", status: "denied" })
    );
    const denied = await denyAction("apr-2");
    expect(denied.approval.id).toBe("apr-2");
    expect(denied.approval.status).toBe("denied");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/approvals/apr-2/deny",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({}),
      })
    );

    fetchMock.mockResolvedValueOnce(
      makeJsonResponse({
        scenario: "rotor_imbalance",
        source: "simulator",
        node: "sim-01",
        started_at: "2026-12-03T07:32:00Z",
        status: "running",
      })
    );
    const simResp = await triggerSimulatorScenario("rotor_imbalance");
    expect(simResp.scenario).toBe("rotor_imbalance");
    expect(fetchMock).toHaveBeenLastCalledWith(
      "http://localhost:8000/api/simulator/scenario",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ scenario: "rotor_imbalance" }),
      })
    );
  });
});

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  readonly url: string;
  readyState = 0;
  closed = false;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  close(): void {
    this.closed = true;
    this.readyState = 3;
  }

  emitOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  emitMessage(data: unknown): void {
    const payload = typeof data === "string" ? data : JSON.stringify(data);
    this.onmessage?.(new MessageEvent("message", { data: payload }));
  }

  emitError(): void {
    this.onerror?.(new Event("error"));
  }

  emitClose(): void {
    this.readyState = 3;
    this.onclose?.(new CloseEvent("close"));
  }
}

class MockEventSource {
  static instances: MockEventSource[] = [];
  readonly url: string;
  readyState = 0;
  closed = false;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  private listeners = new Map<string, Set<(ev: MessageEvent) => void>>();

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    if (!this.listeners.has(type)) {
      this.listeners.set(type, new Set());
    }
    this.listeners.get(type)?.add(listener);
  }

  removeEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    this.listeners.get(type)?.delete(listener);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  emitOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  emitMessage(data: unknown): void {
    const payload = typeof data === "string" ? data : JSON.stringify(data);
    this.onmessage?.(new MessageEvent("message", { data: payload }));
  }

  emitNamedEvent(type: string, data: unknown): void {
    const payload = typeof data === "string" ? data : JSON.stringify(data);
    const event = new MessageEvent(type, { data: payload });
    for (const listener of this.listeners.get(type) ?? []) {
      listener(event);
    }
  }

  emitError(): void {
    this.onerror?.(new Event("error"));
  }
}

describe("ws.ts GridGuardStreamClient", () => {
  beforeEach(() => {
    MockWebSocket.instances = [];
    MockEventSource.instances = [];
    vi.useFakeTimers();
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal("EventSource", MockEventSource as unknown as typeof EventSource);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("connects via WebSocket, normalizes {type|event, ts, data|payload}, and supports idempotent connect()", () => {
    const events: StreamEvent[] = [];
    const statuses: Array<{
      status: StreamConnectionStatus;
      transport: StreamTransport;
    }> = [];

    const client = new GridGuardStreamClient({
      wsUrl: "ws://localhost:8000/ws/stream",
      sseUrl: "http://localhost:8000/api/stream",
      onEvent: (ev) => events.push(ev),
      onStatusChange: (status, transport) => statuses.push({ status, transport }),
    });

    client.connect();
    client.connect();
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(MockWebSocket.instances[0]?.url).toBe("ws://localhost:8000/ws/stream");
    expect(client.getStatus()).toEqual({
      status: "connecting",
      transport: "websocket",
      reconnectAttempt: 0,
    });

    MockWebSocket.instances[0]?.emitOpen();
    expect(client.getStatus()).toEqual({
      status: "connected",
      transport: "websocket",
      reconnectAttempt: 0,
    });

    MockWebSocket.instances[0]?.emitMessage({
      type: "telemetry",
      ts: "2026-12-03T07:35:00Z",
      data: SAMPLE_TELEMETRY,
    });
    MockWebSocket.instances[0]?.emitMessage({
      event: "source_changed",
      ts: "2026-12-03T07:35:01Z",
      payload: { source: "esp32", active_node: "esp32-01" },
    });
    MockWebSocket.instances[0]?.emitMessage({
      type: "ping",
      ts: "2026-12-03T07:35:02Z",
    });
    MockWebSocket.instances[0]?.emitMessage("not-valid-json");

    expect(events).toEqual([
      {
        type: "telemetry",
        ts: "2026-12-03T07:35:00Z",
        data: SAMPLE_TELEMETRY,
      },
      {
        type: "source_changed",
        ts: "2026-12-03T07:35:01Z",
        data: { source: "esp32", active_node: "esp32-01" },
      },
      {
        type: "heartbeat",
        ts: "2026-12-03T07:35:02Z",
      },
    ]);
    expect(statuses).toEqual([
      { status: "connecting", transport: "websocket" },
      { status: "connected", transport: "websocket" },
    ]);

    client.disconnect();
  });

  it("retries WebSocket with exponential backoff and falls back to SSE after threshold failures", () => {
    const events: StreamEvent[] = [];
    const statuses: Array<{
      status: StreamConnectionStatus;
      transport: StreamTransport;
      error?: string;
    }> = [];

    const client = new GridGuardStreamClient({
      wsUrl: "ws://localhost:8000/ws/stream",
      sseUrl: "http://localhost:8000/api/stream",
      initialDelayMs: 500,
      maxDelayMs: 4000,
      backoffMultiplier: 2,
      jitterMs: 0,
      wsFailuresBeforeSseFallback: 2,
      onEvent: (ev) => events.push(ev),
      onStatusChange: (status, transport, error) =>
        statuses.push({ status, transport, error }),
    });

    client.connect();
    expect(MockWebSocket.instances).toHaveLength(1);

    // 1st WS failure -> schedules reconnect after 500ms
    MockWebSocket.instances[0]?.emitError();
    expect(client.getStatus()).toEqual({
      status: "reconnecting",
      transport: "websocket",
      reconnectAttempt: 1,
    });
    expect(MockEventSource.instances).toHaveLength(0);

    vi.advanceTimersByTime(499);
    expect(MockWebSocket.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(MockWebSocket.instances).toHaveLength(2);

    // 2nd WS failure -> reaches threshold (2) and opens SSE in "connecting" state until onopen
    MockWebSocket.instances[1]?.emitClose();
    expect(MockEventSource.instances).toHaveLength(1);
    expect(MockEventSource.instances[0]?.url).toBe(
      "http://localhost:8000/api/stream"
    );
    expect(client.getStatus()).toEqual({
      status: "connecting",
      transport: "sse",
      reconnectAttempt: 1,
    });

    MockEventSource.instances[0]?.emitOpen();
    expect(client.getStatus()).toEqual({
      status: "fallback_sse",
      transport: "sse",
      reconnectAttempt: 0,
    });
    expect(statuses.slice(-2)).toEqual([
      { status: "connecting", transport: "sse", error: undefined },
      { status: "fallback_sse", transport: "sse", error: undefined },
    ]);

    // Handles both named SSE events and generic SSE messages
    MockEventSource.instances[0]?.emitNamedEvent("telemetry", {
      type: "telemetry",
      ts: "2026-12-03T07:36:00Z",
      data: SAMPLE_TELEMETRY,
    });
    MockEventSource.instances[0]?.emitMessage({
      event: "latency",
      ts: "2026-12-03T07:36:01Z",
      payload: { latest_ms: 35, avg_ms: 40, p95_ms: 55, sample_count: 3 },
    });

    expect(events).toHaveLength(2);
    expect(events[0]?.type).toBe("telemetry");
    expect(events[1]?.type).toBe("latency");

    // SSE error schedules SSE reconnect with backoff
    MockEventSource.instances[0]?.emitError();
    expect(client.getStatus()).toEqual({
      status: "reconnecting",
      transport: "sse",
      reconnectAttempt: 1,
    });

    vi.advanceTimersByTime(500);
    expect(MockEventSource.instances).toHaveLength(2);

    client.disconnect();
  });

  it("cleans up sockets, timers, and ignores late callbacks on disconnect()", () => {
    const events: StreamEvent[] = [];
    const statuses: Array<{
      status: StreamConnectionStatus;
      transport: StreamTransport;
    }> = [];

    const client = new GridGuardStreamClient({
      wsUrl: "ws://localhost:8000/ws/stream",
      sseUrl: "http://localhost:8000/api/stream",
      initialDelayMs: 500,
      jitterMs: 0,
      wsFailuresBeforeSseFallback: 3,
      onEvent: (ev) => events.push(ev),
      onStatusChange: (status, transport) => statuses.push({ status, transport }),
    });

    client.connect();
    const firstSocket = MockWebSocket.instances[0];
    expect(firstSocket).toBeDefined();

    // Fail once so a reconnect timer is pending
    firstSocket?.emitError();
    expect(client.getStatus().status).toBe("reconnecting");

    // Disconnect before timer fires
    client.disconnect();
    expect(firstSocket?.closed).toBe(true);
    expect(client.getStatus()).toEqual({
      status: "disconnected",
      transport: "none",
      reconnectAttempt: 0,
    });

    // Advancing timers should NOT spawn a new WebSocket or EventSource
    vi.advanceTimersByTime(10000);
    expect(MockWebSocket.instances).toHaveLength(1);
    expect(MockEventSource.instances).toHaveLength(0);

    // Late callbacks from old socket must be ignored
    firstSocket?.emitMessage({
      type: "telemetry",
      ts: "2026-12-03T07:37:00Z",
      data: SAMPLE_TELEMETRY,
    });
    firstSocket?.emitClose();
    expect(events).toHaveLength(0);
    expect(client.getStatus()).toEqual({
      status: "disconnected",
      transport: "none",
      reconnectAttempt: 0,
    });
    expect(statuses[statuses.length - 1]).toEqual({
      status: "disconnected",
      transport: "none",
    });
  });
});
