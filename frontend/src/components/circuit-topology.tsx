"use client";

import * as React from "react";
import {
  Cpu,
  GitBranch,
  Plus,
  Power,
  ShieldAlert,
  Trash2,
  Zap,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type {
  CircuitCreateInput,
  CircuitNode,
  CircuitTopologyProps,
} from "@/lib/types";
import { formatAmps, formatVolts, formatWatts } from "@/lib/utils";

function resolveCircuits(props: CircuitTopologyProps): CircuitNode[] {
  const { topology, loads, policy, sourceState, latestTelemetry } = props;
  const loadMap = new Map(loads.map((l) => [l.id, l]));
  const teleMap = new Map(
    (latestTelemetry?.loads ?? []).map((l) => [l.id, l])
  );

  if (topology && topology.circuits.length > 0) {
    return topology.circuits.map((c) => {
      const live = teleMap.get(c.id) ?? loadMap.get(c.id);
      return {
        ...c,
        voltage_v: live?.voltage_v ?? c.voltage_v,
        current_a: live?.current_a ?? c.current_a,
        power_w: live?.power_w ?? c.power_w,
        relay_on: live?.relay_on ?? c.relay_on,
        status: live?.status ?? c.status,
      };
    });
  }

  const polLoads = policy?.loads ?? [];
  return polLoads.map((cfg) => {
    const live = teleMap.get(cfg.id) ?? loadMap.get(cfg.id);
    return {
      id: cfg.id,
      name: cfg.name,
      priority: cfg.priority,
      max_current_a: cfg.max_current_a,
      sheddable: cfg.sheddable,
      critical: cfg.critical,
      bus_branch: "Main Bus",
      gpio_pin: "",
      ina219_addr: "",
      source: sourceState?.source ?? "simulator",
      node: sourceState?.active_node ?? "sim-01",
      voltage_v: live?.voltage_v ?? 0,
      current_a: live?.current_a ?? 0,
      power_w: live?.power_w ?? 0,
      relay_on: live?.relay_on ?? false,
      status: live?.status ?? "unknown",
    };
  });
}

function circuitLineColor(circuit: CircuitNode): string {
  const st = (circuit.status || "").toLowerCase();
  if (st.includes("trip") || st.includes("fault") || st.includes("error")) {
    return "#ef4444";
  }
  if (st.includes("shed")) {
    return "#f59e0b";
  }
  if (circuit.relay_on) {
    return "#10b981";
  }
  return "#64748b";
}

export function CircuitTopology(props: CircuitTopologyProps) {
  const {
    topology,
    latestTelemetry,
    policy,
    sourceState,
    judgeMode,
    busy = false,
    onAddCircuit,
    onRemoveCircuit,
  } = props;

  const circuits = resolveCircuits(props);
  const [showForm, setShowForm] = React.useState(false);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [circuitId, setCircuitId] = React.useState("");
  const [name, setName] = React.useState("");
  const [priority, setPriority] = React.useState(String(circuits.length + 1));
  const [maxCurrentA, setMaxCurrentA] = React.useState("2.5");
  const [busBranch, setBusBranch] = React.useState("Aux Bus");
  const [gpioPin, setGpioPin] = React.useState("GPIO32");
  const [ina219Addr, setIna219Addr] = React.useState("0x46");
  const [critical, setCritical] = React.useState(false);
  const [sheddable, setSheddable] = React.useState(true);

  const busVoltage =
    latestTelemetry?.bus_voltage_v ?? topology?.bus.bus_voltage_v ?? 12.0;
  const totalPower =
    latestTelemetry?.total_power_w ?? topology?.bus.total_power_w ?? 0.0;
  const capW =
    policy?.effective_power_cap_w ??
    topology?.bus.effective_power_cap_w ??
    policy?.total_power_cap_w ??
    100.0;
  const capPct = Math.min(100, Math.max(0, capW > 0 ? (totalPower / capW) * 100 : 0));
  const activeSource = sourceState?.source ?? topology?.bus.active_source ?? "unknown";
  const activeNode = sourceState?.active_node ?? topology?.bus.active_node ?? "—";

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (judgeMode || !onAddCircuit) return;
    setFormError(null);

    const trimmedId = circuitId.trim();
    const trimmedName = name.trim();
    const parsedPriority = Number.parseInt(priority, 10);
    const parsedMaxCurrent = Number.parseFloat(maxCurrentA);

    if (!/^[a-zA-Z0-9_-]+$/.test(trimmedId)) {
      setFormError("Circuit ID must use letters, numbers, underscores, or hyphens (e.g. load_5).");
      return;
    }
    if (!trimmedName) {
      setFormError("Circuit name is required.");
      return;
    }
    if (!Number.isFinite(parsedPriority) || parsedPriority < 1 || parsedPriority > 20) {
      setFormError("Priority must be between 1 and 20.");
      return;
    }
    if (!Number.isFinite(parsedMaxCurrent) || parsedMaxCurrent <= 0 || parsedMaxCurrent > 50) {
      setFormError("Max current must be between 0.1 and 50 A.");
      return;
    }

    const input: CircuitCreateInput = {
      id: trimmedId,
      name: trimmedName,
      priority: parsedPriority,
      max_current_a: parsedMaxCurrent,
      critical,
      sheddable: critical ? false : sheddable,
      bus_branch: busBranch.trim() || "Main Bus",
      gpio_pin: gpioPin.trim(),
      ina219_addr: ina219Addr.trim(),
    };

    try {
      await onAddCircuit(input);
      setCircuitId("");
      setName("");
      setPriority(String(circuits.length + 2));
      setShowForm(false);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Failed to add circuit");
    }
  };

  return (
    <Card data-testid="circuit-topology">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <GitBranch className="h-4 w-4 text-primary" />
              Live Circuit Topology
            </CardTitle>
            <CardDescription>
              12 V DC bus wiring, relay states, per-circuit current limits, and live load distribution
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-mono">
              {circuits.length} Circuits
            </Badge>
            {!judgeMode && onAddCircuit && (
              <Button
                type="button"
                size="sm"
                variant={showForm ? "secondary" : "default"}
                disabled={busy}
                data-testid="toggle-add-circuit-btn"
                onClick={() => setShowForm((v) => !v)}
              >
                <Plus className="mr-1 h-3.5 w-3.5" />
                {showForm ? "Close Form" : "Add Circuit"}
              </Button>
            )}
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {!judgeMode && showForm && (
          <form
            onSubmit={handleSubmit}
            data-testid="add-circuit-form"
            className="space-y-3 rounded-lg border border-primary/40 bg-muted/30 p-3"
          >
            <div className="text-xs font-semibold uppercase tracking-wide text-foreground">
              Add New Circuit to Topology
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">Circuit ID</label>
                <Input
                  placeholder="load_5"
                  value={circuitId}
                  onChange={(e) => setCircuitId(e.target.value)}
                  data-testid="circuit-id-input"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">Circuit Name</label>
                <Input
                  placeholder="Coolant Pump"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  data-testid="circuit-name-input"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">Bus Branch</label>
                <Input
                  placeholder="Aux Bus"
                  value={busBranch}
                  onChange={(e) => setBusBranch(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">Priority (1 = Highest)</label>
                <Input
                  type="number"
                  min={1}
                  max={20}
                  value={priority}
                  onChange={(e) => setPriority(e.target.value)}
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">Max Current (A)</label>
                <Input
                  type="number"
                  step="0.1"
                  min={0.1}
                  max={50}
                  value={maxCurrentA}
                  onChange={(e) => setMaxCurrentA(e.target.value)}
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">Relay GPIO Pin</label>
                <Input
                  placeholder="GPIO32"
                  value={gpioPin}
                  onChange={(e) => setGpioPin(e.target.value)}
                />
              </div>
              <div className="space-y-1">
                <label className="text-xs text-muted-foreground">INA219 I2C Addr</label>
                <Input
                  placeholder="0x46"
                  value={ina219Addr}
                  onChange={(e) => setIna219Addr(e.target.value)}
                />
              </div>
              <div className="flex flex-col justify-end gap-1.5 pb-1">
                <label className="flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={critical}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setCritical(next);
                      if (next) setSheddable(false);
                    }}
                  />
                  Critical (Requires Approval)
                </label>
                <label className="flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={sheddable}
                    disabled={critical}
                    onChange={(e) => setSheddable(e.target.checked)}
                  />
                  Auto-Sheddable
                </label>
              </div>
            </div>

            {formError && (
              <p className="text-xs font-medium text-destructive">{formError}</p>
            )}

            <div className="flex justify-end gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setShowForm(false)}
              >
                Cancel
              </Button>
              <Button
                type="submit"
                size="sm"
                disabled={busy}
                data-testid="submit-add-circuit-btn"
              >
                Save Circuit to Topology
              </Button>
            </div>
          </form>
        )}

        {/* Main Bus / Controller Node */}
        <div className="rounded-xl border border-primary/40 bg-primary/5 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-primary/40 bg-primary/15 text-primary">
                <Cpu className="h-5 w-5" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm font-semibold">
                    12 V DC Main Bus · GridGuard Controller
                  </span>
                  <Badge
                    variant={activeSource === "esp32" ? "success" : "secondary"}
                    className="font-mono text-[11px]"
                  >
                    {activeSource === "esp32" ? "Live ESP32" : activeSource} ({activeNode})
                  </Badge>
                </div>
                <div className="text-xs text-muted-foreground">
                  Bus Voltage: <span className="font-mono text-foreground">{formatVolts(busVoltage)}</span> · Total Draw:{" "}
                  <span className="font-mono text-foreground">{formatWatts(totalPower)}</span> / Cap{" "}
                  <span className="font-mono text-foreground">{formatWatts(capW)}</span>
                </div>
              </div>
            </div>
            <div className="w-full max-w-[220px] space-y-1">
              <div className="flex justify-between text-[11px] font-mono text-muted-foreground">
                <span>Bus Load</span>
                <span>{capPct.toFixed(0)}%</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                <div
                  className={`h-full transition-all ${
                    totalPower > capW
                      ? "bg-destructive"
                      : capPct > 80
                        ? "bg-amber-500"
                        : "bg-emerald-500"
                  }`}
                  style={{ width: `${capPct}%` }}
                />
              </div>
            </div>
          </div>
        </div>

        {/* Visual SVG Feeder Bus Lines */}
        {circuits.length > 0 && (
          <div className="hidden w-full sm:block" aria-hidden="true">
            <svg
              viewBox={`0 0 ${Math.max(circuits.length * 200, 400)} 44`}
              className="h-11 w-full"
              preserveAspectRatio="none"
            >
              {/* Central trunk from Main Bus */}
              <line
                x1={Math.max(circuits.length * 200, 400) / 2}
                y1={0}
                x2={Math.max(circuits.length * 200, 400) / 2}
                y2={18}
                stroke="#38bdf8"
                strokeWidth="3"
              />
              {/* Horizontal distribution rail */}
              {circuits.length > 1 && (
                <line
                  x1={100}
                  y1={18}
                  x2={circuits.length * 200 - 100}
                  y2={18}
                  stroke="#38bdf8"
                  strokeWidth="2.5"
                />
              )}
              {/* Per-circuit drops */}
              {circuits.map((c, idx) => {
                const cx = circuits.length === 1 ? 200 : idx * 200 + 100;
                const color = circuitLineColor(c);
                const dashed = !c.relay_on;
                return (
                  <g key={c.id}>
                    <line
                      x1={cx}
                      y1={18}
                      x2={cx}
                      y2={44}
                      stroke={color}
                      strokeWidth="3"
                      strokeDasharray={dashed ? "5 4" : undefined}
                    />
                    <circle cx={cx} cy={18} r="4" fill={color} />
                  </g>
                );
              })}
            </svg>
          </div>
        )}

        {/* Circuit Nodes Grid */}
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {circuits.map((c) => {
            const tripped =
              c.status.includes("trip") || c.status.includes("fault");
            const shed = c.status.includes("shed");
            const currentPct = Math.min(
              100,
              c.max_current_a > 0 ? (c.current_a / c.max_current_a) * 100 : 0
            );
            return (
              <div
                key={c.id}
                data-testid={`topology-node-${c.id}`}
                className={`flex flex-col justify-between rounded-lg border p-3 ${
                  tripped
                    ? "border-destructive/70 bg-destructive/10"
                    : shed
                      ? "border-amber-500/60 bg-amber-500/10"
                      : c.relay_on
                        ? "border-emerald-500/50 bg-card"
                        : "border-border bg-muted/20"
                }`}
              >
                <div className="space-y-1.5">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="flex items-center gap-1.5 text-sm font-semibold">
                        <Zap
                          className={`h-3.5 w-3.5 ${
                            c.relay_on
                              ? "text-emerald-500"
                              : tripped
                                ? "text-destructive"
                                : "text-muted-foreground"
                          }`}
                        />
                        {c.name}
                      </div>
                      <div className="font-mono text-[11px] text-muted-foreground">
                        {c.id} · {c.bus_branch || "Main Bus"}
                      </div>
                    </div>
                    <Badge variant="outline" className="font-mono text-[10px]">
                      P{c.priority}
                    </Badge>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 pt-1">
                    <Badge
                      variant={
                        tripped
                          ? "destructive"
                          : shed
                            ? "warning"
                            : c.relay_on
                              ? "success"
                              : "outline"
                      }
                      className="gap-1 font-mono text-[10px]"
                    >
                      <Power className="h-2.5 w-2.5" />
                      {c.relay_on ? "RELAY CLOSED" : c.status.toUpperCase()}
                    </Badge>
                    {c.critical && (
                      <Badge variant="secondary" className="gap-1 text-[10px]">
                        <ShieldAlert className="h-2.5 w-2.5" />
                        Critical
                      </Badge>
                    )}
                  </div>

                  <div className="grid grid-cols-3 gap-1 pt-1 font-mono text-xs">
                    <div>
                      <div className="text-[10px] text-muted-foreground">Power</div>
                      <div className="font-semibold">{formatWatts(c.power_w)}</div>
                    </div>
                    <div>
                      <div className="text-[10px] text-muted-foreground">Current</div>
                      <div>{formatAmps(c.current_a)}</div>
                    </div>
                    <div>
                      <div className="text-[10px] text-muted-foreground">Limit</div>
                      <div>{formatAmps(c.max_current_a)}</div>
                    </div>
                  </div>

                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className={`h-full ${
                        currentPct > 95
                          ? "bg-destructive"
                          : currentPct > 75
                            ? "bg-amber-500"
                            : "bg-emerald-500"
                      }`}
                      style={{ width: `${currentPct}%` }}
                    />
                  </div>
                </div>

                <div className="mt-2.5 flex items-center justify-between border-t border-border/60 pt-2 text-[11px] text-muted-foreground">
                  <span className="font-mono">
                    {c.gpio_pin || "Relay"} {c.ina219_addr ? `· ${c.ina219_addr}` : ""}
                  </span>
                  {!judgeMode && onRemoveCircuit && circuits.length > 1 && (
                    <button
                      type="button"
                      disabled={busy}
                      title={`Remove ${c.name}`}
                      data-testid={`remove-circuit-${c.id}`}
                      onClick={() => onRemoveCircuit(c.id)}
                      className="rounded p-1 text-muted-foreground transition-colors hover:bg-destructive/15 hover:text-destructive disabled:opacity-50"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}
