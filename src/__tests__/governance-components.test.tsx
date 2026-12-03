import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApprovalQueue } from "@/components/approval-queue";
import { AuditLog } from "@/components/audit-log";
import { IncidentFeed } from "@/components/incident-feed";
import { OperatorConsole } from "@/components/operator-console";
import { PolicyView } from "@/components/policy-view";
import type {
  ApprovalItem,
  AuditLogEntry,
  HealthResponse,
  Incident,
  LatencyMetrics,
  PolicyConfig,
  SimulatorScenario,
  SourceState,
} from "@/lib/types";

const SAMPLE_INCIDENTS: Incident[] = [
  {
    id: "inc-1",
    created_at: "2026-12-03T07:30:00Z",
    site: "lab1",
    node: "sim-01",
    source: "simulator",
    status: "open",
    diagnosis: "overload",
    confidence: 0.91,
    evidence_timestamps: ["2026-12-03T07:29:58Z", "2026-12-03T07:29:59Z"],
    recommended_action: "shed_load",
    target_load_id: "load_4",
    reasoning: "Total power exceeded 100 W cap for two consecutive samples.",
    mode: "groq",
    recovery_status: "verified",
    recovery_detail: "Power dropped to 72 W",
    report_markdown: "## Overload Incident\nShed load_4 successfully.",
    summary: "Bus overload mitigated",
  },
  {
    id: "inc-2",
    created_at: "2026-12-03T07:31:00Z",
    site: "lab1",
    node: "esp32-01",
    source: "esp32",
    status: "escalated",
    diagnosis: "uncertain, escalate",
    confidence: 0.48,
    evidence_timestamps: ["2026-12-03T07:30:59Z"],
    recommended_action: "emergency_cutoff",
    target_load_id: "load_2",
    reasoning: "Conflicting vibration and current spikes; human review requested.",
    mode: "offline_fallback",
    recovery_status: "pending",
    report_markdown: "## Escalation Report\nAwaiting operator approval.",
  },
];

