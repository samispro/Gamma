from __future__ import annotations

import json
import pprint
import re
from datetime import datetime, timezone
from typing import Any

from app.schemas import PolicyConfig

SCHEMA_VERSION = "1.0"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _escape_cpp_str(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "")
    )


def _parse_gpio_pin(pin_str: str) -> int:
    if not pin_str:
        return -1
    match = re.search(r"(\d+)", pin_str)
    if not match:
        return -1
    return int(match.group(1))


def _parse_i2c_addr(addr_str: str) -> int:
    cleaned = addr_str.strip()
    if not cleaned:
        return 0
    try:
        return int(cleaned, 0) & 0xFF
    except ValueError:
        return 0


def build_topology_manifest(
    config: PolicyConfig,
    *,
    mqtt_site: str = "lab1",
    active_node: str = "esp32-01",
    generated_at: str | None = None,
) -> dict[str, Any]:
    ts = generated_at or _utc_now_iso()
    sorted_loads = sorted(config.loads, key=lambda item: (item.priority, item.id))

    branches = [
        {
            "id": branch.id,
            "name": branch.name,
            "parent_id": branch.parent_id or "main_bus",
            "max_power_w": float(branch.max_power_w),
            "color": branch.color,
        }
        for branch in config.branches
    ]

    circuits = [
        {
            "id": load.id,
            "name": load.name,
            "priority": int(load.priority),
            "max_current_a": float(load.max_current_a),
            "sheddable": bool(load.sheddable),
            "critical": bool(load.critical),
            "bus_branch": load.bus_branch,
            "branch_id": load.branch_id or "main_bus",
            "parent_id": load.parent_id or load.branch_id or "main_bus",
            "gpio_pin": load.gpio_pin,
            "ina219_addr": load.ina219_addr,
        }
        for load in sorted_loads
    ]

    edges: list[dict[str, str]] = [
        {
            "from": branch["parent_id"],
            "to": branch["id"],
            "kind": "branch",
        }
        for branch in branches
    ]
    edges.extend(
        {
            "from": circuit["parent_id"],
            "to": circuit["id"],
            "kind": "circuit",
        }
        for circuit in circuits
    )

    topic_prefix = f"gridguard/{mqtt_site}/{active_node}"
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": ts,
        "bus": {
            "id": "main_bus",
            "label": "12 V DC Main Bus",
            "total_power_cap_w": float(config.total_power_cap_w),
            "quiet_hours_enabled": bool(config.quiet_hours.enabled),
            "quiet_hours_power_cap_w": float(config.quiet_hours.power_cap_w),
            "site": mqtt_site,
            "node": active_node,
        },
        "branches": branches,
        "circuits": circuits,
        "edges": edges,
        "mqtt_topics": {
            "telemetry": f"{topic_prefix}/telemetry",
            "cmd": f"{topic_prefix}/cmd",
            "ack": f"{topic_prefix}/ack",
            "status": f"{topic_prefix}/status",
        },
    }


