import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import JudgePage from "@/app/judge/page";
import HomePage from "@/app/page";
import { DashboardShell } from "@/components/dashboard-shell";
import type {
  ApprovalItem,
  AuditLogEntry,
  HealthResponse,
  Incident,
  LatencyMetrics,
  LoadState,
  PolicyConfig,
  SourceState,
  TelemetryPayload,
} from "@/lib/types";

const SAMPLE_POLICY: PolicyConfig = {
  total_power_cap_w: 100,
  effective_power_cap_w: 100,
  quiet_hours: {
    enabled: true,
    start: "22:00",
    end: "06:00",
    timezone: "UTC",
    power_cap_w: 60,
    restricted_loads: ["load_3", "load_4"],
    active_now: false,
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
    {
      id: "load_2",
      name: "Primary Motor",
      priority: 2,
      max_current_a: 4.0,
      sheddable: true,
      critical: false,
    },
    {
      id: "load_3",
      name: "Aux Heater",
      priority: 3,
      max_current_a: 3.5,
      sheddable: true,
      critical: false,
    },
    {
      id: "load_4",
      name: "Workshop Lamp",
      priority: 4,
      max_current_a: 2.0,
      sheddable: true,
      critical: false,
    },
  ],
  thresholds: {
    temperature_warn_c: 55,
    temperature_critical_c: 75,
    vibration_rms_warn_g: 0.45,
    vibration_rms_critical_g: 0.85,
    sensor_dropout_timeout_s: 5,
    network_loss_timeout_s: 15,
  },
  approval: {
    timeout_seconds: 15,
    safe_default_action: "shed_lowest_priority",
  },
};

const SAMPLE_LOADS: LoadState[] = [
  {
    id: "load_1",
    name: "Cooling Fan",
    priority: 1,
    voltage_v: 12.05,
    current_a: 1.2,
    power_w: 14.5,
    relay_on: true,
    status: "ok",
    max_current_a: 2.5,
    critical: true,
    sheddable: false,
  },
  {
    id: "load_2",
    name: "Primary Motor",
    priority: 2,
    voltage_v: 12.01,
    current_a: 2.5,
    power_w: 30.0,
    relay_on: true,
    status: "on",
    max_current_a: 4.0,
    critical: false,
    sheddable: true,
  },
  {
    id: "load_3",
    name: "Aux Heater",
    priority: 3,
    voltage_v: 12.0,
    current_a: 1.8,
    power_w: 21.6,
    relay_on: true,
    status: "ok",
    max_current_a: 3.5,
    critical: false,
    sheddable: true,
  },
  {
    id: "load_4",
    name: "Workshop Lamp",
    priority: 4,
    voltage_v: 12.02,
    current_a: 0.9,
    power_w: 10.8,
    relay_on: true,
    status: "on",
    max_current_a: 2.0,
    critical: false,
    sheddable: true,
  },
];

const SAMPLE_TELEMETRY: TelemetryPayload = {
  schema_version: "1.0",
  site: "lab1",
  node: "sim-01",
  source: "simulator",
  ts: "2026-12-03T10:00:00Z",
  epoch_ms: 1796292000000,
  seq: 101,
  buffered: false,
  total_power_w: 76.9,
  bus_voltage_v: 12.03,
  temperature_c: 42.5,
  vibration: {
    rms_g: 0.145,
    peak_g: 0.31,
    dominant_freq_hz: 50.0,
    sample_rate_hz: 800,
    valid: true,
  },
  loads: SAMPLE_LOADS,
  local_safety: {
    tripped: false,
    reason: "",
  },
};

const SAMPLE_INCIDENTS: Incident[] = [
  {
    id: "inc-1",
    created_at: "2026-12-03T10:00:00Z",
    site: "lab1",
    node: "sim-01",
    source: "simulator",
    status: "open",
    diagnosis: "overload",
    confidence: 0.92,
    evidence_timestamps: ["2026-12-03T09:59:58Z"],
    recommended_action: "shed_load",
    target_load_id: "load_4",
    reasoning: "Total power approached 100 W cap.",
    mode: "offline_fallback",
    recovery_status: "pending",
    report_markdown: "## Overload Incident\nShedding lowest-priority load.",
  },
];

