# GridGuard — Backend, Policy Engine, AI Agent & Evaluation

Python 3.11 backend, MQTT pipeline, safety policy engine, AI diagnostics, simulator, and evaluation suite for **GridGuard**.

## Scope

- FastAPI service (`app/`) with REST and WebSocket/SSE live streams
- MQTT ingestion and command dispatch pipeline (`telemetry`, `ack`, `status`, `cmd`) with source switching between simulator and live ESP32 node
- SQLite persistence (upgradable to PostgreSQL via SQLModel/SQLAlchemy)
- Statistical rolling-baseline anomaly detector across multiple fault classes
- Deterministic YAML policy engine (`config/policy.yaml`) validating all proposed actions
- Anthropic SDK AI agent orchestrator with structured JSON outputs, tool calling, and deterministic offline/replay fallback
- Risk-classed action gate with approval queue, safe-default timeout, recovery verifier, incident reporter, and immutable audit log
- Multi-scenario sensor simulator (`simulator/`) and automated evaluation harness (`eval/results.md`)
- `pytest` unit, integration, and end-to-end test suite (`tests/`)
