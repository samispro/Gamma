"use client";

import * as React from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceDot,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, AlertTriangle, Thermometer, Waves } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type { Incident, MachineHealthChartsProps } from "@/lib/types";
import {
  cn,
  formatDiagnosisLabel,
  formatFrequency,
  formatTemperature,
  formatTimestamp,
  formatVibration,
} from "@/lib/utils";

interface HealthChartDatum {
  ts: string;
  epoch_ms: number;
  timeLabel: string;
  rms_g: number | null;
  peak_g: number | null;
  dominant_freq_hz: number | null;
  vibration_valid: boolean;
  temperature_c: number | null;
  isAnomaly: boolean;
  isVibrationAnomaly: boolean;
  isTempAnomaly: boolean;
  anomalyReasons: string[];
  matchedIncidents: Incident[];
}

function findMatchingIncidents(
  ts: string,
  epochMs: number,
  incidents: Incident[]
): Incident[] {
  return incidents.filter((inc) => {
    if (
      Array.isArray(inc.evidence_timestamps) &&
      inc.evidence_timestamps.includes(ts)
    ) {
      return true;
    }
    const createdMs = Date.parse(inc.created_at);
    if (Number.isFinite(createdMs) && Math.abs(createdMs - epochMs) <= 2000) {
      return true;
    }
    return false;
  });
}

function VibrationTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload?: HealthChartDatum }>;
}) {
  if (!active || !payload || !payload[0]?.payload) return null;
  const d = payload[0].payload;
  return (
    <div className="rounded-lg border border-border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md">
      <div className="mb-1 font-semibold">
        {formatTimestamp(d.ts, { utc: true, includeDate: true })}
      </div>
      <div className="space-y-0.5 tabular-nums">
        <div className="flex justify-between gap-4">
          <span className="text-muted-foreground">RMS</span>
          <span className="font-semibold">{formatVibration(d.rms_g)}</span>
        </div>
        <div className="flex justify-between gap-4">
          <span className="text-muted-foreground">Peak</span>
          <span>{formatVibration(d.peak_g)}</span>
        </div>
        <div className="flex justify-between gap-4">
          <span className="text-muted-foreground">Dominant Freq</span>
          <span>{formatFrequency(d.dominant_freq_hz)}</span>
        </div>
        <div className="flex justify-between gap-4">
          <span className="text-muted-foreground">Sensor Valid</span>
          <span className={d.vibration_valid ? "text-success" : "text-destructive"}>
            {d.vibration_valid ? "Yes" : "Invalid"}
          </span>
        </div>
      </div>
      {d.anomalyReasons.length > 0 && (
        <div className="mt-1.5 border-t border-border pt-1 text-[11px] text-destructive">
          {d.anomalyReasons.join(" • ")}
        </div>
      )}
    </div>
  );
}

function TemperatureTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload?: HealthChartDatum }>;
}) {
  if (!active || !payload || !payload[0]?.payload) return null;
  const d = payload[0].payload;
  return (
    <div className="rounded-lg border border-border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md">
      <div className="mb-1 font-semibold">
        {formatTimestamp(d.ts, { utc: true, includeDate: true })}
      </div>
      <div className="flex justify-between gap-4 tabular-nums">
        <span className="text-muted-foreground">Temperature</span>
        <span className="font-semibold">
          {formatTemperature(d.temperature_c)}
        </span>
      </div>
      {d.anomalyReasons.length > 0 && (
        <div className="mt-1.5 border-t border-border pt-1 text-[11px] text-destructive">
          {d.anomalyReasons.join(" • ")}
        </div>
      )}
    </div>
  );
}

