import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LoadCards } from "@/components/load-cards";
import { MachineHealthCharts } from "@/components/machine-health-charts";
import { PowerCapChart } from "@/components/power-cap-chart";
import type {
  Incident,
  LoadPolicyConfig,
  LoadState,
  PolicyConfig,
  PolicyThresholds,
  TelemetryPayload,
} from "@/lib/types";

const POLICY_LOADS: LoadPolicyConfig[] = [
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
];

const SAMPLE_THRESHOLDS: PolicyThresholds = {
  temperature_warn_c: 55.0,
  temperature_critical_c: 75.0,
  vibration_rms_warn_g: 0.45,
  vibration_rms_critical_g: 0.85,
  sensor_dropout_timeout_s: 5,
  network_loss_timeout_s: 15,
};

function makePolicy(quietActive = false): PolicyConfig {
  return {
    total_power_cap_w: 100.0,
    quiet_hours: {
      enabled: true,
      start: "22:00",
      end: "06:00",
      timezone: "UTC",
      power_cap_w: 60.0,
      restricted_loads: ["load_3", "load_4"],
      active_now: quietActive,
    },
    loads: POLICY_LOADS,
    thresholds: SAMPLE_THRESHOLDS,
    approval: {
      timeout_seconds: 15,
      safe_default_action: "shed_lowest_priority",
    },
    effective_power_cap_w: quietActive ? 60.0 : 100.0,
  };
}

function makeTelemetry(overrides: Partial<TelemetryPayload> = {}): TelemetryPayload {
  return {
    schema_version: "1.0",
    site: "lab1",
    node: "sim-01",
    source: "simulator",
    ts: "2026-12-03T07:30:00Z",
    epoch_ms: 1796283000000,
    seq: 10,
    buffered: false,
    total_power_w: 78.5,
    bus_voltage_v: 12.05,
    temperature_c: 41.2,
    vibration: {
      rms_g: 0.142,
      peak_g: 0.315,
      dominant_freq_hz: 50.0,
      sample_rate_hz: 800,
      valid: true,
    },
    loads: [
      {
        id: "load_1",
        name: "Cooling Fan",
        priority: 1,
        voltage_v: 12.05,
        current_a: 1.2,
        power_w: 14.5,
        relay_on: true,
        status: "ok",
      },
      {
        id: "load_2",
        name: "Primary Motor",
        priority: 2,
        voltage_v: 12.02,
        current_a: 2.5,
        power_w: 30.0,
        relay_on: true,
        status: "on",
      },
      {
        id: "load_3",
        name: "Aux Heater",
        priority: 3,
        voltage_v: 12.0,
        current_a: 2.0,
        power_w: 24.0,
        relay_on: true,
        status: "ok",
      },
      {
        id: "load_4",
        name: "Workshop Lamp",
        priority: 4,
        voltage_v: 0.0,
        current_a: 0.0,
        power_w: 0.0,
        relay_on: false,
        status: "shed",
      },
    ],
    local_safety: {
      tripped: false,
      reason: "",
    },
    ...overrides,
  };
}

function assertZeroControlElements(container: HTMLElement) {
  expect(container.querySelectorAll("button")).toHaveLength(0);
  expect(container.querySelectorAll("input")).toHaveLength(0);
  expect(container.querySelectorAll("select")).toHaveLength(0);
  expect(container.querySelectorAll('[role="switch"]')).toHaveLength(0);
}

describe("PowerCapChart", () => {
  it("renders live power, policy cap readout, headroom, and inactive quiet hours", () => {
    const t1 = makeTelemetry({
      ts: "2026-12-03T07:30:00Z",
      epoch_ms: 1796283000000,
      total_power_w: 72.0,
    });
    const t2 = makeTelemetry({
      ts: "2026-12-03T07:30:05Z",
      epoch_ms: 1796283005000,
      total_power_w: 78.5,
    });

    const { container } = render(
      <PowerCapChart
        history={[t1, t2]}
        policy={makePolicy(false)}
        latest={t2}
      />
    );

    expect(screen.getByTestId("current-power-readout")).toHaveTextContent("78.5 W");
    expect(screen.getByTestId("effective-cap-readout")).toHaveTextContent("100.0 W");
    expect(screen.getByTestId("power-headroom-readout")).toHaveTextContent("+21.5 W");
    expect(screen.getByTestId("power-utilization-readout")).toHaveTextContent("78.5%");
    expect(screen.getByTestId("quiet-hours-indicator")).toHaveTextContent(
      "Quiet Hours: Inactive"
    );
    expect(screen.getByTestId("power-cap-chart-area")).toBeInTheDocument();
    expect(screen.getByText(/Policy Cap: 100\.0 W/i)).toBeInTheDocument();
    assertZeroControlElements(container);
  });

  it("renders quiet hours active cap and over-cap negative headroom", () => {
    const t1 = makeTelemetry({
      total_power_w: 78.5,
      quiet_hours_active: true,
      power_cap_w: 60.0,
    });

    const { container } = render(
      <PowerCapChart
        history={[t1]}
        policy={makePolicy(true)}
        latest={t1}
      />
    );

    expect(screen.getByTestId("quiet-hours-indicator")).toHaveTextContent(
      "Quiet Hours: Active"
    );
    expect(screen.getByTestId("effective-cap-readout")).toHaveTextContent("60.0 W");
    expect(screen.getByTestId("power-headroom-readout")).toHaveTextContent("-18.5 W");
    expect(screen.getByText(/Quiet Hours Cap: 60\.0 W/i)).toBeInTheDocument();
    assertZeroControlElements(container);
  });

  it("renders explicit awaiting-telemetry state when empty and disconnected", () => {
    const { container } = render(
      <PowerCapChart history={[]} policy={makePolicy(false)} latest={null} />
    );

    expect(screen.getByTestId("power-cap-empty")).toHaveTextContent(
      /Awaiting live power telemetry/i
    );
    expect(screen.queryByTestId("power-cap-chart-area")).not.toBeInTheDocument();
    assertZeroControlElements(container);
  });

  it("renders '—' instead of '0.0 W' when total_power_w is NaN", () => {
    const malformed = makeTelemetry({
      total_power_w: Number.NaN,
    });

    const { container } = render(
      <PowerCapChart
        history={[malformed]}
        policy={makePolicy(false)}
        latest={malformed}
      />
    );

    expect(screen.getByTestId("current-power-readout")).toHaveTextContent("—");
    expect(screen.getByTestId("power-headroom-readout")).toHaveTextContent("—");
    expect(screen.getByTestId("power-utilization-readout")).toHaveTextContent("—");
    assertZeroControlElements(container);
  });
});

