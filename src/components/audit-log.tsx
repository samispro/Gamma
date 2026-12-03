"use client";

import * as React from "react";
import { Activity, RotateCcw, ScrollText } from "lucide-react";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type {
  AuditLogProps,
  AuditQueryParams,
  AuditSeverity,
} from "@/lib/types";
import { formatLatency, formatTimestamp } from "@/lib/utils";

function getSeverityBadgeVariant(severity: AuditSeverity): BadgeProps["variant"] {
  switch (severity) {
    case "critical":
    case "error":
      return "destructive";
    case "warning":
      return "warning";
    case "info":
    default:
      return "secondary";
  }
}

const DEFAULT_SOURCES = [
  "simulator",
  "esp32",
  "system",
  "operator",
  "agent",
  "policy",
];

const SEVERITIES: Array<AuditSeverity | "all"> = [
  "all",
  "info",
  "warning",
  "critical",
  "error",
];

export function AuditLog({
  entries,
  latency,
  judgeMode,
  filters,
  onFiltersChange,
}: AuditLogProps) {
  const [localFilters, setLocalFilters] = React.useState<AuditQueryParams>(
    () => filters ?? { severity: "all" }
  );

  React.useEffect(() => {
    if (filters !== undefined) {
      setLocalFilters(filters);
    }
  }, [filters]);

  const activeFilters = filters ?? localFilters;

  const updateFilters = (patch: Partial<AuditQueryParams>) => {
    const next: AuditQueryParams = {
      ...activeFilters,
      ...patch,
    };
    setLocalFilters(next);
    onFiltersChange?.(next);
  };

  const resetFilters = () => {
    const cleared: AuditQueryParams = {
      event_type: "",
      severity: "all",
      source: "",
      search: "",
    };
    setLocalFilters(cleared);
    onFiltersChange?.(cleared);
  };

  const eventTypeOptions = React.useMemo(() => {
    const set = new Set<string>();
    for (const entry of entries) {
      if (entry.event_type) set.add(entry.event_type);
    }
    if (activeFilters.event_type) set.add(activeFilters.event_type);
    return Array.from(set).sort();
  }, [entries, activeFilters.event_type]);

  const sourceOptions = React.useMemo(() => {
    const set = new Set<string>(DEFAULT_SOURCES);
    for (const entry of entries) {
      if (entry.source) set.add(entry.source);
    }
    if (activeFilters.source) set.add(activeFilters.source);
    return Array.from(set);
  }, [entries, activeFilters.source]);

  const filteredEntries = React.useMemo(() => {
    if (judgeMode) {
      return entries;
    }

    const eventTypeFilter = activeFilters.event_type?.trim() ?? "";
    const severityFilter = activeFilters.severity ?? "all";
    const sourceFilter = activeFilters.source?.trim() ?? "";
    const searchQuery = activeFilters.search?.trim().toLowerCase() ?? "";

    return entries.filter((entry) => {
      if (eventTypeFilter && entry.event_type !== eventTypeFilter) {
        return false;
      }
      if (severityFilter !== "all" && entry.severity !== severityFilter) {
        return false;
      }
      if (sourceFilter && entry.source !== sourceFilter) {
        return false;
      }
      if (searchQuery) {
        const haystack = [
          entry.summary,
          entry.event_type,
          entry.source,
          entry.actor ?? "",
          entry.node ?? "",
          entry.cmd_id ?? "",
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(searchQuery)) {
          return false;
        }
      }
      return true;
    });
  }, [entries, judgeMode, activeFilters]);

  return (
    <Card data-testid="audit-log-card">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <ScrollText className="h-4 w-4 text-primary" />
              Audit Log &amp; Command-to-Relay Latency
            </CardTitle>
            <CardDescription>
              Immutable event trail and end-to-end command-to-relay acknowledgement latency telemetry.
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant="outline">
              {filteredEntries.length}{" "}
              {filteredEntries.length === 1 ? "entry" : "entries"}
            </Badge>
            {judgeMode && <Badge variant="secondary">Read-Only</Badge>}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div
          data-testid="latency-readout"
          className="rounded-lg border border-border bg-muted/30 p-3"
        >
          <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
            <Activity className="h-3.5 w-3.5 text-primary" />
            <span>Command-to-Relay Latency</span>
          </div>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="rounded-md border border-border/70 bg-background px-3 py-2">
              <div className="text-xs text-muted-foreground">Latest</div>
              <div
                data-testid="latency-latest"
                className="font-mono text-base font-semibold text-foreground"
              >
                {formatLatency(latency?.latest_ms)}
              </div>
            </div>
            <div className="rounded-md border border-border/70 bg-background px-3 py-2">
              <div className="text-xs text-muted-foreground">Average</div>
              <div
                data-testid="latency-avg"
                className="font-mono text-base font-semibold text-foreground"
              >
                {formatLatency(latency?.avg_ms)}
              </div>
            </div>
            <div className="rounded-md border border-border/70 bg-background px-3 py-2">
              <div className="text-xs text-muted-foreground">P95</div>
              <div
                data-testid="latency-p95"
                className="font-mono text-base font-semibold text-foreground"
              >
                {formatLatency(latency?.p95_ms)}
              </div>
            </div>
            <div className="rounded-md border border-border/70 bg-background px-3 py-2">
              <div className="text-xs text-muted-foreground">Samples</div>
              <div
                data-testid="latency-samples"
                className="font-mono text-base font-semibold text-foreground"
              >
                {latency?.sample_count ?? 0}
              </div>
            </div>
          </div>
        </div>

        {!judgeMode && (
          <div
            data-testid="audit-filter-bar"
            className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5"
          >
            <select
              data-testid="audit-event-filter"
              aria-label="Filter by event type"
              value={activeFilters.event_type ?? ""}
              onChange={(e) =>
                updateFilters({ event_type: e.target.value || undefined })
              }
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <option value="">All Event Types</option>
              {eventTypeOptions.map((ev) => (
                <option key={ev} value={ev}>
                  {ev}
                </option>
              ))}
            </select>

            <select
              data-testid="audit-severity-filter"
              aria-label="Filter by severity"
              value={activeFilters.severity ?? "all"}
              onChange={(e) =>
                updateFilters({
                  severity: e.target.value as AuditSeverity | "all",
                })
              }
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {SEVERITIES.map((sev) => (
                <option key={sev} value={sev}>
                  {sev === "all" ? "All Severities" : sev}
                </option>
              ))}
            </select>

            <select
              data-testid="audit-source-filter"
              aria-label="Filter by source"
              value={activeFilters.source ?? ""}
              onChange={(e) =>
                updateFilters({ source: e.target.value || undefined })
              }
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <option value="">All Sources</option>
              {sourceOptions.map((src) => (
                <option key={src} value={src}>
                  {src}
                </option>
              ))}
            </select>

            <Input
              data-testid="audit-search-input"
              aria-label="Search audit log"
              placeholder="Search audit entries..."
              value={activeFilters.search ?? ""}
              onChange={(e) => updateFilters({ search: e.target.value })}
            />

            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-9"
              data-testid="audit-filter-reset-btn"
              onClick={resetFilters}
            >
              <RotateCcw className="h-3.5 w-3.5" />
              Clear Filters
            </Button>
          </div>
        )}

        {filteredEntries.length === 0 ? (
          <div className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
            No audit log entries match the current view.
          </div>
        ) : (
          <Table data-testid="audit-log-table">
            <TableHeader>
              <TableRow>
                <TableHead>Timestamp</TableHead>
                <TableHead>Event Type</TableHead>
                <TableHead>Severity</TableHead>
                <TableHead>Source</TableHead>
                <TableHead>Summary</TableHead>
                <TableHead className="text-right">Latency</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filteredEntries.map((entry) => (
                <TableRow
                  key={String(entry.id)}
                  data-testid={`audit-row-${entry.id}`}
                >
                  <TableCell className="whitespace-nowrap font-mono text-xs text-muted-foreground">
                    {formatTimestamp(entry.ts, { includeDate: true })}
                  </TableCell>
                  <TableCell className="font-mono text-xs font-medium">
                    {entry.event_type}
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant={getSeverityBadgeVariant(entry.severity)}
                      className="font-mono"
                    >
                      {entry.severity}
                    </Badge>
                  </TableCell>
                  <TableCell className="font-mono text-xs">
                    {entry.source}
                  </TableCell>
                  <TableCell className="text-sm">{entry.summary}</TableCell>
                  <TableCell className="whitespace-nowrap text-right font-mono text-xs">
                    {entry.latency_ms != null ? formatLatency(entry.latency_ms) : "—"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
