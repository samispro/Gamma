"""Pytest configuration, CLI options, strict markers, and E2E fixtures."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.e2e.harness import (  # noqa: E402
    SITE,
    E2EConfig,
    GridGuardHttpClient,
    MqttProbeClient,
    require_firmware_workspace,
    require_frontend_workspace,
    require_live_backend,
    require_live_mqtt,
)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register GridGuard E2E CLI flags scoped to avoid unit/integration collisions."""
    group = parser.getgroup("gridguard-e2e", "GridGuard opaque-box E2E test options")
    group.addoption(
        "--gridguard-live",
        action="store_true",
        default=os.getenv("GRIDGUARD_E2E_LIVE", "") == "1",
        help="Fail instead of skip when live backend/MQTT/workspace services are unavailable.",
    )
    group.addoption(
        "--gridguard-base-url",
        action="store",
        default=os.getenv("GRIDGUARD_BASE_URL", "http://127.0.0.1:8000"),
        help="Base HTTP URL for live FastAPI backend (default: http://127.0.0.1:8000).",
    )
    group.addoption(
        "--gridguard-mqtt-host",
        action="store",
        default=os.getenv("GRIDGUARD_MQTT_HOST", "127.0.0.1"),
        help="Mosquitto MQTT broker host (default: 127.0.0.1).",
    )
    group.addoption(
        "--gridguard-mqtt-port",
        action="store",
        type=int,
        default=int(os.getenv("GRIDGUARD_MQTT_PORT", "1883")),
        help="Mosquitto MQTT broker port (default: 1883).",
    )
    group.addoption(
        "--gridguard-site",
        action="store",
        default=os.getenv("GRIDGUARD_SITE", SITE),
        help="Canonical MQTT site identifier (default: lab1).",
    )
    group.addoption(
        "--gridguard-backend-dir",
        action="store",
        default=os.getenv("GRIDGUARD_BACKEND_DIR", str(_BACKEND_ROOT)),
        help="Path to backend worktree root.",
    )
    group.addoption(
        "--gridguard-frontend-dir",
        action="store",
        default=os.getenv(
            "GRIDGUARD_FRONTEND_DIR",
            str(_BACKEND_ROOT.parent / "front-end"),
        ),
        help="Path to front-end Next.js worktree root.",
    )
    group.addoption(
        "--gridguard-firmware-dir",
        action="store",
        default=os.getenv(
            "GRIDGUARD_FIRMWARE_DIR",
            str(_BACKEND_ROOT.parent / "hardware-integration"),
        ),
        help="Path to hardware-integration PlatformIO worktree root.",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register all E2E markers so --strict-markers passes without touching pyproject.toml."""
    markers = (
        "tier1: Tier 1 isolated feature coverage tests (F01-F13)",
        "tier2: Tier 2 boundary, negative, and corner-case tests (F01-F13)",
        "tier3: Tier 3 cross-feature pairwise combination tests",
        "tier4: Tier 4 real-world end-to-end scenario and baseline comparison tests",
        "live_backend: Requires live FastAPI backend service",
        "live_mqtt: Requires live Mosquitto MQTT broker",
        "frontend: Inspects or builds Next.js dashboard worktree",
        "firmware: Inspects or builds ESP32 PlatformIO firmware worktree",
        "feature(id): Maps test to requirement feature ID (F01..F13)",
    )
    for marker in markers:
        config.addinivalue_line("markers", marker)


@pytest.fixture(scope="session")
def e2e_config(request: pytest.FixtureRequest) -> E2EConfig:
    """Return frozen E2E configuration resolved from CLI options and env vars."""
    opts = request.config
    return E2EConfig(
        live_mode=bool(opts.getoption("--gridguard-live")),
        base_url=str(opts.getoption("--gridguard-base-url")).rstrip("/"),
        mqtt_host=str(opts.getoption("--gridguard-mqtt-host")),
        mqtt_port=int(opts.getoption("--gridguard-mqtt-port")),
        site=str(opts.getoption("--gridguard-site")),
        backend_dir=Path(str(opts.getoption("--gridguard-backend-dir"))).resolve(),
        frontend_dir=Path(str(opts.getoption("--gridguard-frontend-dir"))).resolve(),
        firmware_dir=Path(str(opts.getoption("--gridguard-firmware-dir"))).resolve(),
    )


@pytest.fixture(scope="session")
def e2e_paths(e2e_config: E2EConfig) -> dict[str, Path]:
    """Return resolved worktree paths for backend, frontend, and firmware."""
    return {
        "backend": e2e_config.backend_dir,
        "frontend": e2e_config.frontend_dir,
        "firmware": e2e_config.firmware_dir,
    }


@pytest.fixture(scope="session")
def backend_client(e2e_config: E2EConfig) -> GridGuardHttpClient:
    """Return an unverified stdlib HTTP client bound to ``e2e_config.base_url``."""
    return GridGuardHttpClient(e2e_config.base_url)


@pytest.fixture(scope="session")
def live_backend(e2e_config: E2EConfig) -> GridGuardHttpClient:
    """Gatekeeper fixture returning a reachable backend HTTP client or skipping/failing."""
    return require_live_backend(e2e_config)


@pytest.fixture(scope="session")
def live_mqtt(e2e_config: E2EConfig) -> MqttProbeClient:
    """Gatekeeper fixture returning a reachable MQTT client or skipping/failing."""
    return require_live_mqtt(e2e_config)


@pytest.fixture(scope="session")
def frontend_workspace(e2e_config: E2EConfig) -> Path:
    """Gatekeeper fixture verifying the Next.js front-end worktree is populated."""
    return require_frontend_workspace(e2e_config)


@pytest.fixture(scope="session")
def firmware_workspace(e2e_config: E2EConfig) -> Path:
    """Gatekeeper fixture verifying the ESP32 PlatformIO firmware worktree."""
    return require_firmware_workspace(e2e_config)
