# GridGuard Evaluation Results

- **Generated At:** `2026-12-04T04:28:44.395504Z`
- **Evaluated Stack:** `SensorSimulator` -> `RollingBaselineAnomalyDetector` -> `AIAgentOrchestrator` (`offline_fallback`) -> `PolicyEngine` -> `ActionGate` -> `CommandDispatcher` -> `RecoveryVerifier`
- **Comparator:** `ThresholdOnlyBaseline` (static threshold checks only)
- **Scenarios Evaluated:** `7` (`normal, overload, rotor_imbalance, overheating, sensor_dropout, network_loss, ambiguous_escalation`)

## Aggregate Comparison Metrics

| Metric | GridGuard Closed-Loop | Threshold-Only Baseline |
|---|---:|---:|
| Fault Detection Rate | 100.0% (6/6) | 83.3% (5/6) |
| Mean Detection Time (fault scenarios) | 0.00 s | 1.20 s |
| Diagnosis Accuracy (all 7 scenarios) | 100.0% (7/7) | 71.4% (5/7) |
| False-Alarm Rate (nominal ticks) | 0.00% (0/98) | 0.00% (0/98) |
| Mean Peak Demand | 74.13 W | 76.34 W |
| Overload Peak Demand | 93.00 W | 108.00 W |
| Recovery Verification Rate (mitigable faults) | 100.0% (3/3) | 0.0% (0/3) |

## Per-Scenario Comparison

| Scenario | Expected | GG Detect Time | Base Detect Time | GG Diagnosis (OK?) | Base Diagnosis (OK?) | GG Peak (W) | Base Peak (W) | GG Verified | Base Verified | GG False Alarms | Base False Alarms |
|---|---|---:|---:|---|---|---:|---:|---|---|---:|---:|
| `normal` | `normal` | N/A | N/A | `normal` (PASS) | `normal` (PASS) | 65.52 | 65.52 | N/A | N/A | 0 | 0 |
| `overload` | `overload` | 0.0s | 1.0s | `overload` (PASS) | `overload` (PASS) | 93.00 | 108.00 | YES | NO | 0 | 0 |
| `rotor_imbalance` | `rotor_imbalance` | 0.0s | 2.0s | `rotor_imbalance` (PASS) | `rotor_imbalance` (PASS) | 69.60 | 70.13 | YES | NO | 0 | 0 |
| `overheating` | `overheating` | 0.0s | 3.0s | `overheating` (PASS) | `overheating` (PASS) | 65.52 | 65.52 | YES | NO | 0 | 0 |
| `sensor_dropout` | `sensor_dropout` | 0.0s | N/A | `sensor_dropout` (PASS) | `normal` (FAIL) | 65.52 | 65.52 | N/A | N/A | 0 | 0 |
| `network_loss` | `network_loss` | 0.0s | 0.0s | `network_loss` (PASS) | `network_loss` (PASS) | 65.52 | 65.52 | N/A | N/A | 0 | 0 |
| `ambiguous_escalation` | `uncertain, escalate` | 0.0s | 0.0s | `uncertain, escalate` (PASS) | `overheating` (FAIL) | 94.20 | 94.20 | N/A | N/A | 0 | 0 |

## Key Analytical Findings

1. **Early Statistical Overload Prevention**: GridGuard's rolling z-score detector identifies the `overload` ramp at the first ramp step (before exceeding the 100 W static policy cap) and sheds `load_4` immediately, capping peak demand lower than `ThresholdOnlyBaseline`.
2. **Sensor Dropout Discrimination**: GridGuard accurately classifies missing temperature and invalid vibration readings as `sensor_dropout` and refrains from blind relay actuation (`0` commands), whereas `ThresholdOnlyBaseline` fails to detect the dropout (`normal`).
3. **Ambiguity & Risk Guardrail**: Under `ambiguous_escalation` (simultaneous high temperature, elevated vibration, and borderline power), GridGuard escalates as `uncertain, escalate` (`high` risk) and executes the deterministic safe-default (`shed_lowest_priority`) on timeout without bypassing policy.
4. **Closed-Loop Recovery Verification**: For mitigable faults (`overload`, `rotor_imbalance`, `overheating`), GridGuard validates post-command telemetry against policy caps and fault recovery targets, achieving 100% verified recovery where `ThresholdOnlyBaseline` provides no post-actuation verification.
