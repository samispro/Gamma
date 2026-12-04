# GridGuard

Sensor data from an ESP32 flows into an LLM agent that decides and acts, for example by reading a classroom or lab environment and triggering alerts, logs and device control.

Python 3.11 backend, MQTT pipeline, safety policy engine, AI diagnostics, simulator, and evaluation suite for **GridGuard**.

## Scope

- FastAPI service (`app/`) with REST and WebSocket/SSE live streams
- MQTT ingestion and command dispatch pipeline (`telemetry`, `ack`, `status`, `cmd`) with source switching between simulator and live ESP32 node
- SQLite persistence (upgradable to PostgreSQL via SQLModel/SQLAlchemy)
- Statistical rolling-baseline anomaly detector across multiple fault classes
- Deterministic YAML policy engine (`config/policy.yaml`) validating all proposed actions
- Free-provider OpenAI-compatible AI agent orchestrator (`groq`, `gemini`, `openrouter`, `ollama`, and `offline` deterministic/replay fallback) using `httpx` with structured JSON outputs, read-only tool calling, and `"uncertain, escalate"` guardrails
- Risk-classed action gate with approval queue, safe-default timeout, recovery verifier, incident reporter, and immutable audit log
- Multi-scenario sensor simulator (`simulator/`) and automated evaluation harness (`eval/results.md`)
- `pytest` unit, integration, and end-to-end test suite (`tests/`)

## Free-Provider AI Configuration

Configure via `.env` (see `.env.example`):

- `LLM_PROVIDER`: `groq` (default), `gemini`, `openrouter`, `ollama`, or `offline`
- `LLM_BASE_URL`: optional override (auto-resolved from provider preset when blank)
- `LLM_API_KEY`: provider API key (leave blank for automatic deterministic `offline_fallback`; not needed for `ollama` or `offline`)
- `LLM_MODEL`: optional model override (auto-resolved from provider preset when blank)
- `LLM_TIMEOUT_S`: HTTP request timeout in seconds (default `15.0`)

Default presets:

| Provider | Base URL | Default Model |
|---|---|---|
| `groq` | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| `openrouter` | `https://openrouter.ai/api/v1` | `meta-llama/llama-3.3-70b-instruct:free` |
| `ollama` | `http://localhost:11434/v1` | `llama3.2` |
| `offline` | *(local deterministic fallback)* | `deterministic-offline-v1` |