export function MachineHealthCharts({
  history,
  incidents,
  thresholds,
}: MachineHealthChartsProps) {
  const chartData = React.useMemo<HealthChartDatum[]>(() => {
    return [...history]
      .sort((a, b) => a.epoch_ms - b.epoch_ms)
      .map((point) => {
        const matched = findMatchingIncidents(
          point.ts,
          point.epoch_ms,
          incidents
        );
        const vibrationValid = point.vibration ? Boolean(point.vibration.valid) : false;
        const rmsValid =
          point.vibration && Number.isFinite(point.vibration.rms_g)
            ? point.vibration.rms_g
            : null;
        const peakValid =
          point.vibration && Number.isFinite(point.vibration.peak_g)
            ? point.vibration.peak_g
            : null;
        const freqValid =
          point.vibration && Number.isFinite(point.vibration.dominant_freq_hz)
            ? point.vibration.dominant_freq_hz
            : null;
        const tempValid =
          typeof point.temperature_c === "number" &&
          Number.isFinite(point.temperature_c)
            ? point.temperature_c
            : null;

        const flags = Array.isArray(point.anomaly_flags)
          ? point.anomaly_flags
          : [];
        const hasFlag = Boolean(point.anomaly_detected) || flags.length > 0;
        const reasons: string[] = [];

        if (!vibrationValid) {
          reasons.push("Vibration sensor invalid");
        }
        if (tempValid === null) {
          reasons.push("Temperature dropout");
        }
        for (const f of flags) {
          reasons.push(f);
        }
        if (
          point.anomaly_diagnosis &&
          point.anomaly_diagnosis !== "normal" &&
          reasons.length === 0
        ) {
          reasons.push(formatDiagnosisLabel(String(point.anomaly_diagnosis)));
        }
        for (const inc of matched) {
          reasons.push(`Incident: ${formatDiagnosisLabel(inc.diagnosis)}`);
        }

        const warnVib = thresholds?.vibration_rms_warn_g;
        const warnTemp = thresholds?.temperature_warn_c;
        const vibOverWarn =
          typeof warnVib === "number" && rmsValid !== null && rmsValid >= warnVib;
        const tempOverWarn =
          typeof warnTemp === "number" &&
          tempValid !== null &&
          tempValid >= warnTemp;

        if (vibOverWarn) {
          reasons.push("Vibration threshold exceeded");
        }
        if (tempOverWarn) {
          reasons.push("Temperature threshold exceeded");
        }

        const isVibrationAnomaly =
          !vibrationValid ||
          vibOverWarn ||
          hasFlag ||
          matched.some(
            (m) =>
              m.diagnosis === "rotor_imbalance" ||
              m.diagnosis === "sensor_dropout"
          );
        const isTempAnomaly =
          tempValid === null ||
          tempOverWarn ||
          hasFlag ||
          matched.some((m) => m.diagnosis === "overheating");
        const isAnomaly =
          hasFlag ||
          !vibrationValid ||
          tempValid === null ||
          vibOverWarn ||
          tempOverWarn ||
          matched.length > 0;

        return {
          ts: point.ts,
          epoch_ms: point.epoch_ms,
          timeLabel: formatTimestamp(point.ts, { utc: true }),
          rms_g: rmsValid,
          peak_g: peakValid,
          dominant_freq_hz: freqValid,
          vibration_valid: vibrationValid,
          temperature_c: tempValid,
          isAnomaly,
          isVibrationAnomaly,
          isTempAnomaly,
          anomalyReasons: Array.from(new Set(reasons)),
          matchedIncidents: matched,
        };
      });
  }, [history, incidents, thresholds]);

  const latestDatum =
    chartData.length > 0 ? chartData[chartData.length - 1] : null;
  const anomalyPoints = chartData.filter((d) => d.isAnomaly);
  const invalidVibrationCount = chartData.filter(
    (d) => !d.vibration_valid
  ).length;
  const uniqueFlags = Array.from(
    new Set(anomalyPoints.flatMap((d) => d.anomalyReasons))
  );

  const vibWarn = thresholds?.vibration_rms_warn_g ?? null;
  const vibCrit = thresholds?.vibration_rms_critical_g ?? null;
  const tempWarn = thresholds?.temperature_warn_c ?? null;
  const tempCrit = thresholds?.temperature_critical_c ?? null;

  const vibYMax = React.useMemo(() => {
    const maxData = chartData.reduce(
      (acc, d) => Math.max(acc, d.rms_g ?? 0),
      0
    );
    const maxThresh = Math.max(vibCrit ?? 0, vibWarn ?? 0);
    const top = Math.max(maxData, maxThresh, 0.25);
    return Number((top * 1.2).toFixed(2));
  }, [chartData, vibCrit, vibWarn]);

  const tempYDomain = React.useMemo<[number, number]>(() => {
    const temps = chartData
      .map((d) => d.temperature_c)
      .filter((t): t is number => t !== null);
    const maxData = temps.length > 0 ? Math.max(...temps) : 45;
    const minData = temps.length > 0 ? Math.min(...temps) : 20;
    const maxThresh = Math.max(tempCrit ?? 0, tempWarn ?? 0);
    const upper = Math.ceil(Math.max(maxData, maxThresh, 40) + 5);
    const lower = Math.floor(Math.max(0, Math.min(minData, 20) - 5));
    return [lower, upper];
  }, [chartData, tempCrit, tempWarn]);

  if (chartData.length === 0) {
    return (
      <Card data-testid="machine-health-empty">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Activity className="h-4 w-4 text-primary" aria-hidden="true" />
            <span>Machine Health Trends</span>
          </CardTitle>
          <CardDescription>
            MPU6050 FFT vibration RMS and DS18B20 thermal telemetry
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="flex h-[240px] flex-col items-center justify-center rounded-lg border border-dashed border-border bg-muted/20 p-6 text-center">
            <Waves
              className="mb-2 h-8 w-8 text-muted-foreground"
              aria-hidden="true"
            />
            <p className="text-sm font-medium text-foreground">
              Awaiting machine-health telemetry
            </p>
            <p className="mt-1 max-w-md text-xs text-muted-foreground">
              No vibration or temperature samples received yet. Connect a live
              source to monitor RMS vibration, dominant frequency, and thermal
              anomalies.
            </p>
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <section
      aria-label="Machine Health Trends"
      data-testid="machine-health-charts"
      className="space-y-4"
    >
      {(anomalyPoints.length > 0 || invalidVibrationCount > 0) && (
        <Alert
          variant="destructive"
          data-testid="machine-health-anomaly-strip"
        >
          <AlertTriangle className="h-4 w-4" aria-hidden="true" />
          <AlertTitle className="flex flex-wrap items-center gap-2">
            <span>
              Anomalies Detected ({anomalyPoints.length}{" "}
              {anomalyPoints.length === 1 ? "sample" : "samples"})
            </span>
            {invalidVibrationCount > 0 && (
              <Badge variant="destructive" data-testid="vibration-invalid-badge">
                Vibration Sensor Invalid ({invalidVibrationCount})
              </Badge>
            )}
          </AlertTitle>
          <AlertDescription className="mt-1 flex flex-wrap items-center gap-2">
            {uniqueFlags.length > 0 ? (
              uniqueFlags.map((flag) => (
                <Badge key={flag} variant="outline" className="border-destructive/40">
                  {flag}
                </Badge>
              ))
            ) : (
              <span>Anomalous telemetry markers highlighted on trend lines.</span>
            )}
          </AlertDescription>
        </Alert>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {/* Vibration RMS Chart */}
        <Card data-testid="vibration-chart-card">
          <CardHeader className="pb-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <CardTitle className="flex items-center gap-2 text-sm">
                  <Waves className="h-4 w-4 text-primary" aria-hidden="true" />
                  <span>Vibration RMS &amp; FFT Spectrum Summary</span>
                </CardTitle>
                <CardDescription>
                  800 Hz MPU6050 sampling with 256-sample FFT
                </CardDescription>
              </div>
              <Badge
                variant={
                  latestDatum?.vibration_valid ? "success" : "destructive"
                }
                data-testid="vibration-sensor-validity"
              >
                {latestDatum?.vibration_valid
                  ? "Sensor Valid"
                  : "Sensor Invalid"}
              </Badge>
            </div>

            <div className="mt-2 grid grid-cols-3 gap-2 pt-1">
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
                <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                  RMS
                </div>
                <div
                  className="text-sm font-bold tabular-nums text-foreground"
                  data-testid="vibration-rms-readout"
                >
                  {formatVibration(latestDatum?.rms_g)}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
                <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                  Peak
                </div>
                <div
                  className="text-sm font-bold tabular-nums text-foreground"
                  data-testid="vibration-peak-readout"
                >
                  {formatVibration(latestDatum?.peak_g)}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
                <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                  Dominant Freq
                </div>
                <div
                  className="text-sm font-bold tabular-nums text-foreground"
                  data-testid="vibration-freq-readout"
                >
                  {formatFrequency(latestDatum?.dominant_freq_hz)}
                </div>
              </div>
            </div>
          </CardHeader>

          <CardContent>
            <div className="h-[240px] w-full" data-testid="vibration-chart-area">
              <ResponsiveContainer
                width="100%"
                height={240}
                initialDimension={{ width: 520, height: 240 }}
              >
                <LineChart
                  data={chartData}
                  margin={{ top: 12, right: 16, left: 4, bottom: 8 }}
                >
                  <CartesianGrid
                    strokeDasharray="3 3"
                    stroke="hsl(var(--border))"
                    vertical={false}
                  />
                  <XAxis
                    dataKey="timeLabel"
                    tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                    stroke="hsl(var(--border))"
                    minTickGap={24}
                  />
                  <YAxis
                    domain={[0, vibYMax]}
                    tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                    stroke="hsl(var(--border))"
                    tickFormatter={(v: number) => `${v.toFixed(2)} g`}
                    width={58}
                  />
                  <Tooltip content={<VibrationTooltip />} />

                  {vibWarn !== null && (
                    <ReferenceLine
                      y={vibWarn}
                      stroke="hsl(var(--warning))"
                      strokeDasharray="5 4"
                      strokeWidth={1.5}
                      ifOverflow="extendDomain"
                      label={{
                        value: `Warn (${formatVibration(vibWarn)})`,
                        position: "insideTopRight",
                        fill: "hsl(var(--warning))",
                        fontSize: 10,
                      }}
                    />
                  )}
                  {vibCrit !== null && (
                    <ReferenceLine
                      y={vibCrit}
                      stroke="hsl(var(--destructive))"
                      strokeDasharray="4 3"
                      strokeWidth={1.75}
                      ifOverflow="extendDomain"
                      label={{
                        value: `Crit (${formatVibration(vibCrit)})`,
                        position: "insideTopRight",
                        fill: "hsl(var(--destructive))",
                        fontSize: 10,
                      }}
                    />
                  )}

                  <Line
                    type="monotone"
                    dataKey="rms_g"
                    name="Vibration RMS (g)"
                    stroke="hsl(var(--primary))"
                    strokeWidth={2}
                    connectNulls={false}
                    isAnimationActive={false}
                    dot={(dotProps) => {
                      const { cx, cy, payload, index } = dotProps as {
                        cx?: number;
                        cy?: number;
                        payload?: HealthChartDatum;
                        index?: number;
                      };
                      if (
                        typeof cx !== "number" ||
                        typeof cy !== "number" ||
                        !payload
                      ) {
                        return <g key={`vib-empty-${index ?? 0}`} />;
                      }
                      if (payload.isAnomaly || !payload.vibration_valid) {
                        return (
                          <circle
                            key={`vib-anom-${index ?? payload.epoch_ms}`}
                            cx={cx}
                            cy={cy}
                            r={5}
                            fill="hsl(var(--destructive))"
                            stroke="hsl(var(--background))"
                            strokeWidth={1.5}
                          />
                        );
                      }
                      return (
                        <circle
                          key={`vib-dot-${index ?? payload.epoch_ms}`}
                          cx={cx}
                          cy={cy}
                          r={2}
                          fill="hsl(var(--primary))"
                        />
                      );
                    }}
                    activeDot={{ r: 5 }}
                  />

                  {chartData
                    .filter((d) => d.isAnomaly && d.rms_g !== null)
                    .map((d) => (
                      <ReferenceDot
                        key={`vib-ref-${d.epoch_ms}-${d.ts}`}
                        x={d.timeLabel}
                        y={d.rms_g as number}
                        r={6}
                        fill="hsl(var(--destructive))"
                        fillOpacity={0.25}
                        stroke="hsl(var(--destructive))"
                        strokeWidth={1.5}
                        ifOverflow="extendDomain"
                      />
                    ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
            {thresholds && (
              <div className="mt-2 flex flex-wrap gap-4 text-xs text-muted-foreground">
                <span>Warn: {formatVibration(thresholds.vibration_rms_warn_g)}</span>
                <span>
                  Critical: {formatVibration(thresholds.vibration_rms_critical_g)}
                </span>
              </div>
            )}
          </CardContent>
        </Card>

        {/* Temperature Chart */}
        <Card data-testid="temperature-chart-card">
          <CardHeader className="pb-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <CardTitle className="flex items-center gap-2 text-sm">
                  <Thermometer
                    className="h-4 w-4 text-warning"
                    aria-hidden="true"
                  />
                  <span>Motor &amp; Enclosure Temperature</span>
                </CardTitle>
                <CardDescription>
                  1 Hz DS18B20 thermal telemetry against warning &amp; cutoff
                  limits
                </CardDescription>
              </div>
              <Badge
                variant={
                  latestDatum?.temperature_c === null
                    ? "destructive"
                    : tempCrit !== null &&
                      latestDatum &&
                      latestDatum.temperature_c !== null &&
                      latestDatum.temperature_c >= tempCrit
                    ? "destructive"
                    : tempWarn !== null &&
                      latestDatum &&
                      latestDatum.temperature_c !== null &&
                      latestDatum.temperature_c >= tempWarn
                    ? "warning"
                    : "secondary"
                }
                data-testid="temperature-status-badge"
              >
                {latestDatum?.temperature_c === null
                  ? "Sensor Dropout"
                  : formatTemperature(latestDatum?.temperature_c)}
              </Badge>
            </div>

            <div className="mt-2 grid grid-cols-3 gap-2 pt-1">
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
                <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                  Current Temp
                </div>
                <div
                  className={cn(
                    "text-sm font-bold tabular-nums",
                    latestDatum?.temperature_c === null
                      ? "text-destructive"
                      : "text-foreground"
                  )}
                  data-testid="temperature-current-readout"
                >
                  {formatTemperature(latestDatum?.temperature_c)}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
                <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                  Warn Limit
                </div>
                <div className="text-sm font-bold tabular-nums text-warning">
                  {formatTemperature(tempWarn)}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-1.5">
                <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                  Critical Limit
                </div>
                <div className="text-sm font-bold tabular-nums text-destructive">
                  {formatTemperature(tempCrit)}
                </div>
              </div>
            </div>
          </CardHeader>

          <CardContent>
            <div
              className="h-[240px] w-full"
              data-testid="temperature-chart-area"
            >
              <ResponsiveContainer
                width="100%"
                height={240}
                initialDimension={{ width: 520, height: 240 }}
              >
                <LineChart
                  data={chartData}
                  margin={{ top: 12, right: 16, left: 4, bottom: 8 }}
                >
                  <CartesianGrid
                    strokeDasharray="3 3"
                    stroke="hsl(var(--border))"
                    vertical={false}
                  />
                  <XAxis
                    dataKey="timeLabel"
                    tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                    stroke="hsl(var(--border))"
                    minTickGap={24}
                  />
                  <YAxis
                    domain={tempYDomain}
                    tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                    stroke="hsl(var(--border))"
                    tickFormatter={(v: number) => `${v} °C`}
                    width={54}
                  />
                  <Tooltip content={<TemperatureTooltip />} />

                  {tempWarn !== null && (
                    <ReferenceLine
                      y={tempWarn}
                      stroke="hsl(var(--warning))"
                      strokeDasharray="5 4"
                      strokeWidth={1.5}
                      ifOverflow="extendDomain"
                      label={{
                        value: `Warn (${formatTemperature(tempWarn)})`,
                        position: "insideTopRight",
                        fill: "hsl(var(--warning))",
                        fontSize: 10,
                      }}
                    />
                  )}
                  {tempCrit !== null && (
                    <ReferenceLine
                      y={tempCrit}
                      stroke="hsl(var(--destructive))"
                      strokeDasharray="4 3"
                      strokeWidth={1.75}
                      ifOverflow="extendDomain"
                      label={{
                        value: `Crit (${formatTemperature(tempCrit)})`,
                        position: "insideTopRight",
                        fill: "hsl(var(--destructive))",
                        fontSize: 10,
                      }}
                    />
                  )}

                  <Line
                    type="monotone"
                    dataKey="temperature_c"
                    name="Temperature (°C)"
                    stroke="hsl(var(--warning))"
                    strokeWidth={2}
                    connectNulls={false}
                    isAnimationActive={false}
                    dot={(dotProps) => {
                      const { cx, cy, payload, index } = dotProps as {
                        cx?: number;
                        cy?: number;
                        payload?: HealthChartDatum;
                        index?: number;
                      };
                      if (
                        typeof cx !== "number" ||
                        typeof cy !== "number" ||
                        !payload
                      ) {
                        return <g key={`temp-empty-${index ?? 0}`} />;
                      }
                      if (payload.isAnomaly) {
                        return (
                          <circle
                            key={`temp-anom-${index ?? payload.epoch_ms}`}
                            cx={cx}
                            cy={cy}
                            r={5}
                            fill="hsl(var(--destructive))"
                            stroke="hsl(var(--background))"
                            strokeWidth={1.5}
                          />
                        );
                      }
                      return (
                        <circle
                          key={`temp-dot-${index ?? payload.epoch_ms}`}
                          cx={cx}
                          cy={cy}
                          r={2}
                          fill="hsl(var(--warning))"
                        />
                      );
                    }}
                    activeDot={{ r: 5 }}
                  />

                  {chartData
                    .filter((d) => d.isAnomaly && d.temperature_c !== null)
                    .map((d) => (
                      <ReferenceDot
                        key={`temp-ref-${d.epoch_ms}-${d.ts}`}
                        x={d.timeLabel}
                        y={d.temperature_c as number}
                        r={6}
                        fill="hsl(var(--destructive))"
                        fillOpacity={0.25}
                        stroke="hsl(var(--destructive))"
                        strokeWidth={1.5}
                        ifOverflow="extendDomain"
                      />
                    ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
            {thresholds && (
              <div className="mt-2 flex flex-wrap gap-4 text-xs text-muted-foreground">
                <span>Warn: {formatTemperature(thresholds.temperature_warn_c)}</span>
                <span>
                  Critical: {formatTemperature(thresholds.temperature_critical_c)}
                </span>
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </section>
  );
}
