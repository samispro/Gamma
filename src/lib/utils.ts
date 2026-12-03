import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

function isValidNumber(value: number | null | undefined): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function formatWatts(
  watts: number | null | undefined,
  decimals = 1
): string {
  if (!isValidNumber(watts)) return "—";
  return `${watts.toFixed(decimals)} W`;
}

export function formatAmps(
  amps: number | null | undefined,
  decimals = 2
): string {
  if (!isValidNumber(amps)) return "—";
  return `${amps.toFixed(decimals)} A`;
}

export function formatVolts(
  volts: number | null | undefined,
  decimals = 2
): string {
  if (!isValidNumber(volts)) return "—";
  return `${volts.toFixed(decimals)} V`;
}

export function formatTemperature(
  tempC: number | null | undefined,
  decimals = 1
): string {
  if (!isValidNumber(tempC)) return "—";
  return `${tempC.toFixed(decimals)} °C`;
}

export function formatVibration(
  rmsG: number | null | undefined,
  decimals = 3
): string {
  if (!isValidNumber(rmsG)) return "—";
  return `${rmsG.toFixed(decimals)} g`;
}

export function formatFrequency(
  hz: number | null | undefined,
  decimals = 1
): string {
  if (!isValidNumber(hz)) return "—";
  return `${hz.toFixed(decimals)} Hz`;
}

export function formatLatency(ms: number | null | undefined): string {
  if (!isValidNumber(ms) || ms < 0) return "—";
  if (ms >= 1000) {
    return `${(ms / 1000).toFixed(2)} s`;
  }
  return `${Math.round(ms)} ms`;
}

export interface TimestampFormatOptions {
  utc?: boolean;
  includeDate?: boolean;
}

export function formatTimestamp(
  ts: string | number | Date | null | undefined,
  options: TimestampFormatOptions = {}
): string {
  if (ts === null || ts === undefined || ts === "") return "—";

  const date = ts instanceof Date ? ts : new Date(ts);
  if (Number.isNaN(date.getTime())) return "—";

  const { utc = false, includeDate = false } = options;

  const pad = (n: number) => String(n).padStart(2, "0");

  const hours = pad(utc ? date.getUTCHours() : date.getHours());
  const minutes = pad(utc ? date.getUTCMinutes() : date.getMinutes());
  const seconds = pad(utc ? date.getUTCSeconds() : date.getSeconds());
  const timePart = `${hours}:${minutes}:${seconds}`;

  if (!includeDate) {
    return utc ? `${timePart} UTC` : timePart;
  }

  const year = utc ? date.getUTCFullYear() : date.getFullYear();
  const month = pad((utc ? date.getUTCMonth() : date.getMonth()) + 1);
  const day = pad(utc ? date.getUTCDate() : date.getDate());
  const full = `${year}-${month}-${day} ${timePart}`;

  return utc ? `${full} UTC` : full;
}

export function formatConfidence(confidence: number | null | undefined): string {
  if (!isValidNumber(confidence)) return "—";
  const clamped = Math.max(0, Math.min(1, confidence));
  return `${Math.round(clamped * 100)}%`;
}

export function formatDiagnosisLabel(
  label: string | null | undefined
): string {
  if (!label) return "Unknown";
  if (label === "uncertain, escalate") return "Uncertain — Escalate";
  return label
    .split(/[_\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1).toLowerCase())
    .join(" ");
}