def generate_esp32_header(manifest: dict[str, Any]) -> str:
    circuits: list[dict[str, Any]] = manifest["circuits"]
    branches: list[dict[str, Any]] = manifest["branches"]
    bus: dict[str, Any] = manifest["bus"]
    num_loads = len(circuits)

    load_ids = ", ".join(f'"{_escape_cpp_str(c["id"])}"' for c in circuits)
    load_names = ", ".join(f'"{_escape_cpp_str(c["name"])}"' for c in circuits)
    load_priorities = ", ".join(str(int(c["priority"])) for c in circuits)
    load_max_current = ", ".join(f'{float(c["max_current_a"]):.2f}f' for c in circuits)
    load_critical = ", ".join("true" if c["critical"] else "false" for c in circuits)
    load_sheddable = ", ".join("true" if c["sheddable"] else "false" for c in circuits)
    relay_pins = ", ".join(str(_parse_gpio_pin(c["gpio_pin"])) for c in circuits)
    ina219_addrs = ", ".join(f'0x{_parse_i2c_addr(c["ina219_addr"]):02X}' for c in circuits)
    load_branches = ", ".join(f'"{_escape_cpp_str(c["branch_id"])}"' for c in circuits)
    load_parents = ", ".join(f'"{_escape_cpp_str(c["parent_id"])}"' for c in circuits)

    lines = [
        "#pragma once",
        "",
        "// GridGuard Auto-Generated ESP32 Topology Manifest",
        f"// Schema Version: {manifest['schema_version']}",
        f"// Generated At:   {manifest['generated_at']}",
        f"// Branches:       {len(branches)} | Circuits: {num_loads}",
        "",
        "#include <array>",
        "#include <cstddef>",
        "#include <cstdint>",
        "#include <cstdio>",
        "#include <cstring>",
        "#include <string>",
        "",
        "namespace gridguard::topology {",
        "",
        f"inline constexpr std::size_t kNumLoads = {num_loads};",
        f"inline constexpr std::size_t kNumBranches = {len(branches)};",
        f"inline constexpr float kTotalPowerCapW = {float(bus['total_power_cap_w']):.2f}f;",
        f'inline constexpr const char* kTelemetryTopic = "{_escape_cpp_str(manifest["mqtt_topics"]["telemetry"])}";',
        f'inline constexpr const char* kCommandTopic = "{_escape_cpp_str(manifest["mqtt_topics"]["cmd"])}";',
        f'inline constexpr const char* kAckTopic = "{_escape_cpp_str(manifest["mqtt_topics"]["ack"])}";',
        f'inline constexpr const char* kStatusTopic = "{_escape_cpp_str(manifest["mqtt_topics"]["status"])}";',
        "",
        f"inline constexpr std::array<const char*, kNumLoads> kLoadIds = {{{load_ids}}};",
        f"inline constexpr std::array<const char*, kNumLoads> kLoadNames = {{{load_names}}};",
        f"inline constexpr std::array<int, kNumLoads> kLoadPriorities = {{{load_priorities}}};",
        f"inline constexpr std::array<float, kNumLoads> kLoadMaxCurrentA = {{{load_max_current}}};",
        f"inline constexpr std::array<bool, kNumLoads> kLoadCritical = {{{load_critical}}};",
        f"inline constexpr std::array<bool, kNumLoads> kLoadSheddable = {{{load_sheddable}}};",
        f"inline constexpr std::array<int, kNumLoads> kRelayPins = {{{relay_pins}}};",
        f"inline constexpr std::array<std::uint8_t, kNumLoads> kIna219Addrs = {{{ina219_addrs}}};",
        f"inline constexpr std::array<const char*, kNumLoads> kLoadBranches = {{{load_branches}}};",
        f"inline constexpr std::array<const char*, kNumLoads> kLoadParents = {{{load_parents}}};",
        "",
        "struct LoadSample {",
        "  float voltage_v = 0.0f;",
        "  float current_a = 0.0f;",
        "  float power_w = 0.0f;",
        "  bool relay_on = false;",
        '  const char* status = "on";',
        "};",
        "",
        "struct VibrationSample {",
        "  float rms_g = 0.0f;",
        "  float peak_g = 0.0f;",
        "  float dominant_freq_hz = 0.0f;",
        "  float sample_rate_hz = 800.0f;",
        "  bool valid = true;",
        "};",
        "",
        "inline std::string buildTopologyTelemetryJson(",
        "    const char* site,",
        "    const char* node,",
        "    const char* ts_iso,",
        "    std::uint64_t epoch_ms,",
        "    std::uint32_t seq,",
        "    float bus_voltage_v,",
        "    float total_power_w,",
        "    float temperature_c,",
        "    const VibrationSample& vibration,",
        "    const std::array<LoadSample, kNumLoads>& samples,",
        "    bool safety_tripped = false,",
        '    const char* safety_reason = "") {',
        "  char header[512];",
        "  std::snprintf(",
        "      header,",
        "      sizeof(header),",
        '      "{\\"schema_version\\":\\"1.0\\",\\"site\\":\\"%s\\",\\"node\\":\\"%s\\","',
        '      "\\"source\\":\\"esp32\\",\\"ts\\":\\"%s\\",\\"epoch_ms\\":%llu,\\"seq\\":%u,"',
        '      "\\"buffered\\":false,\\"bus_voltage_v\\":%.2f,\\"total_power_w\\":%.2f,"',
        '      "\\"temperature_c\\":%.2f,"',
        '      "\\"vibration\\":{\\"rms_g\\":%.4f,\\"peak_g\\":%.4f,\\"dominant_freq_hz\\":%.2f,"',
        '      "\\"sample_rate_hz\\":%.1f,\\"valid\\":%s},"',
        '      "\\"local_safety\\":{\\"tripped\\":%s,\\"reason\\":\\"%s\\"},\\"loads\\":[",',
        '      site ? site : "lab1",',
        '      node ? node : "esp32-01",',
        '      ts_iso ? ts_iso : "1970-01-01T00:00:00Z",',
        "      static_cast<unsigned long long>(epoch_ms),",
        "      static_cast<unsigned int>(seq),",
        "      bus_voltage_v,",
        "      total_power_w,",
        "      temperature_c,",
        "      vibration.rms_g,",
        "      vibration.peak_g,",
        "      vibration.dominant_freq_hz,",
        "      vibration.sample_rate_hz,",
        '      vibration.valid ? "true" : "false",',
        '      safety_tripped ? "true" : "false",',
        '      safety_reason ? safety_reason : "");',
        "",
        "  std::string out(header);",
        "  char entry[256];",
        "  for (std::size_t i = 0; i < kNumLoads; ++i) {",
        "    if (i > 0) {",
        "      out.push_back(',');",
        "    }",
        "    const auto& s = samples[i];",
        "    std::snprintf(",
        "        entry,",
        "        sizeof(entry),",
        '        "{\\"id\\":\\"%s\\",\\"name\\":\\"%s\\",\\"priority\\":%d,"',
        '        "\\"branch_id\\":\\"%s\\",\\"parent_id\\":\\"%s\\","',
        '        "\\"voltage_v\\":%.2f,\\"current_a\\":%.3f,\\"power_w\\":%.2f,"',
        '        "\\"relay_on\\":%s,\\"status\\":\\"%s\\"}",',
        "        kLoadIds[i],",
        "        kLoadNames[i],",
        "        kLoadPriorities[i],",
        "        kLoadBranches[i],",
        "        kLoadParents[i],",
        "        s.voltage_v,",
        "        s.current_a,",
        "        s.power_w,",
        '        s.relay_on ? "true" : "false",',
        '        s.status ? s.status : (s.relay_on ? "on" : "off"));',
        "    out.append(entry);",
        "  }",
        '  out.append("]}");',
        "  return out;",
        "}",
        "",
        "inline std::size_t populateTopologyTelemetry(",
        "    char* out_buf,",
        "    std::size_t out_len,",
        "    const char* site,",
        "    const char* node,",
        "    const char* ts_iso,",
        "    std::uint64_t epoch_ms,",
        "    std::uint32_t seq,",
        "    float bus_voltage_v,",
        "    float total_power_w,",
        "    float temperature_c,",
        "    const VibrationSample& vibration,",
        "    const std::array<LoadSample, kNumLoads>& samples,",
        "    bool safety_tripped = false,",
        '    const char* safety_reason = "") {',
        "  if (out_buf == nullptr || out_len == 0) {",
        "    return 0;",
        "  }",
        "  const std::string json = buildTopologyTelemetryJson(",
        "      site, node, ts_iso, epoch_ms, seq, bus_voltage_v, total_power_w,",
        "      temperature_c, vibration, samples, safety_tripped, safety_reason);",
        "  const std::size_t written =",
        "      (json.size() < out_len - 1) ? json.size() : (out_len - 1);",
        "  std::memcpy(out_buf, json.data(), written);",
        "  out_buf[written] = '\\0';",
        "  return written;",
        "}",
        "",
        "}  // namespace gridguard::topology",
        "",
    ]
    return "\n".join(lines)