function makeApprovals(): ApprovalItem[] {
  const future = new Date(Date.now() + 12000).toISOString();
  return [
    {
      id: "apr-1",
      incident_id: "inc-1",
      created_at: new Date().toISOString(),
      expires_at: future,
      remaining_seconds: 12,
      risk_level: "medium",
      action: "shed_load",
      target_load_id: "load_2",
      target_load_name: "Primary Motor",
      reason: "Overload mitigation requires shedding Primary Motor",
      diagnosis: "overload",
      confidence: 0.92,
      safe_default_action: "shed_lowest_priority",
      status: "pending",
      policy_validated: true,
    },
  ];
}

const SAMPLE_AUDIT: AuditLogEntry[] = [
  {
    id: "aud-1",
    ts: "2026-12-03T10:00:02Z",
    event_type: "command_dispatched",
    severity: "warning",
    source: "operator",
    summary: "Dispatched shed_load to load_4",
    latency_ms: 38,
  },
];

const SAMPLE_LATENCY: LatencyMetrics = {
  latest_ms: 38,
  avg_ms: 41,
  p95_ms: 54,
  sample_count: 4,
};

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  db_connected: true,
  mqtt_connected: true,
  active_source: "simulator",
  active_node: "sim-01",
};

const SAMPLE_SOURCE: SourceState = {
  source: "simulator",
  active_node: "sim-01",
  esp32_online: false,
  simulator_running: true,
};

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  readonly url: string;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  close(): void {}

  emitOpen(): void {
    this.onopen?.(new Event("open"));
  }

  emitMessage(data: unknown): void {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(data) }));
  }

  emitError(): void {
    this.onerror?.(new Event("error"));
  }
}

class MockEventSource {
  static instances: MockEventSource[] = [];
  readonly url: string;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  addEventListener = vi.fn();
  removeEventListener = vi.fn();

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  emitOpen(): void {
    this.onopen?.(new Event("open"));
  }

  close(): void {}
}

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(body === null ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installHealthyBackendFetchMock() {
  const approvals = makeApprovals();
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();

    if (url.includes("/api/health")) return makeJsonResponse(SAMPLE_HEALTH);
    if (url.includes("/api/telemetry/latest"))
      return makeJsonResponse(SAMPLE_TELEMETRY);
    if (url.includes("/api/telemetry/history"))
      return makeJsonResponse({ items: [SAMPLE_TELEMETRY] });
    if (url.includes("/api/loads"))
      return makeJsonResponse({ items: SAMPLE_LOADS });
    if (url.includes("/api/incidents"))
      return makeJsonResponse({ items: SAMPLE_INCIDENTS });
    if (url.includes("/api/approvals/apr-1/approve") && method === "POST") {
      approvals[0] = { ...approvals[0], status: "approved" };
      return makeJsonResponse({
        approval: approvals[0],
        command_dispatched: true,
        cmd_id: "cmd-approve-1",
      });
    }
    if (url.includes("/api/approvals/apr-1/deny") && method === "POST") {
      approvals[0] = { ...approvals[0], status: "denied" };
      return makeJsonResponse({
        approval: approvals[0],
      });
    }
    if (url.includes("/api/approvals"))
      return makeJsonResponse({ items: approvals });
    if (url.includes("/api/audit"))
      return makeJsonResponse({ items: SAMPLE_AUDIT });
    if (url.includes("/api/metrics/latency"))
      return makeJsonResponse(SAMPLE_LATENCY);
    if (url.includes("/api/policy"))
      return makeJsonResponse({ policy: SAMPLE_POLICY });
    if (url.includes("/api/source") && method === "POST") {
      const parsed = JSON.parse(String(init?.body ?? "{}")) as {
        source: "simulator" | "esp32";
      };
      return makeJsonResponse({
        source: parsed.source,
        active_node: parsed.source === "esp32" ? "esp32-01" : "sim-01",
      });
    }
    if (url.includes("/api/source")) return makeJsonResponse(SAMPLE_SOURCE);
    if (url.includes("/api/simulator/scenario") && method === "POST") {
      const parsed = JSON.parse(String(init?.body ?? "{}")) as {
        scenario: string;
      };
      return makeJsonResponse({
        scenario: parsed.scenario,
        source: "simulator",
        node: "sim-01",
        started_at: "2026-12-03T10:01:00Z",
        status: "running",
      });
    }

    return makeJsonResponse({ detail: "Not Found" }, 404);
  });
}

