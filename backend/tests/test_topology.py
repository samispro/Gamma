from __future__ import annotations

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
        assert data["circuits"][0]["id"] == "load_1"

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
