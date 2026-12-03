import { describe, expect, it } from "vitest";
import {
  cn,
  formatAmps,
  formatConfidence,
  formatDiagnosisLabel,
  formatFrequency,
  formatLatency,
  formatTemperature,
  formatTimestamp,
  formatVibration,
  formatVolts,
  formatWatts,
} from "@/lib/utils";

describe("utils formatters & jsdom environment", () => {
  it("merges Tailwind class names cleanly via cn()", () => {
    expect(cn("px-2 py-1", "px-4", false && "hidden")).toBe("py-1 px-4");
  });

  it("formats electrical and sensor telemetry units with safe null/NaN handling", () => {
    expect(formatWatts(87.456)).toBe("87.5 W");
    expect(formatWatts(null)).toBe("—");
    expect(formatWatts(Number.NaN)).toBe("—");

    expect(formatAmps(2.345)).toBe("2.35 A");
    expect(formatAmps(undefined)).toBe("—");

    expect(formatVolts(12.041)).toBe("12.04 V");
    expect(formatVolts(Number.POSITIVE_INFINITY)).toBe("—");

    expect(formatTemperature(42.34)).toBe("42.3 °C");
    expect(formatTemperature(null)).toBe("—");

    expect(formatVibration(0.1426)).toBe("0.143 g");
    expect(formatVibration(undefined)).toBe("—");

    expect(formatFrequency(49.84)).toBe("49.8 Hz");
    expect(formatFrequency(null)).toBe("—");
  });

  it("formats command-to-relay latency", () => {
    expect(formatLatency(42.4)).toBe("42 ms");
    expect(formatLatency(1250)).toBe("1.25 s");
    expect(formatLatency(-5)).toBe("—");
    expect(formatLatency(null)).toBe("—");
  });

  it("formats timestamps deterministically in UTC and handles invalid dates", () => {
    expect(formatTimestamp("2026-12-03T07:15:09Z", { utc: true })).toBe(
      "07:15:09 UTC"
    );
    expect(
      formatTimestamp("2026-12-03T07:15:09Z", { utc: true, includeDate: true })
    ).toBe("2026-12-03 07:15:09 UTC");
    expect(formatTimestamp("not-a-date")).toBe("—");
    expect(formatTimestamp(null)).toBe("—");
  });

  it("formats confidence and diagnosis labels", () => {
    expect(formatConfidence(0.924)).toBe("92%");
    expect(formatConfidence(1.5)).toBe("100%");
    expect(formatConfidence(null)).toBe("—");

    expect(formatDiagnosisLabel("rotor_imbalance")).toBe("Rotor Imbalance");
    expect(formatDiagnosisLabel("uncertain, escalate")).toBe(
      "Uncertain — Escalate"
    );
    expect(formatDiagnosisLabel(null)).toBe("Unknown");
  });

  it("provides jsdom globals and ResizeObserver/matchMedia polyfills", () => {
    expect(typeof window).toBe("object");
    expect(typeof document).toBe("object");
    expect(typeof globalThis.ResizeObserver).toBe("function");
    expect(typeof window.matchMedia).toBe("function");
    expect(window.matchMedia("(min-width: 768px)").matches).toBe(false);
  });
});