function assertStrictlyNoControls(container: HTMLElement) {
  expect(
    container.querySelectorAll(
      'button, input, select, textarea, [role="button"], [role="combobox"], [role="switch"], [role="textbox"], [role="checkbox"], [role="radio"], [role="slider"], [role="spinbutton"], [contenteditable="true"]'
    )
  ).toHaveLength(0);

  const controlRoles = ["button", "combobox", "switch"] as const;
  const headerEl = container.querySelector("header");
  if (headerEl) {
    for (const role of controlRoles) {
      expect(within(headerEl).queryAllByRole(role)).toHaveLength(0);
    }
  }

  const cardTestIds = [
    "operator-console-card",
    "approval-queue-card",
    "incident-feed-card",
    "audit-log-card",
    "policy-view-card",
  ];
  for (const testId of cardTestIds) {
    const section = screen.getByTestId(testId);
    for (const role of controlRoles) {
      expect(within(section).queryAllByRole(role)).toHaveLength(0);
    }
  }

  expect(screen.queryByTestId("approve-btn-apr-1")).not.toBeInTheDocument();
  expect(screen.queryByTestId("deny-btn-apr-1")).not.toBeInTheDocument();
  expect(
    screen.queryByTestId("source-toggle-simulator")
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId("source-toggle-esp32")).not.toBeInTheDocument();
  expect(screen.queryByTestId("scenario-select")).not.toBeInTheDocument();
  expect(screen.queryByTestId("scenario-trigger-btn")).not.toBeInTheDocument();
  expect(
    screen.queryByTestId("audit-filter-reset-btn")
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId("refresh-dashboard-btn")).not.toBeInTheDocument();
}

