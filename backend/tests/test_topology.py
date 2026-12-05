from __future__ import annotations

import json
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_client(tmp_path: Path) -> TestClient:
    src_policy = Path(__file__).resolve().parent.parent / "config" / "policy.yaml"
    dst_policy = tmp_path / "policy.yaml"
    shutil.copyfile(src_policy, dst_policy)
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'topology.db'}",
        policy_path=str(dst_policy),
        mqtt_enabled=False,
        llm_provider="offline",
        llm_api_key="",
    )
    app = create_app(settings=settings)
    return TestClient(app)


def test_topology_crud_and_persistence(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.get("/api/topology")
        assert res.status_code == 200
        data = res.json()
        assert data["count"] == 4
        assert data["bus"]["id"] == "main_bus"
        assert len(data["branches"]) == 4
        assert data["circuits"][0]["id"] == "load_1"
        assert data["circuits"][0]["branch_id"] == "thermal_bus"
        assert data["circuits"][0]["parent_id"] == "thermal_bus"
        assert len(data["edges"]) == 8  # 4 branches + 4 circuits

        add_res = client.post(
            "/api/topology/circuits",
            json={
                "id": "load_5",
                "name": "Coolant Pump",
                "priority": 5,
                "max_current_a": 2.2,
                "sheddable": True,
                "critical": False,
                "bus_branch": "Cooling Bus",
                "gpio_pin": "GPIO32",
                "ina219_addr": "0x46",
            },
        )
        assert add_res.status_code == 201
        added = add_res.json()
        assert added["count"] == 5
        ids = [c["id"] for c in added["circuits"]]
        assert "load_5" in ids

        dup_res = client.post(
            "/api/topology/circuits",
            json={
                "id": "load_5",
                "name": "Duplicate",
                "priority": 6,
                "max_current_a": 1.0,
            },
        )
        assert dup_res.status_code == 409

        del_res = client.delete("/api/topology/circuits/load_5")
        assert del_res.status_code == 200
        assert del_res.json()["count"] == 4

        missing_res = client.delete("/api/topology/circuits/does_not_exist")
        assert missing_res.status_code == 404


def test_topology_branch_crud_and_safe_reroute(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        # Create custom top-level branch
        b1_res = client.post(
            "/api/topology/branches",
            json={
                "id": "telemetry_bus",
                "name": "Telemetry Bus",
                "parent_id": "main_bus",
                "max_power_w": 25.0,
                "color": "#22D3EE",
            },
        )
        assert b1_res.status_code == 201
        b1_data = b1_res.json()
        branch_ids = [b["id"] for b in b1_data["branches"]]
        assert "telemetry_bus" in branch_ids
        assert {"from": "main_bus", "to": "telemetry_bus", "kind": "branch"} in b1_data["edges"]

        # Create nested sub-branch under telemetry_bus
        b2_res = client.post(
            "/api/topology/branches",
            json={
                "id": "sensor_sub_bus",
                "name": "Sensor Sub-Bus",
                "parent_id": "telemetry_bus",
                "max_power_w": 15.0,
                "color": "#34D399",
            },
        )
        assert b2_res.status_code == 201
        assert {
            "from": "telemetry_bus",
            "to": "sensor_sub_bus",
            "kind": "branch",
        } in b2_res.json()["edges"]

        # Duplicate branch ID -> 409
        dup_branch = client.post(
            "/api/topology/branches",
            json={"id": "telemetry_bus", "name": "Dup"},
        )
        assert dup_branch.status_code == 409

        # Invalid parent -> 400
        bad_parent = client.post(
            "/api/topology/branches",
            json={"id": "orphan_bus", "name": "Orphan", "parent_id": "missing_bus"},
        )
        assert bad_parent.status_code == 400

        # Attach a new circuit to telemetry_bus
        c_res = client.post(
            "/api/topology/circuits",
            json={
                "id": "load_telemetry",
                "name": "Telemetry Gateway",
                "priority": 5,
                "max_current_a": 1.5,
                "branch_id": "telemetry_bus",
                "gpio_pin": "GPIO33",
                "ina219_addr": "0x47",
            },
        )
        assert c_res.status_code == 201
        c_item = next(c for c in c_res.json()["circuits"] if c["id"] == "load_telemetry")
        assert c_item["branch_id"] == "telemetry_bus"
        assert c_item["parent_id"] == "telemetry_bus"
        assert c_item["bus_branch"] == "Telemetry Bus"

        # Delete telemetry_bus -> child sub-branch & child circuit must reroute safely to main_bus
        del_res = client.delete("/api/topology/branches/telemetry_bus")
        assert del_res.status_code == 200
        after = del_res.json()
        assert "telemetry_bus" not in [b["id"] for b in after["branches"]]
        sub_branch = next(b for b in after["branches"] if b["id"] == "sensor_sub_bus")
        assert sub_branch["parent_id"] == "main_bus"
        rerouted_circuit = next(c for c in after["circuits"] if c["id"] == "load_telemetry")
        assert rerouted_circuit["branch_id"] == "main_bus"
        assert rerouted_circuit["parent_id"] == "main_bus"
        assert rerouted_circuit["bus_branch"] == "Main Bus"

        # Deleting missing branch -> 404
        assert client.delete("/api/topology/branches/nonexistent").status_code == 404


def test_topology_circuit_patch_and_reroute(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        patch_res = client.patch(
            "/api/topology/circuits/load_4",
            json={
                "name": "Studio Floodlight",
                "priority": 2,
                "max_current_a": 2.8,
                "branch_id": "aux_bus",
                "gpio_pin": "GPIO15",
                "ina219_addr": "0x48",
                "critical": True,
            },
        )
        assert patch_res.status_code == 200
        topo = patch_res.json()
        updated = next(c for c in topo["circuits"] if c["id"] == "load_4")
        assert updated["name"] == "Studio Floodlight"
        assert updated["priority"] == 2
        assert updated["max_current_a"] == 2.8
        assert updated["branch_id"] == "aux_bus"
        assert updated["parent_id"] == "aux_bus"
        assert updated["bus_branch"] == "Aux Bus"
        assert updated["gpio_pin"] == "GPIO15"
        assert updated["ina219_addr"] == "0x48"
        assert updated["critical"] is True
        assert updated["sheddable"] is False
        assert {"from": "aux_bus", "to": "load_4", "kind": "circuit"} in topo["edges"]

        # Error cases
        assert client.patch("/api/topology/circuits/unknown", json={"name": "X"}).status_code == 404
        assert (
            client.patch("/api/topology/circuits/load_4", json={"branch_id": "no_such_branch"}).status_code
            == 400
        )
        assert (
            client.patch("/api/topology/circuits/load_4", json={"parent_id": "load_4"}).status_code
            == 400
        )


def test_topology_export_formats(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        # 1. ESP32 C++ header export
        esp_res = client.get("/api/topology/export?format=esp32")
        assert esp_res.status_code == 200
        esp_data = esp_res.json()
        assert esp_data["format"] == "esp32"
        assert esp_data["filename"] == "gridguard_topology.h"
        assert esp_data["circuit_count"] == 4
        assert esp_data["branch_count"] == 4
        assert esp_data["generated_at"]
        cpp = esp_data["content"]
        for expected_symbol in (
            "namespace gridguard::topology",
            "kNumLoads = 4",
            "kLoadIds",
            "kLoadNames",
            "kLoadPriorities",
            "kLoadMaxCurrentA",
            "kLoadCritical",
            "kLoadSheddable",
            "kRelayPins",
            "kIna219Addrs",
            "kLoadBranches",
            "kLoadParents",
            "kCommandTopic",
            "kAckTopic",
            "kStatusTopic",
            "/cmd\"",
            "VibrationSample",
            "local_safety",
            "buildTopologyTelemetryJson",
            "populateTopologyTelemetry",
        ):
            assert expected_symbol in cpp
        assert "/commands" not in cpp

        # 2. Python standalone module export (compile + exec verified)
        py_res = client.get("/api/topology/export?format=python")
        assert py_res.status_code == 200
        py_data = py_res.json()
        assert py_data["format"] == "python"
        assert py_data["filename"] == "gridguard_topology.py"
        code = compile(py_data["content"], py_data["filename"], "exec")
        namespace: dict[str, object] = {}
        exec(code, namespace)  # noqa: S102
        manifest = namespace["get_topology_manifest"]()  # type: ignore[operator]
        assert len(manifest["circuits"]) == 4
        assert len(manifest["branches"]) == 4
        route = namespace["route_circuit"]("load_1")  # type: ignore[operator]
        assert route == ["main_bus", "thermal_bus", "load_1"]

        validate_fn = namespace["validate_telemetry_frame"]  # type: ignore[operator]
        ok, errs = validate_fn(
            {
                "site": "site-a",
                "node": "esp32-01",
                "total_power_w": 42.0,
                "bus_voltage_v": 12.1,
                "loads": [{"id": "load_1", "current_a": 1.2, "relay_on": True}],
            }
        )
        assert ok is True
        assert errs == []

        ok_bad, errs_bad = validate_fn(
            {
                "site": "site-a",
                "node": "esp32-01",
                "total_power_w": 150.0,
                "bus_voltage_v": 12.1,
                "loads": [{"id": "load_1", "current_a": 9.5, "relay_on": True}],
            }
        )
        assert ok_bad is False
        assert len(errs_bad) == 2

        # 3. JSON manifest export (json.loads verified)
        json_res = client.get("/api/topology/export?format=json")
        assert json_res.status_code == 200
        json_data = json_res.json()
        assert json_data["format"] == "json"
        assert json_data["filename"] == "gridguard_topology.json"
        parsed = json.loads(json_data["content"])
        assert parsed["schema_version"] == "1.0"
        assert parsed["bus"]["id"] == "main_bus"
        assert len(parsed["branches"]) == 4
        assert len(parsed["circuits"]) == 4
        assert len(parsed["edges"]) == 8
        assert "telemetry" in parsed["mqtt_topics"]
        assert "cmd" in parsed["mqtt_topics"]
        assert parsed["mqtt_topics"]["cmd"].endswith("/cmd")

        # 4. Unsupported format -> 400
        bad_res = client.get("/api/topology/export?format=rust")
        assert bad_res.status_code == 400
