"use client";

import * as React from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, Moon, ShieldAlert, Zap } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type { PowerCapChartProps, TelemetryPayload } from "@/lib/types";
import { cn, formatTimestamp, formatVolts, formatWatts } from "@/lib/utils";

interface PowerChartDatum {
  ts: string;
  epoch_ms: number;
  timeLabel: string;
  total_power_w: number | null;
  bus_voltage_v: number;
  anomaly_detected: boolean;
  source: TelemetryPayload["source"];
  node: string;
}

interface TooltipPayloadEntry {
  payload?: PowerChartDatum;
}

function PowerChartTooltip({
  active,
  payload,
  effectiveCapW,
}: {
  active?: boolean;
  payload?: TooltipPayloadEntry[];
  effectiveCapW: number | null;
}) {
  if (!active || !payload || payload.length === 0 || !payload[0]?.payload) {
    return null;
  }

  const point = payload[0].payload;
  const hasPower =
    typeof point.total_power_w === "number" &&
    Number.isFinite(point.total_power_w);
  const headroom =
    effectiveCapW !== null && hasPower
      ? effectiveCapW - (point.total_power_w as number)
      : null;

  return (
    <div className="rounded-lg border border-border bg-popover px-3 py-2 text-xs text-popover-foreground shadow-md">
      <div className="mb-1 font-semibold">
        {formatTimestamp(point.ts, { utc: true, includeDate: true })}
      </div>
      <div className="space-y-0.5 tabular-nums">
        <div className="flex items-center justify-between gap-4">
          <span className="text-muted-foreground">Total Power</span>
          <span className="font-semibold">{formatWatts(point.total_power_w)}</span>
        </div>
        <div className="flex items-center justify-between gap-4">
          <span className="text-muted-foreground">Bus Voltage</span>
          <span>{formatVolts(point.bus_voltage_v)}</span>
        </div>
        {effectiveCapW !== null && (
          <div className="flex items-center justify-between gap-4">
            <span className="text-muted-foreground">Effective Cap</span>
            <span>{formatWatts(effectiveCapW)}</span>
          </div>
        )}
        {headroom !== null && (
          <div className="flex items-center justify-between gap-4">
            <span className="text-muted-foreground">Headroom</span>
            <span
              className={cn(
                "font-medium",
                headroom < 0 ? "text-destructive" : "text-success"
              )}
            >
              {headroom >= 0
                ? `+${formatWatts(headroom)}`
                : `${formatWatts(headroom)}`}
            </span>
          </div>
        )}
        <div className="flex items-center justify-between gap-4">
          <span className="text-muted-foreground">Node</span>
          <span>
            {point.node} ({point.source})
          </span>
        </div>
      </div>
    </div>
  );
}

