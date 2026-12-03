# GridGuard — Web Dashboard

Next.js 15 operator and read-only judge dashboard for **GridGuard**, an autonomous electrical load governor and machine-health monitor.

## Features

- **Total Power vs. Policy Cap Chart** (`src/components/power-cap-chart.tsx`): Live aggregate 12 V DC bus draw plotted with Recharts against the deterministic policy power cap and quiet-hours ceiling.
- **Per-Load Channel Cards** (`src/components/load-cards.tsx`): Real-time voltage, current, power, relay actuation (`ON` / `OFF`), priority tier (`P1`–`P4`), criticality/sheddability badges, and local hardware safety trip alerts across all 4 loads.
- **Machine-Health Trends** (`src/components/machine-health-charts.tsx`): MPU6050 FFT vibration RMS/peak/dominant frequency and DS18B20 temperature trends with warning/critical thresholds and anomaly markers.
- **Incident Feed & AI Diagnoses** (`src/components/incident-feed.tsx`): Structured diagnosis labels (`overload`, `rotor_imbalance`, `overheating`, `sensor_dropout`, `network_loss`, `uncertain, escalate`), confidence score, agent mode (`groq` / `gemini` / `openrouter` / `ollama` / `offline_fallback`), evidence timestamps, recovery verification badge, and expandable Markdown incident reports.
- **Risk-Classed Approval Queue** (`src/components/approval-queue.tsx`): Medium- and high-risk actions with `Approve` / `Deny` controls, policy validation status, live safe-default timeout countdown, and safe-default action indicator.
- **Filterable Audit Log & Command-to-Relay Latency** (`src/components/audit-log.tsx`): Filterable by event type, severity, source, and text search, alongside latest/average/P95 command-to-relay acknowledgement latency readouts.
- **Deterministic Policy View** (`src/components/policy-view.tsx`): Read-only display of total power cap, quiet-hours schedule, load priority/current-limit matrix, sensor thresholds, and approval safe-default timeout.
- **Operator Console & Source Toggle** (`src/components/operator-console.tsx`): Switch active telemetry and control between the multi-scenario simulator (`sim-01`) and live ESP32 node (`esp32-01`), and trigger scripted scenarios (`normal`, `overload`, `rotor_imbalance`, `overheating`, `sensor_dropout`, `network_loss`, `ambiguous_escalation`).
- **Strict Read-Only Judge Mode** (`/?mode=judge` and `/judge`): Omits all interactive control elements (`Approve`, `Deny`, `Simulator`/`Live ESP32` toggle, scenario runner, audit filters, and refresh buttons) from the DOM while preserving all live visualizations.
- **Explicit Disconnected State**: Connects to the FastAPI backend via REST, WebSocket (`/ws/stream`), and automatic SSE fallback (`/api/stream`). When the backend is offline, displays an explicit disconnected banner and awaiting-telemetry state with zero synthetic/mock live telemetry.

## Prerequisites

- Node.js `>= 20` (tested on Node `v24.18.0`)
- npm `>= 10`
- Running GridGuard FastAPI backend (default `http://localhost:8000`)

## Environment Variables

Copy `.env.example` to `.env.local` and adjust endpoints if your backend runs on a non-default host or port:

```bash
cp .env.example .env.local
```

| Variable | Default | Description |
| --- | --- | --- |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | Base URL for GridGuard REST API calls |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | Fallback base URL if `NEXT_PUBLIC_API_URL` is unset |
| `NEXT_PUBLIC_WS_URL` | `ws://localhost:8000/ws/stream` | Primary WebSocket live event stream URL |
| `NEXT_PUBLIC_SSE_URL` | `http://localhost:8000/api/stream` | Automatic SSE fallback stream URL |
| `NEXT_PUBLIC_DEFAULT_SITE` | `lab1` | Default site identifier |
| `NEXT_PUBLIC_POLL_INTERVAL_MS` | `2000` | Background REST synchronization interval in milliseconds |

## Local Development

```bash
npm install
npm run dev
```

Open:
- Operator Console: `http://localhost:3000`
- Read-Only Judge Mode (query parameter): `http://localhost:3000/?mode=judge`
- Read-Only Judge Mode (dedicated route): `http://localhost:3000/judge`

## Verification Commands

```bash
npx tsc --noEmit
npm test
npm run build
npm run lint
```

## Architecture Overview

- `src/app/layout.tsx` & `src/app/globals.css`: App Router root layout, metadata, and Tailwind/shadcn CSS theme tokens.
- `src/app/page.tsx`: Dynamic entry route parsing `?mode=judge`.
- `src/app/judge/page.tsx`: Dedicated read-only Judge Mode route.
- `src/components/dashboard-shell.tsx`: Main dashboard orchestrator combining REST polling, WS/SSE streaming, operator mutations, disconnected state handling, and strict Judge Mode rendering.
- `src/lib/types.ts`: Shared TypeScript contracts aligned with the backend API and MQTT schemas.
- `src/lib/api.ts`: Typed REST client for `/api/*` endpoints with strict error propagation.
- `src/lib/ws.ts`: Reconnecting WebSocket client with exponential backoff and automatic SSE fallback.
- `src/__tests__/`: Vitest + React Testing Library unit and integration test suite.