const SAMPLE_POLICY: PolicyConfig = {
  total_power_cap_w: 100,
  effective_power_cap_w: 75,
  quiet_hours: {
    enabled: true,
    start: "22:00",
    end: "06:00",
    timezone: "UTC",
    power_cap_w: 75,
    restricted_loads: ["load_3", "load_4"],
    active_now: true,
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

const SAMPLE_AUDIT_ENTRIES: AuditLogEntry[] = [
  {
    id: "aud-1",
    ts: "2026-12-03T07:30:05Z",
    event_type: "command_dispatched",
    severity: "warning",
    source: "operator",
    summary: "Dispatched shed_load to load_4",
    latency_ms: 42,
  },
  {
    id: "aud-2",
    ts: "2026-12-03T07:30:10Z",
    event_type: "recovery_verified",
    severity: "info",
    source: "system",
    summary: "Bus power returned below cap",
    latency_ms: 58,
  },
  {
    id: "aud-3",
    ts: "2026-12-03T07:30:15Z",
    event_type: "local_safety_trip",
    severity: "critical",
    source: "esp32",
    summary: "Over-temperature hardware trip on Primary Motor",
    latency_ms: null,
  },
];

const SAMPLE_LATENCY: LatencyMetrics = {
  latest_ms: 42,
  avg_ms: 48,
  p95_ms: 65,
  sample_count: 5,
};

const SAMPLE_SOURCE: SourceState = {
  source: "simulator",
  active_node: "sim-01",
  esp32_online: false,
  simulator_running: true,
};

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  db_connected: true,
  mqtt_connected: true,
  active_source: "simulator",
};

describe("IncidentFeed", () => {
  it("renders diagnosis labels, confidence, mode, evidence timestamps, recovery badge, and <details> report with zero buttons", () => {
    const { container } = render(
      <IncidentFeed
        incidents={SAMPLE_INCIDENTS}
        selectedIncidentId="inc-1"
        judgeMode={false}
      />
    );

    expect(screen.getByTestId("incident-diagnosis-inc-1")).toHaveTextContent(
      "overload"
    );
    expect(screen.getByTestId("incident-diagnosis-inc-2")).toHaveTextContent(
      "uncertain, escalate"
    );
    expect(screen.getByTestId("incident-confidence-inc-1")).toHaveTextContent(
      "91%"
    );
    expect(screen.getByTestId("incident-mode-inc-1")).toHaveTextContent(
      "groq"
    );
    expect(screen.getByTestId("incident-mode-inc-2")).toHaveTextContent(
      "offline_fallback"
    );
    expect(screen.getByTestId("incident-recovery-inc-1")).toHaveTextContent(
      "verified"
    );
    expect(screen.getByTestId("incident-recovery-inc-2")).toHaveTextContent(
      "pending"
    );
    expect(screen.getByText(/shed_load -> load_4/i)).toBeInTheDocument();
    expect(screen.getByText(/Shed load_4 successfully/i)).toBeInTheDocument();

    expect(
      screen.getByTestId("incident-report-details-inc-1").tagName
    ).toBe("DETAILS");
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(container.querySelectorAll("button")).toHaveLength(0);
  });

  it("maintains zero buttons in Judge Mode and handles empty state", () => {
    const { container } = render(
      <IncidentFeed incidents={[]} judgeMode={true} />
    );
    expect(screen.getByText(/No incidents recorded/i)).toBeInTheDocument();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(container.querySelectorAll("button")).toHaveLength(0);
  });
});

describe("ApprovalQueue", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("ticks countdown every 1 second and invokes onApprove / onDeny in Operator Mode", () => {
    vi.useFakeTimers();
    const baseNow = new Date("2026-12-03T07:31:00.000Z");
    vi.setSystemTime(baseNow);

    const approvals: ApprovalItem[] = [
      {
        id: "apr-1",
        incident_id: "inc-2",
        created_at: "2026-12-03T07:31:00.000Z",
        expires_at: "2026-12-03T07:31:15.000Z",
        risk_level: "high",
        action: "shed_load",
        target_load_id: "load_2",
        target_load_name: "Primary Motor",
        reason: "Rotor imbalance persisted for 3 windows",
        diagnosis: "rotor_imbalance",
        confidence: 0.87,
        safe_default_action: "shed_lowest_priority",
        status: "pending",
        policy_validated: true,
      },
      {
        id: "apr-2",
        incident_id: "inc-1",
        created_at: "2026-12-03T07:30:00.000Z",
        expires_at: "2026-12-03T07:30:15.000Z",
        risk_level: "medium",
        action: "restore_load",
        target_load_id: "load_4",
        reason: "Post-incident restore",
        safe_default_action: "keep_shed",
        status: "approved",
        policy_validated: true,
      },
    ];

    const onApprove = vi.fn();
    const onDeny = vi.fn();

    render(
      <ApprovalQueue
        approvals={approvals}
        judgeMode={false}
        onApprove={onApprove}
        onDeny={onDeny}
      />
    );

    expect(screen.getByTestId("approval-risk-apr-1")).toHaveTextContent(/high/i);
    expect(screen.getByTestId("approval-safe-default-apr-1")).toHaveTextContent(
      "shed_lowest_priority"
    );
    expect(screen.getAllByText(/Policy Validated/i)).toHaveLength(2);
    expect(screen.getByText(/87%/i)).toBeInTheDocument();
    expect(screen.getByTestId("approval-countdown-apr-1")).toHaveTextContent(
      "15s remaining"
    );

    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(screen.getByTestId("approval-countdown-apr-1")).toHaveTextContent(
      "14s remaining"
    );

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByTestId("approval-countdown-apr-1")).toHaveTextContent(
      "11s remaining"
    );

    const approveBtn = screen.getByTestId("approve-btn-apr-1");
    const denyBtn = screen.getByTestId("deny-btn-apr-1");
    expect(approveBtn).toBeEnabled();
    expect(denyBtn).toBeEnabled();

    // Already-approved item does not render Approve/Deny buttons
    expect(screen.queryByTestId("approve-btn-apr-2")).not.toBeInTheDocument();
    expect(screen.queryByTestId("deny-btn-apr-2")).not.toBeInTheDocument();

    fireEvent.click(approveBtn);
    expect(onApprove).toHaveBeenCalledWith("apr-1");

    fireEvent.click(denyBtn);
    expect(onDeny).toHaveBeenCalledWith("apr-1");
  });

  it("completely omits Approve and Deny buttons from DOM in Judge Mode while keeping countdown and safe default visible", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-03T07:31:00.000Z"));

    const approvals: ApprovalItem[] = [
      {
        id: "apr-1",
        incident_id: "inc-2",
        created_at: "2026-12-03T07:31:00.000Z",
        expires_at: "2026-12-03T07:31:10.000Z",
        risk_level: "medium",
        action: "shed_load",
        target_load_id: "load_2",
        reason: "Overload mitigation",
        safe_default_action: "shed_lowest_priority",
        status: "pending",
        policy_validated: true,
      },
    ];

    const { container } = render(
      <ApprovalQueue approvals={approvals} judgeMode={true} />
    );

    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(container.querySelectorAll("button")).toHaveLength(0);
    expect(screen.queryByTestId("approve-btn-apr-1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("deny-btn-apr-1")).not.toBeInTheDocument();

    expect(screen.getByTestId("approval-countdown-apr-1")).toHaveTextContent(
      "10s remaining"
    );
    expect(screen.getByTestId("approval-safe-default-apr-1")).toHaveTextContent(
      "shed_lowest_priority"
    );
    expect(screen.getByText(/Overload mitigation/i)).toBeInTheDocument();
  });

  it("tracks per-item arrival timestamps so late-arriving approvals count down accurately from remaining_seconds", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-03T07:31:00.000Z"));

    const initialItem: ApprovalItem = {
      id: "apr-init",
      incident_id: "inc-1",
      created_at: "2026-12-03T07:31:00.000Z",
      expires_at: "",
      remaining_seconds: 20,
      risk_level: "medium",
      action: "shed_load",
      target_load_id: "load_2",
      reason: "Initial pending approval",
      safe_default_action: "shed_lowest_priority",
      status: "pending",
      policy_validated: true,
    };

    const { rerender } = render(
      <ApprovalQueue approvals={[initialItem]} judgeMode={false} />
    );

    expect(screen.getByTestId("approval-countdown-apr-init")).toHaveTextContent(
      "20s remaining"
    );

    act(() => {
      vi.advanceTimersByTime(12000);
    });
    expect(screen.getByTestId("approval-countdown-apr-init")).toHaveTextContent(
      "8s remaining"
    );

    const lateItem: ApprovalItem = {
      id: "apr-late",
      incident_id: "inc-2",
      created_at: "2026-12-03T07:31:12.000Z",
      expires_at: "",
      remaining_seconds: 15,
      risk_level: "high",
      action: "emergency_cutoff",
      target_load_id: "load_2",
      reason: "Late-arriving approval",
      safe_default_action: "shed_lowest_priority",
      status: "pending",
      policy_validated: true,
    };

    rerender(
      <ApprovalQueue approvals={[initialItem, lateItem]} judgeMode={false} />
    );

    expect(screen.getByTestId("approval-countdown-apr-late")).toHaveTextContent(
      "15s remaining"
    );

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByTestId("approval-countdown-apr-late")).toHaveTextContent(
      "12s remaining"
    );
    expect(screen.getByTestId("approval-countdown-apr-init")).toHaveTextContent(
      "5s remaining"
    );
  });
});