describe("DashboardShell, Routes & Strict Read-Only Judge Mode", () => {
  const originalPollInterval = process.env.NEXT_PUBLIC_POLL_INTERVAL_MS;

  beforeEach(() => {
    process.env.NEXT_PUBLIC_POLL_INTERVAL_MS = "600000";
    MockWebSocket.instances = [];
    MockEventSource.instances = [];
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);
    vi.stubGlobal("EventSource", MockEventSource as unknown as typeof EventSource);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    if (originalPollInterval === undefined) {
      delete process.env.NEXT_PUBLIC_POLL_INTERVAL_MS;
    } else {
      process.env.NEXT_PUBLIC_POLL_INTERVAL_MS = originalPollInterval;
    }
  });

  it("omits ALL control buttons from DOM on ?mode=judge (HomePage) while rendering all read-only telemetry panels", async () => {
    vi.stubGlobal("fetch", installHealthyBackendFetchMock());

    const pageEl = await HomePage({
      searchParams: Promise.resolve({ mode: "judge" }),
    });
    const { container } = render(pageEl);

    await waitFor(() => {
      expect(screen.getByTestId("current-power-readout")).toHaveTextContent(
        "76.9 W"
      );
    });

    expect(screen.getByTestId("gridguard-dashboard")).toHaveAttribute(
      "data-mode",
      "judge"
    );
    expect(screen.getByTestId("judge-mode-badge")).toHaveTextContent(
      "Read-Only Judge Mode"
    );
    expect(screen.getByTestId("judge-mode-banner")).toBeInTheDocument();
    expect(screen.getByTestId("exit-judge-mode-link")).toHaveAttribute(
      "href",
      "/"
    );

    // Verify all read-only visualizations are visible
    expect(screen.getByTestId("power-cap-chart-area")).toBeInTheDocument();
    expect(screen.getByTestId("load-card-load_1")).toBeInTheDocument();
    expect(screen.getByTestId("load-card-load_4")).toBeInTheDocument();
    expect(screen.getByTestId("vibration-chart-area")).toBeInTheDocument();
    expect(screen.getByTestId("temperature-chart-area")).toBeInTheDocument();
    expect(screen.getByTestId("incident-diagnosis-inc-1")).toHaveTextContent(
      "overload"
    );
    expect(screen.getByTestId("approval-safe-default-apr-1")).toHaveTextContent(
      "shed_lowest_priority"
    );
    expect(screen.getByTestId("latency-latest")).toHaveTextContent("38 ms");
    expect(screen.getByTestId("audit-row-aud-1")).toBeInTheDocument();
    expect(screen.getByTestId("policy-total-cap")).toHaveTextContent("100 W");

    // Verify strict absence of all control buttons/inputs/selects
    assertStrictlyNoControls(container);
  });

  it("omits ALL control buttons from DOM on /judge (JudgePage) and locks out exit link", async () => {
    vi.stubGlobal("fetch", installHealthyBackendFetchMock());

    const { container } = render(<JudgePage />);

    await waitFor(() => {
      expect(screen.getByTestId("current-power-readout")).toHaveTextContent(
        "76.9 W"
      );
    });

    expect(screen.getByTestId("gridguard-dashboard")).toHaveAttribute(
      "data-mode",
      "judge"
    );
    expect(
      screen.queryByTestId("exit-judge-mode-link")
    ).not.toBeInTheDocument();
    assertStrictlyNoControls(container);
  });

  it("renders interactive operator controls on default route and handles WebSocket live telemetry + mutations", async () => {
    const fetchMock = installHealthyBackendFetchMock();
    vi.stubGlobal("fetch", fetchMock);

    const pageEl = await HomePage({
      searchParams: Promise.resolve({}),
    });
    render(pageEl);

    await waitFor(() => {
      expect(screen.getByTestId("current-power-readout")).toHaveTextContent(
        "76.9 W"
      );
    });

    expect(screen.getByTestId("gridguard-dashboard")).toHaveAttribute(
      "data-mode",
      "operator"
    );
    expect(screen.getByTestId("operator-mode-badge")).toHaveTextContent(
      "Operator Mode"
    );
    expect(screen.getByTestId("enter-judge-mode-link")).toHaveAttribute(
      "href",
      "/judge"
    );

    // Operator buttons are present
    expect(screen.getByTestId("approve-btn-apr-1")).toBeInTheDocument();
    expect(screen.getByTestId("deny-btn-apr-1")).toBeInTheDocument();
    expect(screen.getByTestId("source-toggle-simulator")).toBeInTheDocument();
    expect(screen.getByTestId("source-toggle-esp32")).toBeInTheDocument();
    expect(screen.getByTestId("scenario-trigger-btn")).toBeInTheDocument();

    // Live WebSocket telemetry update propagates to PowerCapChart
    expect(MockWebSocket.instances).toHaveLength(1);
    act(() => {
      MockWebSocket.instances[0]?.emitOpen();
      MockWebSocket.instances[0]?.emitMessage({
        type: "telemetry",
        ts: "2026-12-03T10:00:05Z",
        data: {
          ...SAMPLE_TELEMETRY,
          ts: "2026-12-03T10:00:05Z",
          epoch_ms: 1796292005000,
          seq: 102,
          total_power_w: 88.4,
        },
      });
    });

    expect(screen.getByTestId("current-power-readout")).toHaveTextContent(
      "88.4 W"
    );
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      /Live \(WebSocket\)/i
    );

    // Source toggle triggers POST /api/source
    fireEvent.click(screen.getByTestId("source-toggle-esp32"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "http://localhost:8000/api/source",
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ source: "esp32" }),
        })
      );
      expect(screen.getByTestId("operator-action-feedback")).toHaveTextContent(
        /switched to esp32/i
      );
    });

    // Scenario runner triggers POST /api/simulator/scenario
    fireEvent.change(screen.getByTestId("scenario-select"), {
      target: { value: "overheating" },
    });
    fireEvent.click(screen.getByTestId("scenario-trigger-btn"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "http://localhost:8000/api/simulator/scenario",
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ scenario: "overheating" }),
        })
      );
      expect(screen.getByTestId("operator-action-feedback")).toHaveTextContent(
        /scenario "overheating" started/i
      );
    });

    // Approval queue Approve button triggers POST /api/approvals/apr-1/approve
    fireEvent.click(screen.getByTestId("approve-btn-apr-1"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "http://localhost:8000/api/approvals/apr-1/approve",
        expect.objectContaining({ method: "POST" })
      );
      expect(screen.getByTestId("operator-action-feedback")).toHaveTextContent(
        /Approved action shed_load/i
      );
      expect(screen.queryByTestId("approve-btn-apr-1")).not.toBeInTheDocument();
    });
  });

  it("displays explicit disconnected state with ZERO fake/mock live telemetry when backend is offline", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      })
    );

    render(<DashboardShell initialJudgeMode={false} />);

    await waitFor(() => {
      expect(
        screen.getByTestId("backend-disconnected-banner")
      ).toBeInTheDocument();
    });

    expect(screen.getByTestId("backend-status-badge")).toHaveTextContent(
      "Backend Disconnected"
    );
    expect(screen.getByTestId("backend-disconnected-banner")).toHaveTextContent(
      /No synthetic or mock live telemetry is displayed/i
    );
    expect(screen.getByTestId("power-cap-empty")).toHaveTextContent(
      /Awaiting live power telemetry/i
    );
    expect(screen.getByTestId("load-cards-empty")).toHaveTextContent(
      /Awaiting load channel telemetry/i
    );
    expect(screen.getByTestId("machine-health-empty")).toHaveTextContent(
      /Awaiting machine-health telemetry/i
    );
    expect(screen.getByTestId("current-power-readout")).toHaveTextContent("—");
    expect(screen.queryByTestId("load-card-load_1")).not.toBeInTheDocument();
  });

  it("displays explicit awaiting-telemetry state when backend is online (404 on latest) with zero fake telemetry", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/health")) return makeJsonResponse(SAMPLE_HEALTH);
        if (url.includes("/api/telemetry/latest"))
          return makeJsonResponse({ detail: "No telemetry yet" }, 404);
        if (url.includes("/api/telemetry/history"))
          return makeJsonResponse({ items: [] });
        if (url.includes("/api/loads")) return makeJsonResponse({ items: [] });
        if (url.includes("/api/incidents"))
          return makeJsonResponse({ items: [] });
        if (url.includes("/api/approvals"))
          return makeJsonResponse({ items: [] });
        if (url.includes("/api/audit")) return makeJsonResponse({ items: [] });
        if (url.includes("/api/metrics/latency"))
          return makeJsonResponse({
            latest_ms: null,
            avg_ms: null,
            p95_ms: null,
            sample_count: 0,
          });
        if (url.includes("/api/policy"))
          return makeJsonResponse({ policy: SAMPLE_POLICY });
        if (url.includes("/api/source")) return makeJsonResponse(SAMPLE_SOURCE);
        return makeJsonResponse({}, 404);
      })
    );

    render(<DashboardShell initialJudgeMode={true} />);

    await waitFor(() => {
      expect(
        screen.getByTestId("awaiting-telemetry-banner")
      ).toBeInTheDocument();
    });

    expect(screen.getByTestId("backend-status-badge")).toHaveTextContent(
      "Backend Connected"
    );
    expect(screen.getByTestId("power-cap-empty")).toBeInTheDocument();
    expect(screen.getByTestId("load-cards-empty")).toBeInTheDocument();
    expect(screen.getByTestId("machine-health-empty")).toBeInTheDocument();
    expect(screen.getByTestId("current-power-readout")).toHaveTextContent("—");
  });

  it("enters Read-Only Judge Mode when ?mode=foo&mode=judge duplicate query params are present", async () => {
    vi.stubGlobal("fetch", installHealthyBackendFetchMock());

    const pageEl = await HomePage({
      searchParams: Promise.resolve({ mode: ["foo", "judge"] }),
    });
    const { container } = render(pageEl);

    await waitFor(() => {
      expect(screen.getByTestId("current-power-readout")).toHaveTextContent(
        "76.9 W"
      );
    });

    expect(screen.getByTestId("gridguard-dashboard")).toHaveAttribute(
      "data-mode",
      "judge"
    );
    expect(screen.getByTestId("judge-mode-badge")).toBeInTheDocument();
    assertStrictlyNoControls(container);
  });

  it("clears stale telemetry and sets active source to unknown when backend disconnects mid-session", async () => {
    let offline = false;
    const healthyFetch = installHealthyBackendFetchMock();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (offline) {
          throw new TypeError("Network down");
        }
        return healthyFetch(input, init);
      })
    );

    render(<DashboardShell initialJudgeMode={false} />);

    await waitFor(() => {
      expect(screen.getByTestId("current-power-readout")).toHaveTextContent(
        "76.9 W"
      );
    });
    expect(screen.getByTestId("load-card-load_1")).toBeInTheDocument();
    expect(screen.getByTestId("active-source-badge")).toHaveTextContent(
      "simulator · sim-01"
    );

    offline = true;
    fireEvent.click(screen.getByTestId("refresh-dashboard-btn"));

    await waitFor(() => {
      expect(
        screen.getByTestId("backend-disconnected-banner")
      ).toBeInTheDocument();
    });

    expect(screen.getByTestId("current-power-readout")).toHaveTextContent("—");
    expect(screen.queryByTestId("load-card-load_1")).not.toBeInTheDocument();
    expect(screen.getByTestId("power-cap-empty")).toBeInTheDocument();
    expect(screen.getByTestId("load-cards-empty")).toBeInTheDocument();
    expect(screen.getByTestId("machine-health-empty")).toBeInTheDocument();
    expect(screen.getByTestId("active-source-badge")).toHaveTextContent(
      "source unknown"
    );
  });

  it("reports Backend Disconnected when /api/telemetry/latest returns 404 while /api/health and other endpoints fail with 500", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/telemetry/latest")) {
          return makeJsonResponse({ detail: "Not Found" }, 404);
        }
        return makeJsonResponse({ detail: "Internal Server Error" }, 500);
      })
    );

    render(<DashboardShell initialJudgeMode={false} />);

    await waitFor(() => {
      expect(
        screen.getByTestId("backend-disconnected-banner")
      ).toBeInTheDocument();
    });

    expect(screen.getByTestId("backend-status-badge")).toHaveTextContent(
      "Backend Disconnected"
    );
    expect(
      screen.queryByTestId("awaiting-telemetry-banner")
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("active-source-badge")).toHaveTextContent(
      "source unknown"
    );
  });

  it("shows Connecting (sse) instead of Live (SSE Fallback) until EventSource opens", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Backend offline");
      })
    );

    const { unmount } = render(<DashboardShell initialJudgeMode={false} />);

    // Flush initial fetch rejection
    await act(async () => {
      for (let i = 0; i < 8; i++) {
        await Promise.resolve();
      }
    });
    expect(
      screen.getByTestId("backend-disconnected-banner")
    ).toBeInTheDocument();

    expect(MockWebSocket.instances).toHaveLength(1);
    act(() => {
      MockWebSocket.instances[0]?.emitError();
    });
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      "Reconnecting (websocket)"
    );

    // Advance past first WS backoff (1000ms + up to 250ms jitter)
    await act(async () => {
      vi.advanceTimersByTime(1500);
    });
    expect(MockWebSocket.instances).toHaveLength(2);

    // 2nd WS failure opens SSE in connecting state (not premature Live SSE Fallback)
    act(() => {
      MockWebSocket.instances[1]?.emitError();
    });
    expect(MockEventSource.instances).toHaveLength(1);
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      "Connecting (sse)"
    );
    expect(screen.getByTestId("stream-status-badge")).not.toHaveTextContent(
      "Live (SSE Fallback)"
    );

    // Once EventSource opens, badge transitions to Live (SSE Fallback)
    act(() => {
      MockEventSource.instances[0]?.emitOpen();
    });
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      "Live (SSE Fallback) (sse)"
    );

    unmount();
    vi.useRealTimers();
  });
});