def generate_python_module(manifest: dict[str, Any]) -> str:
    manifest_literal = pprint.pformat(manifest, width=100, sort_dicts=False)
    return f'''"""GridGuard Auto-Generated Topology Integration Module.

Schema Version: {manifest["schema_version"]}
Generated At:   {manifest["generated_at"]}
"""

from __future__ import annotations

import copy
from typing import Any

TOPOLOGY_MANIFEST: dict[str, Any] = {manifest_literal}


def get_topology_manifest() -> dict[str, Any]:
    """Return a deep copy of the GridGuard topology manifest."""
    return copy.deepcopy(TOPOLOGY_MANIFEST)


def route_circuit(load_id: str) -> list[str]:
    """Resolve the hierarchical power path from main_bus to ``load_id``."""
    branches_by_id = {{b["id"]: b for b in TOPOLOGY_MANIFEST["branches"]}}
    circuits_by_id = {{c["id"]: c for c in TOPOLOGY_MANIFEST["circuits"]}}
    if load_id not in circuits_by_id:
        raise KeyError(f"Unknown circuit '{{load_id}}' in topology manifest")

    path: list[str] = [load_id]
    current = circuits_by_id[load_id].get("parent_id") or "main_bus"
    visited: set[str] = {{load_id}}

    while current and current not in visited:
        path.append(current)
        visited.add(current)
        if current == "main_bus":
            break
        if current in branches_by_id:
            current = branches_by_id[current].get("parent_id") or "main_bus"
        elif current in circuits_by_id:
            current = circuits_by_id[current].get("parent_id") or "main_bus"
        else:
            break

    if path[-1] != "main_bus":
        path.append("main_bus")
    path.reverse()
    return path


def validate_telemetry_frame(frame: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate an incoming telemetry dictionary against the topology manifest."""
    errors: list[str] = []
    if not isinstance(frame, dict):
        return False, ["Telemetry frame must be a dictionary"]

    for field in ("site", "node", "total_power_w", "bus_voltage_v", "loads"):
        if field not in frame:
            errors.append(f"Missing required field: '{{field}}'")

    cap_w = float(TOPOLOGY_MANIFEST["bus"]["total_power_cap_w"])
    total_power = frame.get("total_power_w")
    if isinstance(total_power, (int, float)) and float(total_power) > cap_w:
        errors.append(
            f"total_power_w ({{float(total_power):.2f}}W) exceeds bus cap ({{cap_w:.2f}}W)"
        )

    circuits_by_id = {{c["id"]: c for c in TOPOLOGY_MANIFEST["circuits"]}}
    loads = frame.get("loads")
    if isinstance(loads, list):
        for idx, item in enumerate(loads):
            if not isinstance(item, dict):
                errors.append(f"loads[{{idx}}] must be a dictionary")
                continue
            lid = item.get("id")
            if lid not in circuits_by_id:
                errors.append(f"Unknown load id '{{lid}}' at loads[{{idx}}]")
                continue
            cfg = circuits_by_id[lid]
            current_a = item.get("current_a")
            if (
                isinstance(current_a, (int, float))
                and item.get("relay_on", True)
                and float(current_a) > float(cfg["max_current_a"])
            ):
                errors.append(
                    f"Load '{{lid}}' current {{float(current_a):.2f}}A exceeds limit {{float(cfg['max_current_a']):.2f}}A"
                )
    elif "loads" in frame:
        errors.append("Field 'loads' must be a list")

    return len(errors) == 0, errors
'''