describe("AuditLog", () => {
  it("displays Command-to-Relay latency metrics and supports interactive filtering + reset in Operator Mode", () => {
    const onFiltersChange = vi.fn();

    render(
      <AuditLog
        entries={SAMPLE_AUDIT_ENTRIES}
        latency={SAMPLE_LATENCY}
        judgeMode={false}
        onFiltersChange={onFiltersChange}
      />
    );

    expect(screen.getByTestId("latency-latest")).toHaveTextContent("42 ms");
    expect(screen.getByTestId("latency-avg")).toHaveTextContent("48 ms");
    expect(screen.getByTestId("latency-p95")).toHaveTextContent("65 ms");
    expect(screen.getByTestId("latency-samples")).toHaveTextContent("5");

    expect(screen.getByTestId("audit-row-aud-1")).toBeInTheDocument();
    expect(screen.getByTestId("audit-row-aud-2")).toBeInTheDocument();
    expect(screen.getByTestId("audit-row-aud-3")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("audit-severity-filter"), {
      target: { value: "critical" },
    });
    expect(onFiltersChange).toHaveBeenCalledWith(
      expect.objectContaining({ severity: "critical" })
    );
    expect(screen.queryByTestId("audit-row-aud-1")).not.toBeInTheDocument();
    expect(screen.getByTestId("audit-row-aud-3")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("audit-filter-reset-btn"));
    expect(screen.getByTestId("audit-row-aud-1")).toBeInTheDocument();
    expect(screen.getByTestId("audit-row-aud-2")).toBeInTheDocument();
    expect(screen.getByTestId("audit-row-aud-3")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("audit-search-input"), {
      target: { value: "load_4" },
    });
    expect(screen.getByTestId("audit-row-aud-1")).toBeInTheDocument();
    expect(screen.queryByTestId("audit-row-aud-2")).not.toBeInTheDocument();
  });

  it("removes all filter buttons, selects, inputs, and comboboxes in Judge Mode while preserving latency and table", () => {
    const { container } = render(
      <AuditLog
        entries={SAMPLE_AUDIT_ENTRIES}
        latency={SAMPLE_LATENCY}
        judgeMode={true}
      />
    );

    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryAllByRole("combobox")).toHaveLength(0);
    expect(container.querySelectorAll("button")).toHaveLength(0);
    expect(container.querySelectorAll("select")).toHaveLength(0);
    expect(container.querySelectorAll("input")).toHaveLength(0);
    expect(
      screen.queryByTestId("audit-filter-reset-btn")
    ).not.toBeInTheDocument();

    expect(screen.getByTestId("latency-latest")).toHaveTextContent("42 ms");
    expect(screen.getByTestId("latency-p95")).toHaveTextContent("65 ms");
    expect(screen.getByTestId("audit-row-aud-1")).toBeInTheDocument();
    expect(screen.getByTestId("audit-row-aud-3")).toBeInTheDocument();
  });
});

