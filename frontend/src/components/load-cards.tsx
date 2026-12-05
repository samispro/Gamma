"use client";

import * as React from "react";
import { Cpu, Lock, Power, ShieldAlert, Zap } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type {
  LoadCardsProps,
  LoadPolicyConfig,
  LoadState,
  LoadStatus,
  LoadTelemetry,
} from "@/lib/types";
import { cn, formatAmps, formatVolts, formatWatts } from "@/lib/utils";

type EnrichedLoad = (LoadState | LoadTelemetry) & {
  resolvedMaxCurrentA?: number;
  resolvedCritical: boolean;
  resolvedSheddable: boolean;
};

function getStatusBadgeVariant(
  status: LoadStatus
): "success" | "secondary" | "warning" | "destructive" | "outline" {
  switch (status) {
    case "ok":
    case "on":
      return "success";
    case "off":
      return "secondary";
    case "shed":
    case "comm_loss_shed":
      return "warning";
    case "tripped_over_current":
    case "tripped_over_temp":
    case "sensor_error":
      return "destructive";
    default:
      return "outline";
  }
}

export function LoadCards({
  loads,
  latestTelemetry,
  policyLoads,
}: LoadCardsProps) {
  const policyById = React.useMemo(() => {
    const map = new Map<string, LoadPolicyConfig>();
    if (policyLoads) {
      for (const item of policyLoads) {
        map.set(item.id, item);
      }
    }
    return map;
  }, [policyLoads]);

  const resolvedLoads = React.useMemo<EnrichedLoad[]>(() => {
    const baseLoads: Array<LoadState | LoadTelemetry> =
      loads.length > 0 ? loads : latestTelemetry?.loads ?? [];

    return [...baseLoads]
      .sort((a, b) => a.priority - b.priority)
      .map((load) => {
        const policyMeta = policyById.get(load.id);
        const resolvedCritical =
          load.critical ?? policyMeta?.critical ?? false;
        const resolvedSheddable =
          load.sheddable ?? policyMeta?.sheddable ?? !resolvedCritical;
        const resolvedMaxCurrentA =
          typeof load.max_current_a === "number" &&
          Number.isFinite(load.max_current_a)
            ? load.max_current_a
            : policyMeta?.max_current_a;

        return {
          ...load,
          resolvedMaxCurrentA,
          resolvedCritical,
          resolvedSheddable,
        };
      });
  }, [loads, latestTelemetry, policyById]);

  const activeRelayCount = resolvedLoads.filter((l) => l.relay_on).length;

  return (
    <section
      aria-label="Electrical Load Channels"
      data-testid="load-cards-section"
      className="space-y-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold tracking-tight text-foreground">
            <Cpu className="h-4 w-4 text-primary" aria-hidden="true" />
            <span>12 V DC Load Channels</span>
          </h2>
          <p className="text-xs text-muted-foreground">
            Per-load INA219 telemetry, relay actuation state, priority tier, and
            current ceiling
          </p>
        </div>
        {resolvedLoads.length > 0 && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Badge variant="outline">
              {activeRelayCount} / {resolvedLoads.length} Relays ON
            </Badge>
          </div>
        )}
      </div>

      {latestTelemetry?.local_safety?.tripped && (
        <Alert variant="destructive" data-testid="load-cards-local-safety-alert">
          <ShieldAlert className="h-4 w-4" aria-hidden="true" />
          <AlertTitle>ESP32 Local Safety Cutoff Tripped</AlertTitle>
          <AlertDescription>
            {latestTelemetry.local_safety.reason ||
              "Autonomous hardware safety cutoff engaged."}
          </AlertDescription>
        </Alert>
      )}

      {resolvedLoads.length === 0 ? (
        <Card data-testid="load-cards-empty">
          <CardContent className="flex flex-col items-center justify-center py-10 text-center">
            <Power
              className="mb-2 h-8 w-8 text-muted-foreground"
              aria-hidden="true"
            />
            <p className="text-sm font-medium text-foreground">
              Awaiting load channel telemetry
            </p>
            <p className="mt-1 max-w-md text-xs text-muted-foreground">
              No per-load readings are available yet. Once telemetry arrives from
              the simulator or ESP32 node, each 12 V DC channel card will
              populate automatically.
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {resolvedLoads.map((load) => {
            const maxA = load.resolvedMaxCurrentA;
            const hasMaxA =
              typeof maxA === "number" && Number.isFinite(maxA) && maxA > 0;
            const currentPct = hasMaxA
              ? Math.max(0, Math.min(100, (load.current_a / maxA) * 100))
              : 0;
            const isOverCurrent = hasMaxA && load.current_a > maxA;
            const isHighCurrent =
              !isOverCurrent && hasMaxA && load.current_a >= maxA * 0.85;

            return (
              <Card
                key={load.id}
                data-testid={`load-card-${load.id}`}
                className={cn(
                  "flex flex-col justify-between transition-colors",
                  isOverCurrent && "border-destructive/70",
                  load.status === "shed" || load.status === "comm_loss_shed"
                    ? "border-warning/60"
                    : undefined
                )}
              >
                <CardHeader className="pb-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <CardTitle className="truncate text-sm">
                        {load.name}
                      </CardTitle>
                      <CardDescription className="mt-0.5 font-mono text-xs">
                        {load.id}
                      </CardDescription>
                    </div>
                    <Badge
                      variant={load.priority === 1 ? "default" : "outline"}
                      data-testid={`load-priority-${load.id}`}
                    >
                      P{load.priority}
                    </Badge>
                  </div>

                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    {load.resolvedCritical && (
                      <Badge
                        variant="destructive"
                        className="gap-1 text-[11px]"
                        data-testid={`load-criticality-${load.id}`}
                      >
                        <Lock className="h-3 w-3" aria-hidden="true" />
                        <span>Critical</span>
                      </Badge>
                    )}
                    {load.resolvedSheddable ? (
                      <Badge
                        variant="secondary"
                        className="text-[11px]"
                        data-testid={`load-sheddable-${load.id}`}
                      >
                        Sheddable
                      </Badge>
                    ) : (
                      !load.resolvedCritical && (
                        <Badge
                          variant="outline"
                          className="text-[11px]"
                          data-testid={`load-sheddable-${load.id}`}
                        >
                          Non-Sheddable
                        </Badge>
                      )
                    )}
                  </div>
                </CardHeader>

                <CardContent className="space-y-3 pt-0">
                  <div className="grid grid-cols-3 gap-2 rounded-lg border border-border bg-muted/35 p-2.5">
                    <div>
                      <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                        Power
                      </div>
                      <div
                        className="mt-0.5 flex items-center gap-1 text-sm font-bold tabular-nums text-foreground"
                        data-testid={`load-power-${load.id}`}
                      >
                        <Zap
                          className="h-3 w-3 text-primary"
                          aria-hidden="true"
                        />
                        <span>{formatWatts(load.power_w)}</span>
                      </div>
                    </div>

                    <div>
                      <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                        Voltage
                      </div>
                      <div
                        className="mt-0.5 text-sm font-semibold tabular-nums text-foreground"
                        data-testid={`load-voltage-${load.id}`}
                      >
                        {formatVolts(load.voltage_v)}
                      </div>
                    </div>

                    <div>
                      <div className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                        Current
                      </div>
                      <div
                        className={cn(
                          "mt-0.5 text-sm font-semibold tabular-nums",
                          isOverCurrent
                            ? "text-destructive"
                            : isHighCurrent
                            ? "text-warning"
                            : "text-foreground"
                        )}
                        data-testid={`load-current-${load.id}`}
                      >
                        {formatAmps(load.current_a)}
                      </div>
                    </div>
                  </div>

                  {hasMaxA && (
                    <div className="space-y-1">
                      <div className="flex items-center justify-between text-[11px] text-muted-foreground tabular-nums">
                        <span>Current Limit</span>
                        <span>
                          {formatAmps(load.current_a)} / {formatAmps(maxA)}
                        </span>
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-secondary">
                        <div
                          className={cn(
                            "h-full rounded-full transition-all",
                            isOverCurrent
                              ? "bg-destructive"
                              : isHighCurrent
                              ? "bg-warning"
                              : "bg-primary"
                          )}
                          style={{ width: `${currentPct}%` }}
                        />
                      </div>
                    </div>
                  )}

                  <div className="flex items-center justify-between gap-2 border-t border-border pt-2.5">
                    <div className="flex items-center gap-1.5">
                      <span className="text-[11px] text-muted-foreground">
                        Relay:
                      </span>
                      <Badge
                        variant={load.relay_on ? "success" : "secondary"}
                        data-testid={`load-relay-${load.id}`}
                      >
                        {load.relay_on ? "ON" : "OFF"}
                      </Badge>
                    </div>

                    <Badge
                      variant={getStatusBadgeVariant(load.status)}
                      className="font-mono text-[11px]"
                      data-testid={`load-status-${load.id}`}
                    >
                      {load.status}
                    </Badge>
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
    </section>
  );
}
