"use client";

import * as React from "react";
import { animate } from "animejs";
import {
  Check,
  Code2,
  Copy,
  Download,
  GitBranch,
  Layers,
  Pencil,
  Plus,
  Power,
  ShieldAlert,
  Trash2,
  X,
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

type ExportFormat = "esp32" | "python" | "json";

interface BranchItem {
  id: string;
  name: string;
  parent_id: string;
  max_power_w: number;
  color: string;
}

interface ExportPayload {
  format: ExportFormat;
  filename: string;
  mime_type: string;
  content: string;
  circuit_count: number;
  branch_count: number;
  generated_at: string;
}

interface ExtendedCircuitNode extends CircuitNode {
  branch_id?: string;
  parent_id?: string;
}

interface ExtendedCircuitCreateInput extends CircuitCreateInput {
  branch_id?: string;
  parent_id?: string;
}

type ExtendedCircuitUpdateInput = Partial<Omit<ExtendedCircuitCreateInput, "id">>;

type TopologyStudioProps = CircuitTopologyProps & {
  onUpdateCircuit?: (
    loadId: string,
    input: ExtendedCircuitUpdateInput
  ) => Promise<void> | void;
  onAddBranch?: (input: BranchItem) => Promise<void> | void;
  onRemoveBranch?: (branchId: string) => Promise<void> | void;
  onExportTopology?: (
    format: ExportFormat
  ) => Promise<ExportPayload> | ExportPayload;
};

const BRANCH_COLOR_PRESETS = [
  { label: "Electric Yellow", value: "#FACC15" },
  { label: "Crisp White", value: "#FFFFFF" },
  { label: "Amber Gold", value: "#F59E0B" },
  { label: "Steel Silver", value: "#A3A3A3" },
];

function slugifyBranch(name: string): string {
  const slug = name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return slug ? `branch_${slug}` : "main_bus";
}

function resolveCircuits(props: TopologyStudioProps): ExtendedCircuitNode[] {
  const { topology, loads, policy, sourceState, latestTelemetry } = props;
  const loadMap = new Map(loads.map((l) => [l.id, l]));
  const teleMap = new Map(
    (latestTelemetry?.loads ?? []).map((l) => [l.id, l])
  );

  if (topology && topology.circuits.length > 0) {
    return topology.circuits.map((c) => {
      const ext = c as ExtendedCircuitNode;
      const live = teleMap.get(c.id) ?? loadMap.get(c.id);
      return {
        ...ext,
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
      branch_id: "main_bus",
      parent_id: "main_bus",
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

function resolveBranches(
  topology: CircuitTopologyProps["topology"],
  circuits: ExtendedCircuitNode[]
): BranchItem[] {
  const rawBranches = (topology as { branches?: BranchItem[] } | null)?.branches;
  if (rawBranches && rawBranches.length > 0) {
    return rawBranches;
  }

  const derived = new Map<string, BranchItem>();
  for (const c of circuits) {
    const label = (c.bus_branch || "").trim();
    if (!label || label.toLowerCase() === "main bus" || label.toLowerCase() === "main_bus") {
      continue;
    }
    const id = c.branch_id && c.branch_id !== "main_bus" ? c.branch_id : slugifyBranch(label);
    if (!derived.has(id)) {
      derived.set(id, {
        id,
        name: label,
        parent_id: "main_bus",
        max_power_w: 60,
        color: "#FACC15",
      });
    }
  }
  return Array.from(derived.values());
}

function resolveCircuitParentId(
  circuit: ExtendedCircuitNode,
  branches: BranchItem[]
): string {
  const branchIds = new Set(branches.map((b) => b.id));
  if (circuit.branch_id && branchIds.has(circuit.branch_id)) {
    return circuit.branch_id;
  }
  if (circuit.parent_id && branchIds.has(circuit.parent_id)) {
    return circuit.parent_id;
  }
  const label = (circuit.bus_branch || "").trim().toLowerCase();
  if (label && label !== "main bus" && label !== "main_bus") {
    const byName = branches.find((b) => b.name.toLowerCase() === label);
    if (byName) return byName.id;
  }
  return "main_bus";
}

function isTripped(status: string): boolean {
  const s = (status || "").toLowerCase();
  return s.includes("trip") || s.includes("fault") || s.includes("error");
}

function isShed(status: string): boolean {
  return (status || "").toLowerCase().includes("shed");
}

function circuitTraceColor(circuit: ExtendedCircuitNode, highlighted: boolean): string {
  if (isTripped(circuit.status)) return "#EF4444";
  if (highlighted) return "#FFE600";
  if (isShed(circuit.status)) return "#52525B";
  if (circuit.relay_on) return "#FACC15";
  return "#3F3F46";
}

function buildFallbackExport(
  format: ExportFormat,
  circuits: ExtendedCircuitNode[],
  branches: BranchItem[],
  capW: number
): ExportPayload {
  const generatedAt = new Date().toISOString();
  if (format === "json") {
    return {
      format: "json",
      filename: "gridguard_topology.json",
      mime_type: "application/json",
      content: JSON.stringify(
        {
          generated_at: generatedAt,
          bus: { id: "main_bus", voltage_v: 12.0, power_cap_w: capW },
          branches,
          circuits: circuits.map((c) => ({
            id: c.id,
            name: c.name,
            priority: c.priority,
            max_current_a: c.max_current_a,
            critical: c.critical,
            sheddable: c.sheddable,
            bus_branch: c.bus_branch,
            branch_id: c.branch_id ?? resolveCircuitParentId(c, branches),
            gpio_pin: c.gpio_pin,
            ina219_addr: c.ina219_addr,
          })),
        },
        null,
        2
      ),
      circuit_count: circuits.length,
      branch_count: branches.length,
      generated_at: generatedAt,
    };
  }

  if (format === "esp32") {
    const branchRows = branches
      .map(
        (b) =>
          `  {"${b.id}", "${b.name}", "${b.parent_id}", ${b.max_power_w.toFixed(1)}f},`
      )
      .join("\n");
    const circuitRows = circuits
      .map((c) => {
        const pinNum = Number.parseInt((c.gpio_pin || "").replace(/[^0-9]/g, ""), 10);
        const gpioVal = Number.isFinite(pinNum) ? pinNum : 0;
        const addrStr = c.ina219_addr && c.ina219_addr.startsWith("0x") ? c.ina219_addr : "0x40";
        const parentId = resolveCircuitParentId(c, branches);
        return `  {"${c.id}", "${c.name}", "${parentId}", ${c.priority}, ${c.max_current_a.toFixed(2)}f, ${gpioVal}, ${addrStr}, ${c.critical ? "true" : "false"}, ${c.sheddable ? "true" : "false"}},`;
      })
      .join("\n");

    const content = `// Auto-generated GridGuard ESP32 Topology Header
// Generated: ${generatedAt}
#pragma once
#include <Arduino.h>

struct GridGuardBranch {
  const char* id;
  const char* name;
  const char* parent_id;
  float max_power_w;
};

struct GridGuardCircuit {
  const char* id;
  const char* name;
  const char* branch_id;
  uint8_t priority;
  float max_current_a;
  uint8_t relay_gpio;
  uint8_t ina219_addr;
  bool critical;
  bool sheddable;
};

constexpr float GRIDGUARD_POWER_CAP_W = ${capW.toFixed(1)}f;
constexpr size_t GRIDGUARD_BRANCH_COUNT = ${branches.length};
constexpr size_t GRIDGUARD_CIRCUIT_COUNT = ${circuits.length};

static const GridGuardBranch GRIDGUARD_BRANCHES[] = {
${branchRows || '  {"main_bus", "Main Bus", "root", 100.0f},'}
};

static const GridGuardCircuit GRIDGUARD_CIRCUITS[] = {
${circuitRows}
};
`;
    return {
      format: "esp32",
      filename: "gridguard_topology.h",
      mime_type: "text/x-c",
      content,
      circuit_count: circuits.length,
      branch_count: branches.length,
      generated_at: generatedAt,
    };
  }

  const pyBranches = branches
    .map(
      (b) =>
        `    {"id": ${JSON.stringify(b.id)}, "name": ${JSON.stringify(b.name)}, "parent_id": ${JSON.stringify(b.parent_id)}, "max_power_w": ${b.max_power_w}, "color": ${JSON.stringify(b.color)}},`
    )
    .join("\n");
  const pyCircuits = circuits
    .map((c) => {
      const parentId = resolveCircuitParentId(c, branches);
      return `    {"id": ${JSON.stringify(c.id)}, "name": ${JSON.stringify(c.name)}, "branch_id": ${JSON.stringify(parentId)}, "bus_branch": ${JSON.stringify(c.bus_branch || "Main Bus")}, "priority": ${c.priority}, "max_current_a": ${c.max_current_a}, "critical": ${c.critical ? "True" : "False"}, "sheddable": ${c.sheddable ? "True" : "False"}, "gpio_pin": ${JSON.stringify(c.gpio_pin)}, "ina219_addr": ${JSON.stringify(c.ina219_addr)}},`;
    })
    .join("\n");

  const pyContent = `"""Auto-generated GridGuard Server Topology Definition.
Generated: ${generatedAt}
"""

BUS_POWER_CAP_W = ${capW}

BRANCHES = [
${pyBranches}
]

CIRCUITS = [
${pyCircuits}
]


def get_topology_spec() -> dict:
    return {
        "bus_power_cap_w": BUS_POWER_CAP_W,
        "branches": BRANCHES,
        "circuits": CIRCUITS,
    }
`;

  return {
    format: "python",
    filename: "gridguard_topology.py",
    mime_type: "text/x-python",
    content: pyContent,
    circuit_count: circuits.length,
    branch_count: branches.length,
    generated_at: generatedAt,
  };
}

export function CircuitTopology(props: TopologyStudioProps) {
  const {
    topology,
    latestTelemetry,
    policy,
    sourceState,
    judgeMode,
    busy = false,
    onAddCircuit,
    onUpdateCircuit,
    onRemoveCircuit,
    onAddBranch,
    onRemoveBranch,
    onExportTopology,
  } = props;

  const circuits = React.useMemo(() => resolveCircuits(props), [props]);
  const branches = React.useMemo(
    () => resolveBranches(topology, circuits),
    [topology, circuits]
  );

  const svgRef = React.useRef<SVGSVGElement | null>(null);

  // Interactive path selection
  const [selectedCircuitId, setSelectedCircuitId] = React.useState<string | null>(null);
  const [selectedBranchId, setSelectedBranchId] = React.useState<string | null>(null);

  // Add Circuit form state
  const [showAddCircuit, setShowAddCircuit] = React.useState(false);
  const [circuitFormError, setCircuitFormError] = React.useState<string | null>(null);
  const [circuitId, setCircuitId] = React.useState("");
  const [name, setName] = React.useState("");
  const [priority, setPriority] = React.useState(String(circuits.length + 1));
  const [maxCurrentA, setMaxCurrentA] = React.useState("2.5");
  const [parentBranchId, setParentBranchId] = React.useState<string>("main_bus");
  const [gpioPin, setGpioPin] = React.useState("GPIO32");
  const [ina219Addr, setIna219Addr] = React.useState("0x46");
  const [critical, setCritical] = React.useState(false);
  const [sheddable, setSheddable] = React.useState(true);

  // Add Branch form state
  const [showAddBranch, setShowAddBranch] = React.useState(false);
  const [branchFormError, setBranchFormError] = React.useState<string | null>(null);
  const [branchId, setBranchId] = React.useState("");
  const [branchName, setBranchName] = React.useState("");
  const [branchParent, setBranchParent] = React.useState("main_bus");
  const [branchMaxPower, setBranchMaxPower] = React.useState("45");
  const [branchColor, setBranchColor] = React.useState("#FACC15");

  // Edit / Reroute Circuit state
  const [editingCircuitId, setEditingCircuitId] = React.useState<string | null>(null);
  const [editName, setEditName] = React.useState("");
  const [editParentId, setEditParentId] = React.useState("main_bus");
  const [editPriority, setEditPriority] = React.useState("1");
  const [editMaxCurrent, setEditMaxCurrent] = React.useState("2.5");
  const [editGpio, setEditGpio] = React.useState("");
  const [editIna, setEditIna] = React.useState("");
  const [editCritical, setEditCritical] = React.useState(false);
  const [editSheddable, setEditSheddable] = React.useState(true);
  const [editError, setEditError] = React.useState<string | null>(null);

  // Codegen / Export Topology state
  const [showExportPanel, setShowExportPanel] = React.useState(false);
  const [exportFormat, setExportFormat] = React.useState<ExportFormat>("esp32");
  const [exportData, setExportData] = React.useState<ExportPayload | null>(null);
  const [exportLoading, setExportLoading] = React.useState(false);
  const [copied, setCopied] = React.useState(false);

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

  // Map circuits to their resolved parent branch ID
  const circuitParentMap = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const c of circuits) {
      map.set(c.id, resolveCircuitParentId(c, branches));
    }
    return map;
  }, [circuits, branches]);

  // Compute branch live stats
  const branchStats = React.useMemo(() => {
    const stats = new Map<
      string,
      { powerW: number; childCount: number; activeCount: number; faultedCount: number }
    >();
    for (const b of branches) {
      stats.set(b.id, { powerW: 0, childCount: 0, activeCount: 0, faultedCount: 0 });
    }
    for (const c of circuits) {
      const pid = circuitParentMap.get(c.id) ?? "main_bus";
      const s = stats.get(pid);
      if (s) {
        s.childCount += 1;
        s.powerW += c.power_w || 0;
        if (c.relay_on) s.activeCount += 1;
        if (isTripped(c.status)) s.faultedCount += 1;
      }
    }
    return stats;
  }, [branches, circuits, circuitParentMap]);

  // Determine which nodes/edges are highlighted by selection
  const highlightedBranchIds = React.useMemo(() => {
    const set = new Set<string>();
    if (selectedBranchId) set.add(selectedBranchId);
    if (selectedCircuitId) {
      const pid = circuitParentMap.get(selectedCircuitId);
      if (pid && pid !== "main_bus") set.add(pid);
    }
    return set;
  }, [selectedBranchId, selectedCircuitId, circuitParentMap]);

  const highlightedCircuitIds = React.useMemo(() => {
    const set = new Set<string>();
    if (selectedCircuitId) set.add(selectedCircuitId);
    if (selectedBranchId) {
      for (const c of circuits) {
        if (circuitParentMap.get(c.id) === selectedBranchId) {
          set.add(c.id);
        }
      }
    }
    return set;
  }, [selectedBranchId, selectedCircuitId, circuits, circuitParentMap]);

  // Anime.js v5 animations for SVG power traces, pulse packets, and status rings
  const energizedKey = circuits
    .map((c) => `${c.id}:${c.relay_on ? 1 : 0}:${c.status}`)
    .join("|");

  React.useEffect(() => {
    if (typeof window === "undefined") return;
    const svg = svgRef.current;
    if (!svg) return;

    const anims: Array<{ pause: () => unknown; cancel?: () => unknown }> = [];
    try {
      const energyPulses = svg.querySelectorAll(".gg-energy-pulse");
      if (energyPulses.length > 0) {
        anims.push(
          animate(energyPulses, {
            strokeDashoffset: [120, 0],
            duration: 1600,
            ease: "linear",
            loop: true,
          })
        );
      }

      const selectedPulses = svg.querySelectorAll(".gg-selected-pulse");
      if (selectedPulses.length > 0) {
        anims.push(
          animate(selectedPulses, {
            strokeDashoffset: [90, 0],
            duration: 850,
            ease: "linear",
            loop: true,
          })
        );
      }

      const busRing = svg.querySelectorAll(".gg-bus-ring");
      if (busRing.length > 0) {
        anims.push(
          animate(busRing, {
            opacity: [0.35, 1, 0.35],
            duration: 2400,
            ease: "inOutSine",
            loop: true,
          })
        );
      }

      const faultRings = svg.querySelectorAll(".gg-fault-ring");
      if (faultRings.length > 0) {
        anims.push(
          animate(faultRings, {
            opacity: [0.2, 1, 0.2],
            duration: 900,
            ease: "inOutQuad",
            loop: true,
          })
        );
      }
    } catch {
      // Safe no-op in headless/jsdom environments
    }

    return () => {
      for (const a of anims) {
        try {
          a.pause();
          a.cancel?.();
        } catch {
          // ignore cleanup errors
        }
      }
    };
  }, [energizedKey, branches.length, selectedCircuitId, selectedBranchId]);

  // Load export code when export panel opens or format changes
  const loadExport = React.useCallback(
    async (fmt: ExportFormat) => {
      setExportFormat(fmt);
      setCopied(false);
      setExportLoading(true);
      try {
        if (onExportTopology) {
          const res = await onExportTopology(fmt);
          setExportData(res);
        } else {
          setExportData(buildFallbackExport(fmt, circuits, branches, capW));
        }
      } catch {
        setExportData(buildFallbackExport(fmt, circuits, branches, capW));
      } finally {
        setExportLoading(false);
      }
    },
    [onExportTopology, circuits, branches, capW]
  );

  const handleToggleExport = () => {
    const next = !showExportPanel;
    setShowExportPanel(next);
    if (next) {
      void loadExport(exportFormat);
    }
  };

  const handleCopyCode = async () => {
    if (!exportData) return;
    try {
      await navigator.clipboard?.writeText(exportData.content);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore clipboard errors in restricted environments
    }
  };

  const handleDownloadCode = () => {
    if (!exportData || typeof window === "undefined") return;
    try {
      const blob = new Blob([exportData.content], {
        type: exportData.mime_type || "text/plain",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = exportData.filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch {
      // ignore download errors in test envs
    }
  };

  const handleAddCircuitSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (judgeMode || !onAddCircuit) return;
    setCircuitFormError(null);

    const trimmedId = circuitId.trim();
    const trimmedName = name.trim();
    const parsedPriority = Number.parseInt(priority, 10);
    const parsedMaxCurrent = Number.parseFloat(maxCurrentA);

    if (!/^[a-zA-Z0-9_-]+$/.test(trimmedId)) {
      setCircuitFormError(
        "Circuit ID must use letters, numbers, underscores, or hyphens (e.g. load_5)."
      );
      return;
    }
    if (!trimmedName) {
      setCircuitFormError("Circuit name is required.");
      return;
    }
    if (!Number.isFinite(parsedPriority) || parsedPriority < 1 || parsedPriority > 20) {
      setCircuitFormError("Priority must be between 1 and 20.");
      return;
    }
    if (!Number.isFinite(parsedMaxCurrent) || parsedMaxCurrent <= 0 || parsedMaxCurrent > 50) {
      setCircuitFormError("Max current must be between 0.1 and 50 A.");
      return;
    }

    const chosenBranch = branches.find((b) => b.id === parentBranchId);
    const input: ExtendedCircuitCreateInput = {
      id: trimmedId,
      name: trimmedName,
      priority: parsedPriority,
      max_current_a: parsedMaxCurrent,
      critical,
      sheddable: critical ? false : sheddable,
      bus_branch: chosenBranch ? chosenBranch.name : "Main Bus",
      branch_id: chosenBranch ? chosenBranch.id : "main_bus",
      parent_id: chosenBranch ? chosenBranch.id : "main_bus",
      gpio_pin: gpioPin.trim(),
      ina219_addr: ina219Addr.trim(),
    };

    try {
      await onAddCircuit(input);
      setCircuitId("");
      setName("");
      setPriority(String(circuits.length + 2));
      setShowAddCircuit(false);
    } catch (err) {
      setCircuitFormError(
        err instanceof Error ? err.message : "Failed to add circuit"
      );
    }
  };

  const handleAddBranchSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (judgeMode || !onAddBranch) return;
    setBranchFormError(null);

    const trimmedId = branchId.trim();
    const trimmedName = branchName.trim();
    const parsedMaxW = Number.parseFloat(branchMaxPower);

    if (!/^[a-zA-Z0-9_-]+$/.test(trimmedId)) {
      setBranchFormError(
        "Branch ID must use letters, numbers, underscores, or hyphens (e.g. branch_solar)."
      );
      return;
    }
    if (!trimmedName) {
      setBranchFormError("Branch name is required.");
      return;
    }
    if (!Number.isFinite(parsedMaxW) || parsedMaxW <= 0 || parsedMaxW > 1000) {
      setBranchFormError("Max power must be between 1 and 1000 W.");
      return;
    }

    try {
      await onAddBranch({
        id: trimmedId,
        name: trimmedName,
        parent_id: branchParent || "main_bus",
        max_power_w: parsedMaxW,
        color: branchColor || "#FACC15",
      });
      setBranchId("");
      setBranchName("");
      setBranchParent("main_bus");
      setBranchMaxPower("45");
      setShowAddBranch(false);
    } catch (err) {
      setBranchFormError(
        err instanceof Error ? err.message : "Failed to add branch"
      );
    }
  };

  const startEditCircuit = (c: ExtendedCircuitNode) => {
    setEditingCircuitId(c.id);
    setEditName(c.name);
    setEditParentId(circuitParentMap.get(c.id) ?? "main_bus");
    setEditPriority(String(c.priority));
    setEditMaxCurrent(String(c.max_current_a));
    setEditGpio(c.gpio_pin || "");
    setEditIna(c.ina219_addr || "");
    setEditCritical(c.critical);
    setEditSheddable(c.sheddable);
    setEditError(null);
  };

  const handleSaveEditCircuit = async (e: React.FormEvent, circuitIdToEdit: string) => {
    e.preventDefault();
    if (judgeMode || !onUpdateCircuit) return;
    setEditError(null);

    const parsedPriority = Number.parseInt(editPriority, 10);
    const parsedMaxCurrent = Number.parseFloat(editMaxCurrent);
    if (!editName.trim()) {
      setEditError("Circuit name is required.");
      return;
    }
    if (!Number.isFinite(parsedPriority) || parsedPriority < 1 || parsedPriority > 20) {
      setEditError("Priority must be 1–20.");
      return;
    }
    if (!Number.isFinite(parsedMaxCurrent) || parsedMaxCurrent <= 0 || parsedMaxCurrent > 50) {
      setEditError("Max current must be 0.1–50 A.");
      return;
    }

    const targetBranch = branches.find((b) => b.id === editParentId);
    try {
      await onUpdateCircuit(circuitIdToEdit, {
        name: editName.trim(),
        priority: parsedPriority,
        max_current_a: parsedMaxCurrent,
        critical: editCritical,
        sheddable: editCritical ? false : editSheddable,
        bus_branch: targetBranch ? targetBranch.name : "Main Bus",
        branch_id: targetBranch ? targetBranch.id : "main_bus",
        parent_id: targetBranch ? targetBranch.id : "main_bus",
        gpio_pin: editGpio.trim(),
        ina219_addr: editIna.trim(),
      });
      setEditingCircuitId(null);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "Failed to update circuit");
    }
  };

  // Layout geometry for the hierarchical SVG canvas
  const hasBranches = branches.length > 0;
  const maxCols = Math.max(branches.length, circuits.length, 4);
  const svgW = Math.max(960, maxCols * 210);
  const svgH = hasBranches ? 430 : 285;
  const busX = svgW / 2;
  const busY = 20;
  const busW = 360;
  const busH = 74;
  const busBottomY = busY + busH;

  const branchY = 158;
  const branchW = 176;
  const branchH = 68;
  const branchPositions = React.useMemo(() => {
    const map = new Map<string, { x: number; y: number }>();
    if (branches.length === 0) return map;
    const step = svgW / branches.length;
    branches.forEach((b, idx) => {
      map.set(b.id, { x: step * idx + step / 2, y: branchY });
    });
    return map;
  }, [branches, svgW]);

  const circuitY = hasBranches ? 308 : 168;
  const circuitW = 172;
  const circuitH = 96;
  const circuitPositions = React.useMemo(() => {
    const map = new Map<string, { x: number; y: number }>();
    if (circuits.length === 0) return map;
    const step = svgW / circuits.length;
    circuits.forEach((c, idx) => {
      map.set(c.id, { x: step * idx + step / 2, y: circuitY });
    });
    return map;
  }, [circuits, svgW, circuitY]);

  const selectedCircuit = circuits.find((c) => c.id === selectedCircuitId) ?? null;
  const selectedBranch = branches.find((b) => b.id === selectedBranchId) ?? null;

  return (
    <Card
      data-testid="circuit-topology"
      className="border-[#262626] bg-[#0A0A0A] text-white shadow-none"
    >
      <CardHeader className="border-b border-[#262626] pb-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-base font-semibold tracking-tight text-white">
              <span className="flex h-6 w-6 items-center justify-center rounded border border-[#FACC15]/50 bg-[#FACC15]/10 text-[#FACC15]">
                <GitBranch className="h-3.5 w-3.5" />
              </span>
              Interactive Circuit Topology Studio
            </CardTitle>
            <CardDescription className="mt-0.5 text-xs text-[#A3A3A3]">
              12 V DC hierarchical bus schematic · click any branch or circuit node to illuminate its live power path
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant="outline"
              className="border-[#262626] bg-[#121212] font-mono text-[11px] text-[#D4D4D4]"
            >
              {branches.length} Branches · {circuits.length} Circuits
            </Badge>
            {!judgeMode && onAddBranch && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                data-testid="toggle-add-branch-btn"
                onClick={() => {
                  setShowAddBranch((v) => !v);
                  setShowAddCircuit(false);
                }}
                className="border-[#262626] bg-[#121212] text-white hover:border-[#FACC15]/60 hover:bg-[#1A1A1A] hover:text-[#FACC15]"
              >
                <Layers className="mr-1.5 h-3.5 w-3.5 text-[#FACC15]" />
                {showAddBranch ? "Close Branch" : "Add Branch"}
              </Button>
            )}
            {!judgeMode && onAddCircuit && (
              <Button
                type="button"
                size="sm"
                disabled={busy}
                data-testid="toggle-add-circuit-btn"
                onClick={() => {
                  setShowAddCircuit((v) => !v);
                  setShowAddBranch(false);
                }}
                className={
                  showAddCircuit
                    ? "border border-[#FACC15]/60 bg-[#1A1A1A] text-[#FACC15] hover:bg-[#222222]"
                    : "bg-[#FACC15] font-semibold text-black hover:bg-[#FFE600]"
                }
              >
                <Plus className="mr-1 h-3.5 w-3.5" />
                {showAddCircuit ? "Close Form" : "Add Circuit"}
              </Button>
            )}
            {!judgeMode && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                data-testid="toggle-export-topology-btn"
                onClick={handleToggleExport}
                className={
                  showExportPanel
                    ? "border-[#FACC15] bg-[#FACC15]/15 text-[#FACC15] hover:bg-[#FACC15]/20"
                    : "border-[#262626] bg-[#121212] text-white hover:border-[#FACC15]/60 hover:bg-[#1A1A1A] hover:text-[#FACC15]"
                }
              >
                <Code2 className="mr-1.5 h-3.5 w-3.5 text-[#FACC15]" />
                Generate Topology File
              </Button>
            )}
          </div>
        </div>
      </CardHeader>

      <CardContent className="space-y-4 pt-4">
        {/* Operator-Only: Add Custom Branch Form */}
        {!judgeMode && showAddBranch && onAddBranch && (
          <form
            onSubmit={handleAddBranchSubmit}
            data-testid="add-branch-form"
            className="space-y-3 rounded-lg border border-[#FACC15]/40 bg-[#111111] p-3.5"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-[#FACC15]">
                Add Custom Sub-Bus Branch
              </span>
              <button
                type="button"
                onClick={() => setShowAddBranch(false)}
                className="rounded p-1 text-[#A3A3A3] hover:text-white"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Branch ID</label>
                <Input
                  placeholder="branch_solar"
                  value={branchId}
                  onChange={(e) => setBranchId(e.target.value)}
                  data-testid="branch-id-input"
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Branch Name</label>
                <Input
                  placeholder="Solar Aux Bus"
                  value={branchName}
                  onChange={(e) => setBranchName(e.target.value)}
                  data-testid="branch-name-input"
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Parent Bus</label>
                <select
                  value={branchParent}
                  onChange={(e) => setBranchParent(e.target.value)}
                  data-testid="branch-parent-select"
                  className="flex h-9 w-full rounded-md border border-[#262626] bg-[#050505] px-2.5 text-xs text-white focus:border-[#FACC15] focus:outline-none"
                >
                  <option value="main_bus">12V Main Bus</option>
                  {branches.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name} ({b.id})
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Max Power (W)</label>
                <Input
                  type="number"
                  step="1"
                  min={1}
                  max={1000}
                  value={branchMaxPower}
                  onChange={(e) => setBranchMaxPower(e.target.value)}
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Accent Color</label>
                <select
                  value={branchColor}
                  onChange={(e) => setBranchColor(e.target.value)}
                  className="flex h-9 w-full rounded-md border border-[#262626] bg-[#050505] px-2.5 text-xs text-white focus:border-[#FACC15] focus:outline-none"
                >
                  {BRANCH_COLOR_PRESETS.map((c) => (
                    <option key={c.value} value={c.value}>
                      {c.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {branchFormError && (
              <p className="text-xs font-medium text-[#EF4444]">{branchFormError}</p>
            )}
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setShowAddBranch(false)}
                className="border-[#262626] bg-transparent text-[#D4D4D4] hover:bg-[#1A1A1A]"
              >
                Cancel
              </Button>
              <Button
                type="submit"
                size="sm"
                disabled={busy}
                data-testid="submit-add-branch-btn"
                className="bg-[#FACC15] font-semibold text-black hover:bg-[#FFE600]"
              >
                Save Branch
              </Button>
            </div>
          </form>
        )}

        {/* Operator-Only: Add Circuit Form */}
        {!judgeMode && showAddCircuit && onAddCircuit && (
          <form
            onSubmit={handleAddCircuitSubmit}
            data-testid="add-circuit-form"
            className="space-y-3 rounded-lg border border-[#FACC15]/40 bg-[#111111] p-3.5"
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-[#FACC15]">
                Add New Circuit to Topology
              </span>
              <button
                type="button"
                onClick={() => setShowAddCircuit(false)}
                className="rounded p-1 text-[#A3A3A3] hover:text-white"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Circuit ID</label>
                <Input
                  placeholder="load_5"
                  value={circuitId}
                  onChange={(e) => setCircuitId(e.target.value)}
                  data-testid="circuit-id-input"
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Circuit Name</label>
                <Input
                  placeholder="Coolant Pump"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  data-testid="circuit-name-input"
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Parent Branch</label>
                <select
                  value={parentBranchId}
                  onChange={(e) => setParentBranchId(e.target.value)}
                  data-testid="circuit-branch-select"
                  className="flex h-9 w-full rounded-md border border-[#262626] bg-[#050505] px-2.5 text-xs text-white focus:border-[#FACC15] focus:outline-none"
                >
                  <option value="main_bus">12V Main Bus (Direct)</option>
                  {branches.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name} ({b.id})
                    </option>
                  ))}
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">
                  Priority (1 = Highest)
                </label>
                <Input
                  type="number"
                  min={1}
                  max={20}
                  value={priority}
                  onChange={(e) => setPriority(e.target.value)}
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Max Current (A)</label>
                <Input
                  type="number"
                  step="0.1"
                  min={0.1}
                  max={50}
                  value={maxCurrentA}
                  onChange={(e) => setMaxCurrentA(e.target.value)}
                  className="border-[#262626] bg-[#050505] text-white"
                  required
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">Relay GPIO Pin</label>
                <Input
                  placeholder="GPIO32"
                  value={gpioPin}
                  onChange={(e) => setGpioPin(e.target.value)}
                  className="border-[#262626] bg-[#050505] text-white"
                />
              </div>
              <div className="space-y-1">
                <label className="text-[11px] text-[#A3A3A3]">INA219 I2C Addr</label>
                <Input
                  placeholder="0x46"
                  value={ina219Addr}
                  onChange={(e) => setIna219Addr(e.target.value)}
                  className="border-[#262626] bg-[#050505] text-white"
                />
              </div>
              <div className="flex flex-col justify-end gap-1.5 pb-1">
                <label className="flex items-center gap-2 text-xs text-[#D4D4D4]">
                  <input
                    type="checkbox"
                    checked={critical}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setCritical(next);
                      if (next) setSheddable(false);
                    }}
                    className="accent-[#FACC15]"
                  />
                  Critical (Requires Approval)
                </label>
                <label className="flex items-center gap-2 text-xs text-[#D4D4D4]">
                  <input
                    type="checkbox"
                    checked={sheddable}
                    disabled={critical}
                    onChange={(e) => setSheddable(e.target.checked)}
                    className="accent-[#FACC15]"
                  />
                  Auto-Sheddable
                </label>
              </div>
            </div>

            {circuitFormError && (
              <p className="text-xs font-medium text-[#EF4444]">
                {circuitFormError}
              </p>
            )}

            <div className="flex justify-end gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setShowAddCircuit(false)}
                className="border-[#262626] bg-transparent text-[#D4D4D4] hover:bg-[#1A1A1A]"
              >
                Cancel
              </Button>
              <Button
                type="submit"
                size="sm"
                disabled={busy}
                data-testid="submit-add-circuit-btn"
                className="bg-[#FACC15] font-semibold text-black hover:bg-[#FFE600]"
              >
                Save Circuit to Topology
              </Button>
            </div>
          </form>
        )}

        {/* Operator-Only: Generate / Export Function File Panel */}
        {!judgeMode && showExportPanel && (
          <div
            data-testid="topology-export-panel"
            className="space-y-3 rounded-lg border border-[#FACC15]/50 bg-[#050505] p-3.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#262626] pb-2.5">
              <div className="flex items-center gap-2">
                <Code2 className="h-4 w-4 text-[#FACC15]" />
                <span className="text-xs font-semibold uppercase tracking-wider text-white">
                  Topology Code Generator
                </span>
                {exportData && (
                  <span className="rounded border border-[#262626] bg-[#121212] px-2 py-0.5 font-mono text-[11px] text-[#FACC15]">
                    {exportData.filename}
                  </span>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {(
                  [
                    { id: "esp32", label: "ESP32 C++ (.h)" },
                    { id: "python", label: "Server Python (.py)" },
                    { id: "json", label: "Universal JSON (.json)" },
                  ] as const
                ).map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    data-testid={`export-tab-${tab.id}`}
                    onClick={() => void loadExport(tab.id)}
                    className={`rounded px-2.5 py-1 font-mono text-[11px] transition-colors ${
                      exportFormat === tab.id
                        ? "bg-[#FACC15] font-semibold text-black"
                        : "border border-[#262626] bg-[#121212] text-[#D4D4D4] hover:border-[#FACC15]/60 hover:text-white"
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="relative overflow-hidden rounded-md border border-[#262626] bg-[#0D0D0D]">
              <div className="flex items-center justify-between border-b border-[#262626] bg-[#121212] px-3 py-1.5 text-[11px] font-mono text-[#A3A3A3]">
                <span>
                  {exportLoading
                    ? "Generating topology artifact..."
                    : `${exportData?.circuit_count ?? circuits.length} circuits · ${exportData?.branch_count ?? branches.length} branches`}
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    data-testid="copy-export-code-btn"
                    onClick={handleCopyCode}
                    className="inline-flex items-center gap-1 rounded border border-[#262626] bg-[#0A0A0A] px-2 py-0.5 text-[11px] text-white hover:border-[#FACC15] hover:text-[#FACC15]"
                  >
                    {copied ? (
                      <>
                        <Check className="h-3 w-3 text-[#FACC15]" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy className="h-3 w-3" />
                        Copy Code
                      </>
                    )}
                  </button>
                  <button
                    type="button"
                    data-testid="download-export-code-btn"
                    onClick={handleDownloadCode}
                    className="inline-flex items-center gap-1 rounded bg-[#FACC15] px-2 py-0.5 text-[11px] font-semibold text-black hover:bg-[#FFE600]"
                  >
                    <Download className="h-3 w-3" />
                    Download File
                  </button>
                </div>
              </div>
              <pre
                data-testid="topology-export-code"
                className="max-h-72 overflow-auto p-3 font-mono text-[11px] leading-relaxed text-[#E5E5E5]"
              >
                {exportData?.content ?? ""}
              </pre>
            </div>
          </div>
        )}

        {/* Animated Hierarchical SVG Topology Canvas */}
        <div
          className="relative overflow-x-auto rounded-xl border border-[#262626] bg-[#050505] p-3"
          style={{
            backgroundImage: "radial-gradient(#262626 1px, transparent 1px)",
            backgroundSize: "20px 20px",
          }}
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 px-1 text-[11px] font-mono text-[#A3A3A3]">
            <div className="flex items-center gap-3">
              <span className="inline-flex items-center gap-1.5 text-white">
                <span className="h-2 w-2 rounded-full bg-[#FACC15]" />
                Energized Trace
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-[#52525B]" />
                Shed / Open
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-[#EF4444]" />
                Tripped / Fault
              </span>
            </div>
            {(selectedCircuit || selectedBranch) && (
              <div
                onClick={() => {
                  setSelectedCircuitId(null);
                  setSelectedBranchId(null);
                }}
                className="cursor-pointer rounded border border-[#FACC15]/50 bg-[#FACC15]/10 px-2 py-0.5 text-[10px] text-[#FACC15]"
              >
                Path Focus: {selectedCircuit?.name ?? selectedBranch?.name} · click to clear
              </div>
            )}
          </div>

          <svg
            ref={svgRef}
            viewBox={`0 0 ${svgW} ${svgH}`}
            className="h-auto w-full min-w-[720px]"
            data-testid="topology-svg-canvas"
          >
            <defs>
              <filter id="gg-yellow-glow" x="-20%" y="-20%" width="140%" height="140%">
                <feGaussianBlur stdDeviation="3" result="blur" />
                <feMerge>
                  <feMergeNode in="blur" />
                  <feMergeNode in="SourceGraphic" />
                </feMerge>
              </filter>
            </defs>

            {/* Level 0 -> Level 1: Main Bus to Branch Power Traces */}
            {branches.map((b) => {
              const pos = branchPositions.get(b.id);
              if (!pos) return null;
              const stats = branchStats.get(b.id);
              const energized = (stats?.activeCount ?? 0) > 0;
              const highlighted = highlightedBranchIds.has(b.id);
              const d = `M ${busX} ${busBottomY} C ${busX} ${busBottomY + 34}, ${pos.x} ${pos.y - 34}, ${pos.x} ${pos.y}`;
              return (
                <g key={`edge-bus-${b.id}`}>
                  <path
                    d={d}
                    fill="none"
                    stroke={highlighted ? "#FFE600" : energized ? "#FACC15" : "#262626"}
                    strokeWidth={highlighted ? 3.2 : energized ? 2.2 : 1.6}
                    strokeOpacity={highlighted ? 1 : energized ? 0.55 : 0.9}
                    filter={highlighted ? "url(#gg-yellow-glow)" : undefined}
                  />
                  {(energized || highlighted) && (
                    <path
                      d={d}
                      fill="none"
                      stroke={highlighted ? "#FFFFFF" : "#FFE600"}
                      strokeWidth={highlighted ? 3 : 2.5}
                      strokeLinecap="round"
                      strokeDasharray="12 108"
                      className={highlighted ? "gg-selected-pulse" : "gg-energy-pulse"}
                    />
                  )}
                </g>
              );
            })}

            {/* Level 1 (or Level 0) -> Level 2: Branch/MainBus to Circuit Power Traces */}
            {circuits.map((c) => {
              const cPos = circuitPositions.get(c.id);
              if (!cPos) return null;
              const pid = circuitParentMap.get(c.id) ?? "main_bus";
              const bPos = pid !== "main_bus" ? branchPositions.get(pid) : null;
              const startX = bPos ? bPos.x : busX;
              const startY = bPos ? bPos.y + branchH : busBottomY;
              const midOffset = Math.max(26, (cPos.y - startY) * 0.48);
              const d = `M ${startX} ${startY} C ${startX} ${startY + midOffset}, ${cPos.x} ${cPos.y - midOffset}, ${cPos.x} ${cPos.y}`;

              const highlighted = highlightedCircuitIds.has(c.id);
              const tripped = isTripped(c.status);
              const shed = isShed(c.status);
              const stroke = circuitTraceColor(c, highlighted);

              return (
                <g key={`edge-circuit-${c.id}`}>
                  <path
                    d={d}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={highlighted ? 3.2 : c.relay_on ? 2.2 : 1.6}
                    strokeDasharray={!c.relay_on || shed ? "6 5" : undefined}
                    strokeOpacity={highlighted || tripped ? 1 : c.relay_on ? 0.6 : 0.75}
                    filter={highlighted ? "url(#gg-yellow-glow)" : undefined}
                  />
                  {(c.relay_on || highlighted) && !tripped && (
                    <path
                      d={d}
                      fill="none"
                      stroke={highlighted ? "#FFFFFF" : "#FFE600"}
                      strokeWidth={highlighted ? 3 : 2.5}
                      strokeLinecap="round"
                      strokeDasharray="10 110"
                      className={highlighted ? "gg-selected-pulse" : "gg-energy-pulse"}
                    />
                  )}
                  <circle cx={cPos.x} cy={cPos.y} r="3.5" fill={stroke} />
                </g>
              );
            })}

            {/* Level 0: 12V DC Main Bus & GridGuard Controller Node */}
            <g data-testid="svg-main-bus-node">
              <rect
                x={busX - busW / 2 - 4}
                y={busY - 4}
                width={busW + 8}
                height={busH + 8}
                rx="13"
                fill="none"
                stroke={totalPower > capW ? "#EF4444" : "#FACC15"}
                strokeWidth="1.5"
                className="gg-bus-ring"
              />
              <rect
                x={busX - busW / 2}
                y={busY}
                width={busW}
                height={busH}
                rx="10"
                fill="#0D0D0D"
                stroke={totalPower > capW ? "#EF4444" : "#FACC15"}
                strokeWidth="1.5"
              />
              <text
                x={busX - busW / 2 + 14}
                y={busY + 23}
                fill="#FFFFFF"
                fontSize="12.5"
                fontWeight="700"
                fontFamily="ui-sans-serif, system-ui, sans-serif"
              >
                12 V DC Main Bus · GridGuard Controller
              </text>
              <text
                x={busX + busW / 2 - 14}
                y={busY + 23}
                textAnchor="end"
                fill="#FACC15"
                fontSize="10.5"
                fontFamily="ui-monospace, monospace"
              >
                {activeSource.toUpperCase()} ({activeNode})
              </text>
              <text
                x={busX - busW / 2 + 14}
                y={busY + 43}
                fill="#D4D4D4"
                fontSize="11"
                fontFamily="ui-monospace, monospace"
              >
                {formatVolts(busVoltage)} · {formatWatts(totalPower)} / {formatWatts(capW)}
              </text>
              <text
                x={busX + busW / 2 - 14}
                y={busY + 43}
                textAnchor="end"
                fill={totalPower > capW ? "#EF4444" : "#FFFFFF"}
                fontSize="11"
                fontWeight="700"
                fontFamily="ui-monospace, monospace"
              >
                {capPct.toFixed(0)}% CAP
              </text>
              {/* Bus load progress bar */}
              <rect
                x={busX - busW / 2 + 14}
                y={busY + 54}
                width={busW - 28}
                height="6"
                rx="3"
                fill="#262626"
              />
              <rect
                x={busX - busW / 2 + 14}
                y={busY + 54}
                width={Math.max(4, ((busW - 28) * capPct) / 100)}
                height="6"
                rx="3"
                fill={totalPower > capW ? "#EF4444" : "#FACC15"}
              />
            </g>

            {/* Level 1: Branch / Sub-Bus Zone Nodes */}
            {branches.map((b) => {
              const pos = branchPositions.get(b.id);
              if (!pos) return null;
              const stats = branchStats.get(b.id) ?? {
                powerW: 0,
                childCount: 0,
                activeCount: 0,
                faultedCount: 0,
              };
              const highlighted = highlightedBranchIds.has(b.id);
              const overBranchCap = stats.powerW > b.max_power_w;
              const borderCol = overBranchCap
                ? "#EF4444"
                : highlighted
                  ? "#FFE600"
                  : stats.activeCount > 0
                    ? "#FACC15"
                    : "#262626";

              return (
                <g
                  key={`svg-branch-${b.id}`}
                  data-testid={`svg-branch-node-${b.id}`}
                  onClick={() => {
                    setSelectedCircuitId(null);
                    setSelectedBranchId((prev) => (prev === b.id ? null : b.id));
                  }}
                  style={{ cursor: "pointer" }}
                >
                  <rect
                    x={pos.x - branchW / 2}
                    y={pos.y}
                    width={branchW}
                    height={branchH}
                    rx="8"
                    fill={highlighted ? "#171405" : "#0D0D0D"}
                    stroke={borderCol}
                    strokeWidth={highlighted ? 2 : 1.25}
                  />
                  <rect
                    x={pos.x - branchW / 2 + 1}
                    y={pos.y + 8}
                    width="3"
                    height={branchH - 16}
                    rx="1.5"
                    fill={b.color || "#FACC15"}
                  />
                  <text
                    x={pos.x - branchW / 2 + 12}
                    y={pos.y + 22}
                    fill="#FFFFFF"
                    fontSize="11.5"
                    fontWeight="600"
                    fontFamily="ui-sans-serif, system-ui, sans-serif"
                  >
                    {b.name.length > 18 ? `${b.name.slice(0, 17)}…` : b.name}
                  </text>
                  <text
                    x={pos.x + branchW / 2 - 10}
                    y={pos.y + 22}
                    textAnchor="end"
                    fill="#A3A3A3"
                    fontSize="9.5"
                    fontFamily="ui-monospace, monospace"
                  >
                    {stats.childCount} ch
                  </text>
                  <text
                    x={pos.x - branchW / 2 + 12}
                    y={pos.y + 42}
                    fill={overBranchCap ? "#EF4444" : "#FACC15"}
                    fontSize="11"
                    fontWeight="600"
                    fontFamily="ui-monospace, monospace"
                  >
                    {formatWatts(stats.powerW)}
                  </text>
                  <text
                    x={pos.x + branchW / 2 - 10}
                    y={pos.y + 42}
                    textAnchor="end"
                    fill="#8A8A8A"
                    fontSize="10"
                    fontFamily="ui-monospace, monospace"
                  >
                    / {b.max_power_w.toFixed(0)} W
                  </text>
                  <text
                    x={pos.x - branchW / 2 + 12}
                    y={pos.y + 58}
                    fill="#737373"
                    fontSize="9.5"
                    fontFamily="ui-monospace, monospace"
                  >
                    {b.id}
                  </text>
                </g>
              );
            })}

            {/* Level 2: Circuit / Relay / Load Nodes */}
            {circuits.map((c) => {
              const pos = circuitPositions.get(c.id);
              if (!pos) return null;
              const tripped = isTripped(c.status);
              const shed = isShed(c.status);
              const highlighted = highlightedCircuitIds.has(c.id);
              const currentPct = Math.min(
                100,
                c.max_current_a > 0 ? (c.current_a / c.max_current_a) * 100 : 0
              );
              const borderCol = tripped
                ? "#EF4444"
                : highlighted
                  ? "#FFE600"
                  : c.relay_on
                    ? "#FACC15"
                    : "#262626";

              return (
                <g
                  key={`svg-circuit-${c.id}`}
                  data-testid={`svg-circuit-node-${c.id}`}
                  onClick={() => {
                    setSelectedBranchId(null);
                    setSelectedCircuitId((prev) => (prev === c.id ? null : c.id));
                  }}
                  style={{ cursor: "pointer" }}
                >
                  {tripped && (
                    <rect
                      x={pos.x - circuitW / 2 - 4}
                      y={pos.y - 4}
                      width={circuitW + 8}
                      height={circuitH + 8}
                      rx="11"
                      fill="none"
                      stroke="#EF4444"
                      strokeWidth="2"
                      className="gg-fault-ring"
                    />
                  )}
                  <rect
                    x={pos.x - circuitW / 2}
                    y={pos.y}
                    width={circuitW}
                    height={circuitH}
                    rx="8"
                    fill={
                      tripped
                        ? "#1C0808"
                        : highlighted
                          ? "#191504"
                          : "#0D0D0D"
                    }
                    stroke={borderCol}
                    strokeWidth={highlighted || tripped ? 2 : 1.25}
                  />
                  <text
                    x={pos.x - circuitW / 2 + 10}
                    y={pos.y + 20}
                    fill="#FFFFFF"
                    fontSize="11.5"
                    fontWeight="600"
                    fontFamily="ui-sans-serif, system-ui, sans-serif"
                  >
                    {c.name.length > 16 ? `${c.name.slice(0, 15)}…` : c.name}
                  </text>
                  <text
                    x={pos.x + circuitW / 2 - 10}
                    y={pos.y + 20}
                    textAnchor="end"
                    fill="#FACC15"
                    fontSize="10"
                    fontWeight="700"
                    fontFamily="ui-monospace, monospace"
                  >
                    P{c.priority}
                  </text>
                  <text
                    x={pos.x - circuitW / 2 + 10}
                    y={pos.y + 36}
                    fill="#8A8A8A"
                    fontSize="9.5"
                    fontFamily="ui-monospace, monospace"
                  >
                    {c.id} · {c.gpio_pin || "RLY"}
                  </text>
                  <text
                    x={pos.x - circuitW / 2 + 10}
                    y={pos.y + 56}
                    fill={tripped ? "#EF4444" : c.relay_on ? "#FACC15" : "#A3A3A3"}
                    fontSize="11.5"
                    fontWeight="700"
                    fontFamily="ui-monospace, monospace"
                  >
                    {formatWatts(c.power_w)}
                  </text>
                  <text
                    x={pos.x + circuitW / 2 - 10}
                    y={pos.y + 56}
                    textAnchor="end"
                    fill="#D4D4D4"
                    fontSize="10.5"
                    fontFamily="ui-monospace, monospace"
                  >
                    {formatAmps(c.current_a)}
                  </text>
                  {/* Status label */}
                  <text
                    x={pos.x - circuitW / 2 + 10}
                    y={pos.y + 73}
                    fill={
                      tripped
                        ? "#EF4444"
                        : shed
                          ? "#A3A3A3"
                          : c.relay_on
                            ? "#FFFFFF"
                            : "#737373"
                    }
                    fontSize="9"
                    fontWeight="600"
                    fontFamily="ui-monospace, monospace"
                  >
                    {c.relay_on ? "RELAY CLOSED" : c.status.toUpperCase()}
                  </text>
                  {/* Current limit bar */}
                  <rect
                    x={pos.x - circuitW / 2 + 10}
                    y={pos.y + 81}
                    width={circuitW - 20}
                    height="5"
                    rx="2.5"
                    fill="#262626"
                  />
                  <rect
                    x={pos.x - circuitW / 2 + 10}
                    y={pos.y + 81}
                    width={Math.max(2, ((circuitW - 20) * currentPct) / 100)}
                    height="5"
                    rx="2.5"
                    fill={
                      tripped || currentPct > 95
                        ? "#EF4444"
                        : c.relay_on
                          ? "#FACC15"
                          : "#52525B"
                    }
                  />
                </g>
              );
            })}
          </svg>
        </div>

        {/* Sub-Bus Branches Strip */}
        {branches.length > 0 && (
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            {branches.map((b) => {
              const stats = branchStats.get(b.id) ?? {
                powerW: 0,
                childCount: 0,
                activeCount: 0,
                faultedCount: 0,
              };
              const isSelected = highlightedBranchIds.has(b.id);
              return (
                <div
                  key={b.id}
                  data-testid={`branch-card-${b.id}`}
                  onClick={() => {
                    setSelectedCircuitId(null);
                    setSelectedBranchId((prev) => (prev === b.id ? null : b.id));
                  }}
                  className={`flex cursor-pointer items-center justify-between rounded-lg border px-3 py-2 transition-colors ${
                    isSelected
                      ? "border-[#FACC15] bg-[#161304]"
                      : "border-[#262626] bg-[#0D0D0D] hover:border-[#404040]"
                  }`}
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-white">
                      <span
                        className="h-2 w-2 shrink-0 rounded-full"
                        style={{ backgroundColor: b.color || "#FACC15" }}
                      />
                      <span className="truncate">{b.name}</span>
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] text-[#A3A3A3]">
                      {formatWatts(stats.powerW)} / {b.max_power_w} W · {stats.childCount} loads
                    </div>
                  </div>
                  {!judgeMode && onRemoveBranch && (
                    <button
                      type="button"
                      disabled={busy}
                      title={`Remove branch ${b.name}`}
                      data-testid={`remove-branch-${b.id}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void onRemoveBranch(b.id);
                      }}
                      className="rounded p-1 text-[#737373] transition-colors hover:bg-[#EF4444]/15 hover:text-[#EF4444] disabled:opacity-50"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {/* Circuit Nodes Detail Grid */}
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {circuits.map((c) => {
            const tripped = isTripped(c.status);
            const shed = isShed(c.status);
            const isSelected = highlightedCircuitIds.has(c.id);
            const isEditing = !judgeMode && editingCircuitId === c.id;
            const currentPct = Math.min(
              100,
              c.max_current_a > 0 ? (c.current_a / c.max_current_a) * 100 : 0
            );
            const parentId = circuitParentMap.get(c.id) ?? "main_bus";
            const parentBranch = branches.find((b) => b.id === parentId);

            return (
              <div
                key={c.id}
                data-testid={`topology-node-${c.id}`}
                onClick={() => {
                  if (!isEditing) {
                    setSelectedBranchId(null);
                    setSelectedCircuitId((prev) => (prev === c.id ? null : c.id));
                  }
                }}
                className={`flex flex-col justify-between rounded-lg border p-3 transition-colors ${
                  isEditing ? "" : "cursor-pointer"
                } ${
                  tripped
                    ? "border-[#EF4444]/80 bg-[#1A0808]"
                    : isSelected
                      ? "border-[#FACC15] bg-[#161304]"
                      : c.relay_on
                        ? "border-[#262626] bg-[#0D0D0D] hover:border-[#FACC15]/50"
                        : "border-[#262626] bg-[#080808] opacity-85"
                }`}
              >
                {isEditing ? (
                  <form
                    onSubmit={(e) => void handleSaveEditCircuit(e, c.id)}
                    onClick={(e) => e.stopPropagation()}
                    data-testid={`edit-circuit-form-${c.id}`}
                    className="space-y-2"
                  >
                    <div className="flex items-center justify-between border-b border-[#262626] pb-1.5">
                      <span className="font-mono text-[11px] font-semibold text-[#FACC15]">
                        Edit / Reroute {c.id}
                      </span>
                      <button
                        type="button"
                        onClick={() => setEditingCircuitId(null)}
                        className="text-[#A3A3A3] hover:text-white"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <div className="space-y-1.5">
                      <Input
                        value={editName}
                        onChange={(e) => setEditName(e.target.value)}
                        placeholder="Circuit name"
                        className="h-8 border-[#262626] bg-[#050505] text-xs text-white"
                      />
                      <select
                        value={editParentId}
                        onChange={(e) => setEditParentId(e.target.value)}
                        data-testid={`reroute-select-${c.id}`}
                        className="flex h-8 w-full rounded-md border border-[#262626] bg-[#050505] px-2 text-xs text-white focus:border-[#FACC15] focus:outline-none"
                      >
                        <option value="main_bus">Reroute: 12V Main Bus</option>
                        {branches.map((b) => (
                          <option key={b.id} value={b.id}>
                            Reroute: {b.name}
                          </option>
                        ))}
                      </select>
                      <div className="grid grid-cols-2 gap-1.5">
                        <Input
                          type="number"
                          min={1}
                          max={20}
                          value={editPriority}
                          onChange={(e) => setEditPriority(e.target.value)}
                          placeholder="Priority"
                          className="h-8 border-[#262626] bg-[#050505] text-xs text-white"
                        />
                        <Input
                          type="number"
                          step="0.1"
                          min={0.1}
                          max={50}
                          value={editMaxCurrent}
                          onChange={(e) => setEditMaxCurrent(e.target.value)}
                          placeholder="Max A"
                          className="h-8 border-[#262626] bg-[#050505] text-xs text-white"
                        />
                      </div>
                      <div className="grid grid-cols-2 gap-1.5">
                        <Input
                          value={editGpio}
                          onChange={(e) => setEditGpio(e.target.value)}
                          placeholder="GPIO"
                          className="h-8 border-[#262626] bg-[#050505] text-xs text-white"
                        />
                        <Input
                          value={editIna}
                          onChange={(e) => setEditIna(e.target.value)}
                          placeholder="INA219"
                          className="h-8 border-[#262626] bg-[#050505] text-xs text-white"
                        />
                      </div>
                      <div className="flex items-center gap-3 pt-0.5 text-[11px] text-[#D4D4D4]">
                        <label className="flex items-center gap-1">
                          <input
                            type="checkbox"
                            checked={editCritical}
                            onChange={(e) => {
                              const next = e.target.checked;
                              setEditCritical(next);
                              if (next) setEditSheddable(false);
                            }}
                            className="accent-[#FACC15]"
                          />
                          Critical
                        </label>
                        <label className="flex items-center gap-1">
                          <input
                            type="checkbox"
                            checked={editSheddable}
                            disabled={editCritical}
                            onChange={(e) => setEditSheddable(e.target.checked)}
                            className="accent-[#FACC15]"
                          />
                          Sheddable
                        </label>
                      </div>
                    </div>
                    {editError && (
                      <p className="text-[11px] text-[#EF4444]">{editError}</p>
                    )}
                    <div className="flex justify-end gap-1.5 pt-1">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        onClick={() => setEditingCircuitId(null)}
                        className="h-7 border-[#262626] bg-transparent px-2 text-[11px] text-[#D4D4D4]"
                      >
                        Cancel
                      </Button>
                      <Button
                        type="submit"
                        size="sm"
                        disabled={busy}
                        data-testid={`save-edit-circuit-${c.id}`}
                        className="h-7 bg-[#FACC15] px-2.5 text-[11px] font-semibold text-black hover:bg-[#FFE600]"
                      >
                        Save
                      </Button>
                    </div>
                  </form>
                ) : (
                  <>
                    <div className="space-y-1.5">
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5 text-sm font-semibold text-white">
                            <Zap
                              className={`h-3.5 w-3.5 shrink-0 ${
                                tripped
                                  ? "text-[#EF4444]"
                                  : c.relay_on
                                    ? "text-[#FACC15]"
                                    : "text-[#52525B]"
                              }`}
                            />
                            <span className="truncate">{c.name}</span>
                          </div>
                          <div className="font-mono text-[11px] text-[#A3A3A3]">
                            {c.id} · {parentBranch?.name ?? c.bus_branch ?? "Main Bus"}
                          </div>
                        </div>
                        <Badge
                          variant="outline"
                          className="border-[#262626] bg-[#141414] font-mono text-[10px] text-[#FACC15]"
                        >
                          P{c.priority}
                        </Badge>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 pt-1">
                        <Badge
                          variant={
                            tripped
                              ? "destructive"
                              : shed
                                ? "outline"
                                : c.relay_on
                                  ? "default"
                                  : "outline"
                          }
                          className={`gap-1 font-mono text-[10px] ${
                            tripped
                              ? "bg-[#EF4444] text-white"
                              : c.relay_on
                                ? "bg-[#FACC15] font-semibold text-black"
                                : "border-[#262626] bg-[#141414] text-[#A3A3A3]"
                          }`}
                        >
                          <Power className="h-2.5 w-2.5" />
                          {c.relay_on ? "RELAY CLOSED" : c.status.toUpperCase()}
                        </Badge>
                        {c.critical && (
                          <Badge
                            variant="outline"
                            className="gap-1 border-[#FFFFFF]/30 bg-[#141414] text-[10px] text-white"
                          >
                            <ShieldAlert className="h-2.5 w-2.5 text-[#FACC15]" />
                            Critical
                          </Badge>
                        )}
                      </div>

                      <div className="grid grid-cols-3 gap-1 pt-1.5 font-mono text-xs">
                        <div>
                          <div className="text-[10px] text-[#8A8A8A]">Power</div>
                          <div className="font-semibold text-white">
                            {formatWatts(c.power_w)}
                          </div>
                        </div>
                        <div>
                          <div className="text-[10px] text-[#8A8A8A]">Current</div>
                          <div className="text-[#D4D4D4]">{formatAmps(c.current_a)}</div>
                        </div>
                        <div>
                          <div className="text-[10px] text-[#8A8A8A]">Limit</div>
                          <div className="text-[#A3A3A3]">{formatAmps(c.max_current_a)}</div>
                        </div>
                      </div>

                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#262626]">
                        <div
                          className={`h-full transition-all ${
                            tripped || currentPct > 95
                              ? "bg-[#EF4444]"
                              : c.relay_on
                                ? "bg-[#FACC15]"
                                : "bg-[#52525B]"
                          }`}
                          style={{ width: `${currentPct}%` }}
                        />
                      </div>
                    </div>

                    <div className="mt-2.5 flex items-center justify-between border-t border-[#262626] pt-2 text-[11px] text-[#8A8A8A]">
                      <span className="font-mono">
                        {c.gpio_pin || "Relay"}{" "}
                        {c.ina219_addr ? `· ${c.ina219_addr}` : ""}
                      </span>
                      {!judgeMode && (
                        <div className="flex items-center gap-1">
                          {onUpdateCircuit && (
                            <button
                              type="button"
                              disabled={busy}
                              title={`Edit or reroute ${c.name}`}
                              data-testid={`edit-circuit-${c.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                startEditCircuit(c);
                              }}
                              className="rounded p-1 text-[#A3A3A3] transition-colors hover:bg-[#FACC15]/15 hover:text-[#FACC15] disabled:opacity-50"
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </button>
                          )}
                          {onRemoveCircuit && circuits.length > 1 && (
                            <button
                              type="button"
                              disabled={busy}
                              title={`Remove ${c.name}`}
                              data-testid={`remove-circuit-${c.id}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                void onRemoveCircuit(c.id);
                              }}
                              className="rounded p-1 text-[#A3A3A3] transition-colors hover:bg-[#EF4444]/15 hover:text-[#EF4444] disabled:opacity-50"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}