describe("LoadCards", () => {
  it("renders all 4 load cards with electrical values, priorities, criticality, relays, and statuses", () => {
    const loads: LoadState[] = [
      {
        id: "load_1",
        name: "Cooling Fan",
        priority: 1,
        voltage_v: 12.08,
        current_a: 1.25,
        power_w: 15.1,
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
        current_a: 4.3,
        power_w: 51.6,
        relay_on: false,
        status: "tripped_over_current",
        max_current_a: 4.0,
        critical: false,
        sheddable: true,
      },
      {
        id: "load_3",
        name: "Aux Heater",
        priority: 3,
        voltage_v: 12.0,
        current_a: 0.0,
        power_w: 0.0,
        relay_on: false,
        status: "comm_loss_shed",
        max_current_a: 3.5,
        critical: false,
        sheddable: true,
      },
      {
        id: "load_4",
        name: "Workshop Lamp",
        priority: 4,
        voltage_v: 12.04,
        current_a: 0.9,
        power_w: 10.8,
        relay_on: true,
        status: "on",
        max_current_a: 2.0,
        critical: false,
        sheddable: true,
      },
    ];

    const { container } = render(
      <LoadCards loads={loads} latestTelemetry={null} policyLoads={POLICY_LOADS} />
    );

    const fanCard = screen.getByTestId("load-card-load_1");
    expect(within(fanCard).getByText("Cooling Fan")).toBeInTheDocument();
    expect(within(fanCard).getByText("load_1")).toBeInTheDocument();
    expect(within(fanCard).getByTestId("load-priority-load_1")).toHaveTextContent("P1");
    expect(within(fanCard).getByTestId("load-criticality-load_1")).toHaveTextContent(
      "Critical"
    );
    expect(within(fanCard).getByTestId("load-power-load_1")).toHaveTextContent("15.1 W");
    expect(within(fanCard).getByTestId("load-voltage-load_1")).toHaveTextContent("12.08 V");
    expect(within(fanCard).getByTestId("load-current-load_1")).toHaveTextContent("1.25 A");
    expect(within(fanCard).getByTestId("load-relay-load_1")).toHaveTextContent("ON");
    expect(within(fanCard).getByTestId("load-status-load_1")).toHaveTextContent("ok");

    const motorCard = screen.getByTestId("load-card-load_2");
    expect(within(motorCard).getByTestId("load-priority-load_2")).toHaveTextContent("P2");
    expect(within(motorCard).getByTestId("load-sheddable-load_2")).toHaveTextContent(
      "Sheddable"
    );
    expect(within(motorCard).getByTestId("load-relay-load_2")).toHaveTextContent("OFF");
    expect(within(motorCard).getByTestId("load-status-load_2")).toHaveTextContent(
      "tripped_over_current"
    );

    expect(screen.getByTestId("load-status-load_3")).toHaveTextContent("comm_loss_shed");
    expect(screen.getByTestId("load-status-load_4")).toHaveTextContent("on");
    assertZeroControlElements(container);
  });

  it("falls back to latestTelemetry.loads and policyLoads enrichment when loads array is empty", () => {
    const telemetry = makeTelemetry({
      local_safety: { tripped: true, reason: "Over-temperature >= 75.0 C" },
    });

    const { container } = render(
      <LoadCards
        loads={[]}
        latestTelemetry={telemetry}
        policyLoads={POLICY_LOADS}
      />
    );

    expect(screen.getByTestId("load-cards-local-safety-alert")).toHaveTextContent(
      /Over-temperature >= 75\.0 C/i
    );
    expect(screen.getByTestId("load-card-load_1")).toBeInTheDocument();
    expect(screen.getByTestId("load-card-load_2")).toBeInTheDocument();
    expect(screen.getByTestId("load-card-load_3")).toBeInTheDocument();
    expect(screen.getByTestId("load-card-load_4")).toBeInTheDocument();
    expect(screen.getByTestId("load-criticality-load_1")).toHaveTextContent("Critical");
    expect(screen.getByTestId("load-status-load_4")).toHaveTextContent("shed");
    assertZeroControlElements(container);
  });

  it("renders awaiting-telemetry notice when no loads exist", () => {
    const { container } = render(
      <LoadCards loads={[]} latestTelemetry={null} policyLoads={POLICY_LOADS} />
    );

    expect(screen.getByTestId("load-cards-empty")).toHaveTextContent(
      /Awaiting load channel telemetry/i
    );
    assertZeroControlElements(container);
  });
});