describe("PolicyView", () => {
  it("renders power caps, quiet hours, per-load table, thresholds, and approval policy with zero buttons", () => {
    const { container } = render(<PolicyView policy={SAMPLE_POLICY} />);

    expect(screen.getByTestId("policy-total-cap")).toHaveTextContent("100 W");
    expect(screen.getByTestId("policy-effective-cap")).toHaveTextContent(
      "75 W"
    );
    expect(
      screen.getByTestId("policy-quiet-hours-enabled")
    ).toHaveTextContent("Enabled");
    expect(screen.getByText(/22:00–06:00/i)).toBeInTheDocument();
    expect(screen.getByText(/load_3, load_4/i)).toBeInTheDocument();
    expect(screen.getByText(/Cooling Fan/i)).toBeInTheDocument();
    expect(screen.getByText(/Primary Motor/i)).toBeInTheDocument();
    expect(screen.getByTestId("policy-approval-timeout")).toHaveTextContent(
      "15s"
    );
    expect(screen.getByTestId("policy-safe-default")).toHaveTextContent(
      "shed_lowest_priority"
    );
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(container.querySelectorAll("button")).toHaveLength(0);
  });

  it("handles null policy gracefully", () => {
    render(<PolicyView policy={null} />);
    expect(
      screen.getByText(/Policy configuration unavailable/i)
    ).toBeInTheDocument();
  });

  it("renders safely when quiet_hours.restricted_loads or optional arrays are missing", () => {
    const partialPolicy = {
      ...SAMPLE_POLICY,
      quiet_hours: {
        ...SAMPLE_POLICY.quiet_hours,
        restricted_loads: undefined as unknown as string[],
      },
      loads: undefined as unknown as PolicyConfig["loads"],
    };

    render(<PolicyView policy={partialPolicy} />);
    expect(screen.getByTestId("policy-total-cap")).toHaveTextContent("100 W");
    expect(screen.getByTestId("policy-restricted-loads")).toHaveTextContent(
      "None"
    );
    expect(screen.getByText(/No load policies configured/i)).toBeInTheDocument();
  });
});