export function PowerCapChart({ history, policy, latest }: PowerCapChartProps) {
  const sortedRaw = React.useMemo(() => {
    const raw =
      history.length > 0 ? history : latest !== null ? [latest] : [];
    return [...raw].sort((a, b) => a.epoch_ms - b.epoch_ms);
  }, [history, latest]);

  const sourcePoints = React.useMemo(() => {
    return sortedRaw.map<PowerChartDatum>((point) => ({
      ts: point.ts,
      epoch_ms: point.epoch_ms,
      timeLabel: formatTimestamp(point.ts, { utc: true }),
      total_power_w:
        typeof point.total_power_w === "number" &&
        Number.isFinite(point.total_power_w)
          ? point.total_power_w
          : null,
      bus_voltage_v: point.bus_voltage_v,
      anomaly_detected: Boolean(point.anomaly_detected),
      source: point.source,
      node: point.node,
    }));
  }, [sortedRaw]);

  const quietHoursActive = Boolean(
    policy?.quiet_hours?.active_now ?? latest?.quiet_hours_active
  );
  const quietHoursEnabled = Boolean(policy?.quiet_hours?.enabled);
  const policyCapW =
    policy && Number.isFinite(policy.total_power_cap_w)
      ? policy.total_power_cap_w
      : null;
  const quietCapW =
    policy?.quiet_hours && Number.isFinite(policy.quiet_hours.power_cap_w)
      ? policy.quiet_hours.power_cap_w
      : null;

  const effectiveCapW =
    policy?.effective_power_cap_w ??
    (quietHoursActive && quietCapW !== null ? quietCapW : policyCapW) ??
    (latest && Number.isFinite(latest.power_cap_w)
      ? (latest.power_cap_w as number)
      : null);

  const latestPoint =
    latest ??
    (sortedRaw.length > 0 ? sortedRaw[sortedRaw.length - 1] : null);
  const currentPowerW =
    latestPoint &&
    typeof latestPoint.total_power_w === "number" &&
    Number.isFinite(latestPoint.total_power_w)
      ? latestPoint.total_power_w
      : null;

  const headroomW =
    effectiveCapW !== null && currentPowerW !== null
      ? effectiveCapW - currentPowerW
      : null;
  const utilizationPct =
    effectiveCapW !== null && effectiveCapW > 0 && currentPowerW !== null
      ? (currentPowerW / effectiveCapW) * 100
      : null;
  const isOverCap = headroomW !== null && headroomW < 0;
  const isNearCap =
    !isOverCap && utilizationPct !== null && utilizationPct >= 85;

  const yMax = React.useMemo(() => {
    const maxSeries = sourcePoints.reduce(
      (acc, p) => Math.max(acc, p.total_power_w ?? 0),
      0
    );
    const maxCap = Math.max(
      policyCapW ?? 0,
      quietHoursActive ? quietCapW ?? 0 : 0,
      effectiveCapW ?? 0
    );
    const peak = Math.max(maxSeries, maxCap, 20);
    return Math.ceil((peak * 1.15) / 10) * 10;
  }, [sourcePoints, policyCapW, quietHoursActive, quietCapW, effectiveCapW]);

  return (
    <Card data-testid="power-cap-chart-card">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <CardTitle className="flex items-center gap-2">
              <Zap className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>Total Power vs. Policy Cap</span>
            </CardTitle>
            <CardDescription>
              Live aggregate 12 V DC bus draw against deterministic power ceiling
            </CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={quietHoursActive ? "warning" : "secondary"}
              data-testid="quiet-hours-indicator"
              className="gap-1.5"
            >
              <Moon className="h-3 w-3" aria-hidden="true" />
              <span>
                {quietHoursActive
                  ? "Quiet Hours: Active"
                  : quietHoursEnabled
                  ? "Quiet Hours: Inactive"
                  : "Quiet Hours: Disabled"}
              </span>
            </Badge>

            {latestPoint?.local_safety?.tripped && (
              <Badge variant="destructive" className="gap-1">
                <ShieldAlert className="h-3 w-3" aria-hidden="true" />
                <span>Local Safety Tripped</span>
              </Badge>
            )}
          </div>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-3 pt-1 sm:grid-cols-4">
          <div className="rounded-lg border border-border bg-muted/40 px-3 py-2">
            <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Current Power
            </div>
            <div
              className={cn(
                "mt-0.5 text-lg font-bold tabular-nums",
                isOverCap ? "text-destructive" : "text-foreground"
              )}
              data-testid="current-power-readout"
            >
              {formatWatts(currentPowerW)}
            </div>
          </div>

          <div className="rounded-lg border border-border bg-muted/40 px-3 py-2">
            <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              {quietHoursActive ? "Effective Quiet Cap" : "Policy Cap"}
            </div>
            <div
              className="mt-0.5 text-lg font-bold tabular-nums text-foreground"
              data-testid="effective-cap-readout"
            >
              {formatWatts(effectiveCapW)}
            </div>
          </div>

          <div className="rounded-lg border border-border bg-muted/40 px-3 py-2">
            <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Cap Headroom
            </div>
            <div
              className={cn(
                "mt-0.5 text-lg font-bold tabular-nums",
                headroomW === null
                  ? "text-muted-foreground"
                  : isOverCap
                  ? "text-destructive"
                  : isNearCap
                  ? "text-warning"
                  : "text-success"
              )}
              data-testid="power-headroom-readout"
            >
              {headroomW === null
                ? "—"
                : headroomW >= 0
                ? `+${formatWatts(headroomW)}`
                : `${formatWatts(headroomW)}`}
            </div>
          </div>

          <div className="rounded-lg border border-border bg-muted/40 px-3 py-2">
            <div className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Utilization
            </div>
            <div
              className={cn(
                "mt-0.5 text-lg font-bold tabular-nums",
                utilizationPct === null
                  ? "text-muted-foreground"
                  : isOverCap
                  ? "text-destructive"
                  : isNearCap
                  ? "text-warning"
                  : "text-foreground"
              )}
              data-testid="power-utilization-readout"
            >
              {utilizationPct !== null ? `${utilizationPct.toFixed(1)}%` : "—"}
            </div>
          </div>
        </div>
      </CardHeader>

      <CardContent>
        {sourcePoints.length === 0 ? (
          <div
            data-testid="power-cap-empty"
            className="flex h-[280px] flex-col items-center justify-center rounded-lg border border-dashed border-border bg-muted/20 p-6 text-center"
          >
            <Activity
              className="mb-2 h-8 w-8 text-muted-foreground"
              aria-hidden="true"
            />
            <p className="text-sm font-medium text-foreground">
              Awaiting live power telemetry
            </p>
            <p className="mt-1 max-w-md text-xs text-muted-foreground">
              No telemetry samples have arrived yet. Start the simulator or
              connect the ESP32 node to plot live bus draw against the{" "}
              {policyCapW !== null ? formatWatts(policyCapW) : "policy"} cap.
            </p>
          </div>
        ) : (
          <div className="space-y-2">
            <div className="h-[280px] w-full" data-testid="power-cap-chart-area">
              <ResponsiveContainer
                width="100%"
                height={280}
                initialDimension={{ width: 640, height: 280 }}
              >
                <AreaChart
                  data={sourcePoints}
                  margin={{ top: 14, right: 20, left: 4, bottom: 8 }}
                >
                  <defs>
                    <linearGradient id="powerAreaGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop
                        offset="5%"
                        stopColor="hsl(var(--primary))"
                        stopOpacity={0.35}
                      />
                      <stop
                        offset="95%"
                        stopColor="hsl(var(--primary))"
                        stopOpacity={0.03}
                      />
                    </linearGradient>
                  </defs>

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
                    domain={[0, yMax]}
                    tick={{ fontSize: 11, fill: "hsl(var(--muted-foreground))" }}
                    stroke="hsl(var(--border))"
                    tickFormatter={(v: number) => `${v} W`}
                    width={56}
                  />
                  <Tooltip
                    content={<PowerChartTooltip effectiveCapW={effectiveCapW} />}
                  />

                  <Area
                    type="monotone"
                    dataKey="total_power_w"
                    name="Total Power (W)"
                    stroke="hsl(var(--primary))"
                    strokeWidth={2.2}
                    fill="url(#powerAreaGrad)"
                    isAnimationActive={false}
                    dot={(dotProps) => {
                      const { cx, cy, payload, index } = dotProps as {
                        cx?: number;
                        cy?: number;
                        payload?: PowerChartDatum;
                        index?: number;
                      };
                      if (
                        typeof cx !== "number" ||
                        typeof cy !== "number" ||
                        !payload ||
                        payload.total_power_w === null
                      ) {
                        return <g key={`dot-empty-${index ?? 0}`} />;
                      }
                      const overCap =
                        effectiveCapW !== null &&
                        payload.total_power_w > effectiveCapW;
                      if (overCap || payload.anomaly_detected) {
                        return (
                          <circle
                            key={`dot-alert-${index ?? payload.epoch_ms}`}
                            cx={cx}
                            cy={cy}
                            r={4.5}
                            fill="hsl(var(--destructive))"
                            stroke="hsl(var(--background))"
                            strokeWidth={1.5}
                          />
                        );
                      }
                      return (
                        <circle
                          key={`dot-${index ?? payload.epoch_ms}`}
                          cx={cx}
                          cy={cy}
                          r={2}
                          fill="hsl(var(--primary))"
                        />
                      );
                    }}
                    activeDot={{ r: 5 }}
                  />

                  {policyCapW !== null && (
                    <ReferenceLine
                      y={policyCapW}
                      stroke="hsl(var(--warning))"
                      strokeDasharray="6 4"
                      strokeWidth={2}
                      ifOverflow="extendDomain"
                      label={{
                        value: `Policy Cap (${formatWatts(policyCapW)})`,
                        position: "insideTopRight",
                        fill: "hsl(var(--warning))",
                        fontSize: 11,
                      }}
                    />
                  )}

                  {quietHoursActive &&
                    (quietCapW !== null || effectiveCapW !== null) && (
                      <ReferenceLine
                        y={(quietCapW ?? effectiveCapW) as number}
                        stroke="hsl(var(--destructive))"
                        strokeDasharray="4 3"
                        strokeWidth={2}
                        ifOverflow="extendDomain"
                        label={{
                          value: `Quiet Hours Cap (${formatWatts(
                            quietCapW ?? effectiveCapW
                          )})`,
                          position: "insideBottomRight",
                          fill: "hsl(var(--destructive))",
                          fontSize: 11,
                        }}
                      />
                    )}

                  {policyCapW === null &&
                    !quietHoursActive &&
                    effectiveCapW !== null && (
                      <ReferenceLine
                        y={effectiveCapW}
                        stroke="hsl(var(--warning))"
                        strokeDasharray="6 4"
                        strokeWidth={2}
                        ifOverflow="extendDomain"
                        label={{
                          value: `Power Cap (${formatWatts(effectiveCapW)})`,
                          position: "insideTopRight",
                          fill: "hsl(var(--warning))",
                          fontSize: 11,
                        }}
                      />
                    )}
                </AreaChart>
              </ResponsiveContainer>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
              <div className="flex flex-wrap items-center gap-4">
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-primary" />
                  Total Power ({sourcePoints.length} samples)
                </span>
                {policyCapW !== null && (
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-0.5 w-4 border-t-2 border-dashed border-warning" />
                    Policy Cap: {formatWatts(policyCapW)}
                  </span>
                )}
                {quietHoursActive && (quietCapW !== null || effectiveCapW !== null) && (
                  <span className="inline-flex items-center gap-1.5 text-destructive">
                    <span className="h-0.5 w-4 border-t-2 border-dashed border-destructive" />
                    Quiet Hours Cap: {formatWatts(quietCapW ?? effectiveCapW)}
                  </span>
                )}
              </div>
              {policy?.quiet_hours && (
                <span>
                  Window: {policy.quiet_hours.start}–{policy.quiet_hours.end}{" "}
                  {policy.quiet_hours.timezone}
                </span>
              )}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