def generate_json_export(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2)


def export_topology(
    config: PolicyConfig,
    fmt: str,
    *,
    mqtt_site: str = "lab1",
    active_node: str = "esp32-01",
) -> dict[str, Any]:
    normalized_fmt = fmt.strip().lower()
    generated_at = _utc_now_iso()
    manifest = build_topology_manifest(
        config,
        mqtt_site=mqtt_site,
        active_node=active_node,
        generated_at=generated_at,
    )

    if normalized_fmt == "esp32":
        filename = "gridguard_topology.h"
        mime_type = "text/x-c++hdr"
        content = generate_esp32_header(manifest)
    elif normalized_fmt == "python":
        filename = "gridguard_topology.py"
        mime_type = "text/x-python"
        content = generate_python_module(manifest)
    elif normalized_fmt == "json":
        filename = "gridguard_topology.json"
        mime_type = "application/json"
        content = generate_json_export(manifest)
    else:
        raise ValueError(
            f"Unsupported export format '{fmt}'. Expected one of: esp32, python, json"
        )

    return {
        "format": normalized_fmt,
        "filename": filename,
        "mime_type": mime_type,
        "content": content,
        "circuit_count": len(manifest["circuits"]),
        "branch_count": len(manifest["branches"]),
        "generated_at": generated_at,
    }