describe("OperatorConsole", () => {
  it("renders health, stream status, source toggles, and all 7 scenarios in Operator Mode", () => {
    const onSourceChange = vi.fn();
    const onTriggerScenario = vi.fn();

    render(
      <OperatorConsole
        sourceState={SAMPLE_SOURCE}
        health={SAMPLE_HEALTH}
        streamStatus="connected"
        streamTransport="websocket"
        judgeMode={false}
        onSourceChange={onSourceChange}
        onTriggerScenario={onTriggerScenario}
      />
    );

    expect(screen.getByTestId("active-source-badge")).toHaveTextContent(
      /simulator/i
    );
    expect(screen.getByTestId("health-status-badge")).toHaveTextContent(
      /ok/i
    );
    expect(screen.getByTestId("db-status-badge")).toHaveTextContent(/ok/i);
    expect(screen.getByTestId("mqtt-status-badge")).toHaveTextContent(
      /connected/i
    );
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      /Live \(WebSocket\)/i
    );

    fireEvent.click(screen.getByTestId("source-toggle-esp32"));
    expect(onSourceChange).toHaveBeenCalledWith("esp32");

    fireEvent.click(screen.getByTestId("source-toggle-simulator"));
    expect(onSourceChange).toHaveBeenCalledWith("simulator");

    const select = screen.getByTestId("scenario-select") as HTMLSelectElement;
    const expectedScenarios: SimulatorScenario[] = [
      "normal",
      "overload",
      "rotor_imbalance",
      "overheating",
      "sensor_dropout",
      "network_loss",
      "ambiguous_escalation",
    ];
    const optionValues = Array.from(select.options).map((o) => o.value);
    expect(optionValues).toEqual(expectedScenarios);

    fireEvent.change(select, { target: { value: "rotor_imbalance" } });
    fireEvent.click(screen.getByTestId("scenario-trigger-btn"));
    expect(onTriggerScenario).toHaveBeenCalledWith("rotor_imbalance");
  });

  it("completely removes source toggle buttons, scenario select, and trigger button in Judge Mode", () => {
    const { container } = render(
      <OperatorConsole
        sourceState={{ source: "esp32", active_node: "esp32-01" }}
        health={SAMPLE_HEALTH}
        streamStatus="fallback_sse"
        streamTransport="sse"
        judgeMode={true}
      />
    );

    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.queryAllByRole("combobox")).toHaveLength(0);
    expect(screen.queryAllByRole("switch")).toHaveLength(0);
    expect(container.querySelectorAll("button")).toHaveLength(0);
    expect(container.querySelectorAll("select")).toHaveLength(0);
    expect(container.querySelectorAll("input")).toHaveLength(0);

    expect(
      screen.queryByTestId("source-toggle-simulator")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("source-toggle-esp32")
    ).not.toBeInTheDocument();
    expect(screen.queryByTestId("scenario-select")).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("scenario-trigger-btn")
    ).not.toBeInTheDocument();

    expect(screen.getByTestId("active-source-badge")).toHaveTextContent(
      /esp32/i
    );
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      /Live \(SSE Fallback\)/i
    );
  });

  it("displays 'source unknown' when both health and sourceState are null", () => {
    render(
      <OperatorConsole
        sourceState={null}
        health={null}
        streamStatus="disconnected"
        streamTransport="none"
        judgeMode={false}
      />
    );

    expect(screen.getByTestId("active-source-badge")).toHaveTextContent(
      "source unknown"
    );
    expect(screen.getByTestId("health-status-badge")).toHaveTextContent(
      "API: unknown"
    );
    expect(screen.getByTestId("stream-status-badge")).toHaveTextContent(
      "Disconnected (none)"
    );
  });
});
