"use client";

import * as React from "react";
import { Moon, Shield, Sliders, Zap } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { PolicyViewProps } from "@/lib/types";
import {
  formatAmps,
  formatTemperature,
  formatVibration,
  formatWatts,
} from "@/lib/utils";

function formatCapWatts(watts: number | null | undefined): string {
  if (typeof watts !== "number" || !Number.isFinite(watts)) return "—";
  return Number.isInteger(watts) ? formatWatts(watts, 0) : formatWatts(watts, 1);
}

export function PolicyView({ policy }: PolicyViewProps) {
  if (!policy) {
    return (
      <Card data-testid="policy-view-card">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Shield className="h-4 w-4 text-primary" />
            Deterministic Policy Configuration
          </CardTitle>
          <CardDescription>
            Active YAML governor constraints, load priorities, quiet hours, and safety thresholds.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
            Policy configuration unavailable.
          </div>
        </CardContent>
      </Card>
    );
  }

  const quietHours = policy.quiet_hours;
  const restrictedLoads = Array.isArray(quietHours?.restricted_loads)
    ? quietHours.restricted_loads
    : [];
  const policyLoads = Array.isArray(policy.loads) ? policy.loads : [];
  const thresholds = policy.thresholds;
  const approval = policy.approval;

  const effectiveCapW =
    policy.effective_power_cap_w ??
    (quietHours?.enabled && quietHours?.active_now
      ? quietHours?.power_cap_w
      : policy.total_power_cap_w);

  return (
    <Card data-testid="policy-view-card">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <Shield className="h-4 w-4 text-primary" />
              Deterministic Policy Configuration
            </CardTitle>
            <CardDescription>
              Read-only view of the active deterministic YAML policy governing every proposed action.
            </CardDescription>
          </div>
          <Badge variant="outline" className="font-mono">
            Effective Cap: {formatCapWatts(effectiveCapW)}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <div className="rounded-lg border border-border bg-muted/30 p-3">
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <Zap className="h-3.5 w-3.5 text-primary" />
              <span>Power Caps</span>
            </div>
            <div className="mt-2 space-y-1 text-sm">
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Total Power Cap</span>
                <span
                  data-testid="policy-total-cap"
                  className="font-mono font-semibold"
                >
                  {formatCapWatts(policy.total_power_cap_w)}
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Effective Cap</span>
                <span
                  data-testid="policy-effective-cap"
                  className="font-mono font-semibold text-primary"
                >
                  {formatCapWatts(effectiveCapW)}
                </span>
              </div>
            </div>
          </div>

          <div className="rounded-lg border border-border bg-muted/30 p-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <Moon className="h-3.5 w-3.5 text-primary" />
                <span>Quiet Hours</span>
              </div>
              <Badge
                variant={quietHours?.enabled ? "success" : "secondary"}
                data-testid="policy-quiet-hours-enabled"
              >
                {quietHours?.enabled ? "Enabled" : "Disabled"}
              </Badge>
            </div>
            <div className="mt-2 space-y-1 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Window</span>
                <span className="font-mono font-medium">
                  {quietHours?.start ?? "—"}–{quietHours?.end ?? "—"} (
                  {quietHours?.timezone ?? "UTC"})
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Quiet Cap</span>
                <span className="font-mono font-medium">
                  {formatCapWatts(quietHours?.power_cap_w)}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-muted-foreground">Restricted Loads</span>
                <span
                  data-testid="policy-restricted-loads"
                  className="font-mono text-right"
                >
                  {restrictedLoads.length > 0
                    ? restrictedLoads.join(", ")
                    : "None"}
                </span>
              </div>
            </div>
          </div>

          <div className="rounded-lg border border-border bg-muted/30 p-3 sm:col-span-2 lg:col-span-1">
            <div className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <Sliders className="h-3.5 w-3.5 text-primary" />
              <span>Approval Policy</span>
            </div>
            <div className="mt-2 space-y-1 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-muted-foreground">Timeout</span>
                <span
                  data-testid="policy-approval-timeout"
                  className="font-mono font-semibold"
                >
                  {typeof approval?.timeout_seconds === "number"
                    ? `${approval.timeout_seconds}s`
                    : "—"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-muted-foreground">Safe Default Action</span>
                <span
                  data-testid="policy-safe-default"
                  className="font-mono font-semibold text-foreground"
                >
                  {approval?.safe_default_action ?? "—"}
                </span>
              </div>
            </div>
          </div>
        </div>

        <div>
          <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            Per-Load Priority &amp; Safety Matrix
          </h4>
          <Table data-testid="policy-loads-table">
            <TableHeader>
              <TableRow>
                <TableHead>Load ID</TableHead>
                <TableHead>Name</TableHead>
                <TableHead>Priority</TableHead>
                <TableHead>Max Current</TableHead>
                <TableHead>Critical</TableHead>
                <TableHead>Sheddable</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {policyLoads.length === 0 ? (
                <TableRow>
                  <TableCell
                    colSpan={6}
                    className="text-center text-xs text-muted-foreground"
                  >
                    No load policies configured.
                  </TableCell>
                </TableRow>
              ) : (
                policyLoads.map((load) => (
                  <TableRow key={load.id} data-testid={`policy-load-${load.id}`}>
                    <TableCell className="font-mono text-xs">{load.id}</TableCell>
                    <TableCell className="font-medium">{load.name}</TableCell>
                    <TableCell className="font-mono text-xs">
                      P{load.priority}
                    </TableCell>
                    <TableCell className="font-mono text-xs">
                      {formatAmps(load.max_current_a)}
                    </TableCell>
                    <TableCell>
                      <Badge variant={load.critical ? "destructive" : "outline"}>
                        {load.critical ? "critical" : "standard"}
                      </Badge>
                    </TableCell>
                    <TableCell>
                      <Badge variant={load.sheddable ? "secondary" : "outline"}>
                        {load.sheddable ? "sheddable" : "protected"}
                      </Badge>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>

        <div>
          <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            Anomaly &amp; Telemetry Thresholds
          </h4>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-md border border-border bg-background/60 p-2.5 text-xs">
              <div className="text-muted-foreground">Temp Warn</div>
              <div className="mt-0.5 font-mono font-semibold">
                {formatTemperature(thresholds?.temperature_warn_c)}
              </div>
            </div>
            <div className="rounded-md border border-border bg-background/60 p-2.5 text-xs">
              <div className="text-muted-foreground">Temp Critical</div>
              <div className="mt-0.5 font-mono font-semibold text-destructive">
                {formatTemperature(thresholds?.temperature_critical_c)}
              </div>
            </div>
            <div className="rounded-md border border-border bg-background/60 p-2.5 text-xs">
              <div className="text-muted-foreground">Vib Warn</div>
              <div className="mt-0.5 font-mono font-semibold">
                {formatVibration(thresholds?.vibration_rms_warn_g)}
              </div>
            </div>
            <div className="rounded-md border border-border bg-background/60 p-2.5 text-xs">
              <div className="text-muted-foreground">Vib Critical</div>
              <div className="mt-0.5 font-mono font-semibold text-destructive">
                {formatVibration(thresholds?.vibration_rms_critical_g)}
              </div>
            </div>
            <div className="rounded-md border border-border bg-background/60 p-2.5 text-xs">
              <div className="text-muted-foreground">Sensor Dropout</div>
              <div className="mt-0.5 font-mono font-semibold">
                {typeof thresholds?.sensor_dropout_timeout_s === "number"
                  ? `${thresholds.sensor_dropout_timeout_s}s`
                  : "—"}
              </div>
            </div>
            <div className="rounded-md border border-border bg-background/60 p-2.5 text-xs">
              <div className="text-muted-foreground">Network Loss</div>
              <div className="mt-0.5 font-mono font-semibold">
                {typeof thresholds?.network_loss_timeout_s === "number"
                  ? `${thresholds.network_loss_timeout_s}s`
                  : "—"}
              </div>
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