describe("MachineHealthCharts", () => {
  it("renders vibration and temperature charts with thresholds, FFT stats, and anomaly highlights", () => {
    const normalSample = makeTelemetry({
      ts: "2026-12-03T07:30:00Z",
      epoch_ms: 1796283000000,
      temperature_c: 40.0,
      vibration: {
        rms_g: 0.14,
        peak_g: 0.3,
        dominant_freq_hz: 50.0,
        sample_rate_hz: 800,
        valid: true,
      },
    });
    const faultySample = makeTelemetry({
      ts: "2026-12-03T07:30:05Z",
      epoch_ms: 1796283005000,
      temperature_c: 63.5,
      vibration: {
        rms_g: 0.72,
        peak_g: 1.45,
        dominant_freq_hz: 118.5,
        sample_rate_hz: 800,
        valid: false,
      },
      anomaly_detected: true,
      anomaly_flags: ["vibration_rms_high", "temperature_warn"],
    });

    const incident: Incident = {
      id: "inc-1",
      created_at: "2026-12-03T07:30:05Z",
      site: "lab1",
      node: "sim-01",
      source: "simulator",
      status: "open",
      diagnosis: "rotor_imbalance",
      confidence: 0.91,
      evidence_timestamps: ["2026-12-03T07:30:05Z"],
      recommended_action: "shed_load",
      target_load_id: "load_2",
      reasoning: "High vibration RMS and elevated temperature.",
      mode: "offline_fallback",
      recovery_status: "pending",
      report_markdown: "## Rotor Imbalance",
    };

    const { container } = render(
      <MachineHealthCharts
        history={[normalSample, faultySample]}
        incidents={[incident]}
        thresholds={SAMPLE_THRESHOLDS}
      />
    );

    expect(screen.getByTestId("machine-health-anomaly-strip")).toBeInTheDocument();
    expect(screen.getByTestId("vibration-invalid-badge")).toHaveTextContent(
      "Vibration Sensor Invalid (1)"
    );
    expect(screen.getByTestId("vibration-sensor-validity")).toHaveTextContent(
      "Sensor Invalid"
    );
    expect(screen.getByTestId("vibration-rms-readout")).toHaveTextContent("0.720 g");
    expect(screen.getByTestId("vibration-peak-readout")).toHaveTextContent("1.450 g");
    expect(screen.getByTestId("vibration-freq-readout")).toHaveTextContent("118.5 Hz");
    expect(screen.getByTestId("temperature-current-readout")).toHaveTextContent("63.5 °C");
    expect(screen.getByTestId("vibration-chart-area")).toBeInTheDocument();
    expect(screen.getByTestId("temperature-chart-area")).toBeInTheDocument();
    expect(screen.getByText(/Warn: 0\.450 g/i)).toBeInTheDocument();
    expect(screen.getByText(/Critical: 0\.850 g/i)).toBeInTheDocument();
    expect(screen.getByText(/Warn: 55\.0 °C/i)).toBeInTheDocument();
    expect(screen.getByText(/Critical: 75\.0 °C/i)).toBeInTheDocument();
    assertZeroControlElements(container);
  });

  it("does not render anomaly strip for clean normal telemetry", () => {
    const clean = makeTelemetry();
    const { container } = render(
      <MachineHealthCharts
        history={[clean]}
        incidents={[]}
        thresholds={SAMPLE_THRESHOLDS}
      />
    );

    expect(
      screen.queryByTestId("machine-health-anomaly-strip")
    ).not.toBeInTheDocument();
    expect(screen.getByTestId("vibration-sensor-validity")).toHaveTextContent(
      "Sensor Valid"
    );
    assertZeroControlElements(container);
  });

  it("renders explicit awaiting-telemetry state when history is empty", () => {
    const { container } = render(
      <MachineHealthCharts
        history={[]}
        incidents={[]}
        thresholds={SAMPLE_THRESHOLDS}
      />
    );

    expect(screen.getByTestId("machine-health-empty")).toHaveTextContent(
      /Awaiting machine-health telemetry/i
    );
    assertZeroControlElements(container);
  });
});
