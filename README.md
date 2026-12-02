# GridGuard — Web Dashboard

Next.js operator and judge dashboard for **GridGuard**, an autonomous electrical load governor and machine-health monitor.

## Scope

- Next.js, Tailwind CSS, shadcn/ui, and Recharts operator interface (`src/`)
- Live total power vs. policy cap time-series chart and per-load status cards
- Machine-health vibration RMS and temperature trend charts with anomaly highlights
- Incident feed with diagnoses, confidence scores, evidence timestamps, and reports
- Risk-classed approval queue with Approve/Deny controls and safe-default countdown
- Filterable audit log, command-to-relay latency readout, and active YAML policy view
- Operator console source toggle (simulator vs. live ESP32 load test) and read-only judge mode
