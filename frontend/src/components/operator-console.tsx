"use client";

import * as React from "react";
import { Cpu, Database, Play, Radio, Server, Wifi } from "lucide-react";
import { Badge, type BadgeProps } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import type {
  OperatorConsoleProps,
  SimulatorScenario,
  StreamConnectionStatus,
} from "@/lib/types";

const SIMULATOR_SCENARIOS: Array<{ value: SimulatorScenario; label: string }> = [
  { value: "normal", label: "Normal Operation (normal)" },
  { value: "overload", label: "Overload (overload)" },
  { value: "rotor_imbalance", label: "Rotor Imbalance (rotor_imbalance)" },
  { value: "overheating", label: "Overheating (overheating)" },
  { value: "sensor_dropout", label: "Sensor Dropout (sensor_dropout)" },
  { value: "network_loss", label: "Network Loss (network_loss)" },
  {
    value: "ambiguous_escalation",
    label: "Ambiguous Escalation (ambiguous_escalation)",
  },
];

function getHealthVariant(status: string | undefined): BadgeProps["variant"] {
  switch (status) {
    case "ok":
      return "success";
    case "degraded":
      return "warning";
    case "error":
      return "destructive";
    default:
      return "outline";
  }
}

function getStreamVariant(
  status: StreamConnectionStatus
): BadgeProps["variant"] {
  switch (status) {
    case "connected":
      return "success";
    case "fallback_sse":
    case "connecting":
    case "reconnecting":
      return "warning";
    case "error":
    case "disconnected":
    default:
      return "destructive";
  }
}

function formatStreamLabel(status: StreamConnectionStatus): string {
  switch (status) {
    case "connected":
      return "Live (WebSocket)";
    case "fallback_sse":
      return "Live (SSE Fallback)";
    case "connecting":
      return "Connecting";
    case "reconnecting":
      return "Reconnecting";
    case "disconnected":
      return "Disconnected";
    case "error":
      return "Stream Error";
    default:
      return status;
  }
}

export function OperatorConsole({
  sourceState,
  health,
  streamStatus,
  streamTransport,
  judgeMode,
  busy = false,
  activeScenario,
  onSourceChange,
  onTriggerScenario,
}: OperatorConsoleProps) {
  const [selectedScenario, setSelectedScenario] =
    React.useState<SimulatorScenario>(activeScenario ?? "normal");

  React.useEffect(() => {
    if (activeScenario) {
      setSelectedScenario(activeScenario);
    }
  }, [activeScenario]);

  const activeSource = sourceState?.source ?? health?.active_source ?? null;
  const activeNode =
    sourceState?.active_node ??
    sourceState?.node ??
    health?.active_node ??
    (activeSource === "esp32"
      ? "esp32-01"
      : activeSource === "simulator"
        ? "sim-01"
        : null);
  const hasKnownSource = activeSource !== null;

  const dbConnected =
    health?.db_connected ?? health?.database_ok ?? health?.db_ok;
  const mqttConnected = health?.mqtt_connected;

  return (
    <Card data-testid="operator-console-card">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2">
              <Server className="h-4 w-4 text-primary" />
              Operator Console &amp; Telemetry Source
            </CardTitle>
            <CardDescription>
              Backend health, live stream transport, active source node, and simulator scenario controls.
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={
                activeSource === "esp32"
                  ? "default"
                  : hasKnownSource
                    ? "secondary"
                    : "outline"
              }
              data-testid="active-source-badge"
              className="gap-1.5 font-mono"
            >
              <Cpu className="h-3 w-3" />
              {hasKnownSource
                ? `${activeSource}${activeNode ? ` · ${activeNode}` : ""}`
                : "source unknown"}
            </Badge>
            {judgeMode && <Badge variant="outline">Read-Only</Badge>}
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge
            variant={getHealthVariant(health?.status)}
            data-testid="health-status-badge"
            className="gap-1 font-mono"
          >
            API: {health?.status ?? "unknown"}
          </Badge>

          <Badge
            variant={
              dbConnected === true
                ? "success"
                : dbConnected === false
                  ? "destructive"
                  : "outline"
            }
            data-testid="db-status-badge"
            className="gap-1 font-mono"
          >
            <Database className="h-3 w-3" />
            DB: {dbConnected === true ? "ok" : dbConnected === false ? "down" : "—"}
          </Badge>

          <Badge
            variant={
              mqttConnected === true
                ? "success"
                : mqttConnected === false
                  ? "destructive"
                  : "outline"
            }
            data-testid="mqtt-status-badge"
            className="gap-1 font-mono"
          >
            <Radio className="h-3 w-3" />
            MQTT:{" "}
            {mqttConnected === true
              ? "connected"
              : mqttConnected === false
                ? "offline"
                : "—"}
          </Badge>

          <Badge
            variant={getStreamVariant(streamStatus)}
            data-testid="stream-status-badge"
            className="gap-1 font-mono"
          >
            <Wifi className="h-3 w-3" />
            {formatStreamLabel(streamStatus)} ({streamTransport})
          </Badge>
        </div>

        {!judgeMode && (
          <div
            data-testid="operator-controls"
            className="grid gap-3 rounded-lg border border-border bg-muted/30 p-3 md:grid-cols-2"
          >
            <div className="space-y-1.5">
              <div className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Active Telemetry &amp; Control Source
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant={activeSource === "simulator" ? "default" : "outline"}
                  disabled={busy}
                  data-testid="source-toggle-simulator"
                  onClick={() => onSourceChange?.("simulator")}
                >
                  Simulator
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={activeSource === "esp32" ? "default" : "outline"}
                  disabled={busy}
                  data-testid="source-toggle-esp32"
                  onClick={() => onSourceChange?.("esp32")}
                >
                  Live ESP32
                </Button>
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                <span>Simulator Scenario Runner</span>
                {activeSource === "esp32" && (
                  <span className="font-normal normal-case text-amber-500">
                    Muted in Live ESP32 mode
                  </span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2 sm:flex-nowrap">
                <select
                  data-testid="scenario-select"
                  aria-label="Simulator Scenario"
                  value={selectedScenario}
                  disabled={busy || activeSource === "esp32"}
                  onChange={(e) =>
                    setSelectedScenario(e.target.value as SimulatorScenario)
                  }
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {SIMULATOR_SCENARIOS.map((sc) => (
                    <option key={sc.value} value={sc.value}>
                      {sc.label}
                    </option>
                  ))}
                </select>
                <Button
                  type="button"
                  size="sm"
                  className="shrink-0"
                  disabled={busy || activeSource === "esp32"}
                  data-testid="scenario-trigger-btn"
                  onClick={() => onTriggerScenario?.(selectedScenario)}
                >
                  <Play className="h-3.5 w-3.5" />
                  Trigger Scenario
                </Button>
              </div>
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
