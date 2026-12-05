export type TelemetrySource = "simulator" | "esp32";

export type LoadStatus =
  | "off"
  | "on"
  | "ok"
  | "shed"
  | "tripped_over_current"
  | "tripped_over_temp"
  | "comm_loss_shed"
  | "sensor_error"
  | "unknown";

export type DiagnosisLabel =
  | "normal"
  | "overload"
  | "rotor_imbalance"
  | "overheating"
  | "sensor_dropout"
  | "network_loss"
  | "uncertain, escalate";

export type CommandAction =
  | "shed_load"
  | "restore_load"
  | "emergency_cutoff"
  | "ping";

export type AckStatus =
  | "ok"
  | "rejected_expired"
  | "rejected_invalid"
  | "local_safety_override"
  | "error";

export type RiskLevel = "low" | "medium" | "high";

export type ApprovalStatus =
  | "pending"
  | "approved"
  | "denied"
  | "auto_approved"
  | "expired"
  | "executed";

export type AuditSeverity = "info" | "warning" | "critical" | "error";

export type AgentMode =
  | "groq"
  | "gemini"
  | "openrouter"
  | "ollama"
  | "offline_fallback";

export type RecoveryStatus =
  | "pending"
  | "verified"
  | "failed"
  | "not_applicable";

export type SimulatorScenario =
  | "normal"
  | "overload"
  | "rotor_imbalance"
  | "overheating"
  | "sensor_dropout"
  | "network_loss"
  | "ambiguous_escalation";

export interface VibrationReading {
  rms_g: number;
  peak_g: number;
  dominant_freq_hz: number;
  sample_rate_hz: number;
  valid: boolean;
}

export interface LocalSafetyState {
  tripped: boolean;
  reason: string;
}

export interface LoadTelemetry {
  id: string;
  name: string;
  priority: number;
  voltage_v: number;
  current_a: number;
  power_w: number;
  relay_on: boolean;
  status: LoadStatus;
  max_current_a?: number;
  critical?: boolean;
  sheddable?: boolean;
}

export interface LoadState extends LoadTelemetry {
  load_id?: string;
  source?: TelemetrySource;
  node?: string;
  max_current_a: number;
  critical: boolean;
  sheddable: boolean;
  updated_at?: string | null;
}

export interface TelemetryPayload {
  id?: number;
  schema_version: string;
  site: string;
  node: string;
  source: TelemetrySource;
  ts: string;
  epoch_ms: number;
  seq: number;
  buffered: boolean;
  total_power_w: number;
  bus_voltage_v: number;
  temperature_c: number | null;
  vibration: VibrationReading;
  loads: LoadTelemetry[];
  local_safety: LocalSafetyState;
  anomaly_detected?: boolean;
  anomaly_flags?: string[];
  anomaly_diagnosis?: DiagnosisLabel | string;
  anomaly_severity?: AuditSeverity | string;
  anomaly?: Record<string, unknown>;
  power_cap_w?: number;
  quiet_hours_active?: boolean;
}

export interface MachineHealthPoint {
  ts: string;
  epoch_ms: number;
  vibration_rms_g: number;
  vibration_peak_g: number;
  dominant_freq_hz: number;
  vibration_valid: boolean;
  temperature_c: number | null;
  anomaly: boolean;
  anomaly_reason?: string | null;
  diagnosis?: DiagnosisLabel | null;
}

export interface Incident {
  id: string;
  created_at: string;
  updated_at?: string | null;
  site: string;
  node: string;
  source: TelemetrySource;
  status: "open" | "mitigating" | "resolved" | "escalated";
  diagnosis: DiagnosisLabel;
  confidence: number;
  evidence_timestamps: string[];
  recommended_action: CommandAction | "none";
  target_load_id: string | null;
  reasoning: string;
  mode: AgentMode;
  recovery_status: RecoveryStatus;
  recovery_detail?: string | null;
  report_markdown: string;
  summary?: string;
}

export interface ApprovalItem {
  id: string;
  incident_id: string | null;
  created_at: string;
  expires_at: string;
  remaining_seconds?: number;
  risk_level: RiskLevel;
  action: CommandAction;
  target_load_id: string | null;
  target_load_name?: string | null;
  reason: string;
  diagnosis?: DiagnosisLabel | null;
  confidence?: number | null;
  safe_default_action: string;
  status: ApprovalStatus;
  decided_at?: string | null;
  decided_by?: string | null;
  policy_validated: boolean;
  policy_note?: string | null;
}

export interface ApprovalDecisionResponse {
  approval: ApprovalItem;
  command_dispatched?: boolean;
  cmd_id?: string | null;
  message?: string;
}

export interface AuditLogEntry {
  id: string | number;
  ts: string;
  epoch_ms?: number;
  event_type: string;
  severity: AuditSeverity;
  source: TelemetrySource | "system" | "operator" | "agent" | "policy";
  node?: string | null;
  actor?: string | null;
  summary: string;
  details?: Record<string, unknown> | null;
  incident_id?: string | null;
  approval_id?: string | null;
  cmd_id?: string | null;
  latency_ms?: number | null;
}

export interface AuditQueryParams {
  event_type?: string;
  severity?: AuditSeverity | "all";
  source?: string;
  search?: string;
  limit?: number;
  offset?: number;
}

export interface LatencySample {
  cmd_id: string;
  action: CommandAction;
  target_load_id: string | null;
  node: string;
  source: TelemetrySource;
  dispatched_at: string;
  acked_at: string | null;
  latency_ms: number | null;
  ack_status: AckStatus | "pending" | "timeout";
}

export interface LatencyMetrics {
  latest_ms: number | null;
  avg_ms: number | null;
  p95_ms: number | null;
  min_ms?: number | null;
  max_ms?: number | null;
  sample_count: number;
  samples?: LatencySample[];
  updated_at?: string | null;
}

export interface QuietHoursPolicy {
  enabled: boolean;
  start: string;
  end: string;
  timezone: string;
  power_cap_w: number;
  restricted_loads: string[];
  active_now?: boolean;
}

export interface LoadPolicyConfig {
  id: string;
  name: string;
  priority: number;
  max_current_a: number;
  sheddable: boolean;
  critical: boolean;
}

export interface PolicyThresholds {
  temperature_warn_c: number;
  temperature_critical_c: number;
  vibration_rms_warn_g: number;
  vibration_rms_critical_g: number;
  sensor_dropout_timeout_s: number;
  network_loss_timeout_s: number;
}

export interface ApprovalPolicyConfig {
  timeout_seconds: number;
  safe_default_action: string;
}

export interface PolicyConfig {
  total_power_cap_w: number;
  quiet_hours: QuietHoursPolicy;
  loads: LoadPolicyConfig[];
  thresholds: PolicyThresholds;
  approval: ApprovalPolicyConfig;
  effective_power_cap_w?: number;
}

export interface PolicyApiEnvelope {
  policy: PolicyConfig;
  quiet_hours_active?: boolean;
  effective_power_cap_w?: number;
}

export interface SourceState {
  source: TelemetrySource;
  active_node: string;
  node?: string;
  available_sources?: TelemetrySource[] | string[];
  mqtt_site?: string;
  esp32_online?: boolean;
  simulator_running?: boolean;
  updated_at?: string | null;
}

export interface SimulatorScenarioResponse {
  scenario: SimulatorScenario;
  source: TelemetrySource;
  node: string;
  started_at: string;
  status: string;
  message?: string;
}

export interface HealthResponse {
  status: "ok" | "degraded" | "error";
  service?: string;
  version?: string;
  app_env?: string;
  db_connected?: boolean;
  database_ok?: boolean;
  db_ok?: boolean;
  mqtt_connected?: boolean;
  policy_loaded?: boolean;
  uptime_s?: number;
  active_source?: TelemetrySource;
  active_node?: string;
  timestamp?: string;
  ts?: string;
}

export type StreamTransport = "websocket" | "sse" | "none";

export type StreamConnectionStatus =
  | "connecting"
  | "connected"
  | "fallback_sse"
  | "reconnecting"
  | "disconnected"
  | "error";

export type StreamEvent =
  | { type: "telemetry"; ts: string; data: TelemetryPayload }
  | { type: "incident"; ts: string; data: Incident }
  | { type: "approval"; ts: string; data: ApprovalItem }
  | { type: "audit"; ts: string; data: AuditLogEntry }
  | { type: "latency"; ts: string; data: LatencyMetrics }
  | { type: "source_changed"; ts: string; data: SourceState }
  | { type: "topology_updated"; ts: string; data: TopologyResponse }
  | { type: "anomaly"; ts: string; data: Record<string, unknown> }
  | { type: "connected"; ts: string; data?: Record<string, unknown> }
  | { type: "heartbeat"; ts: string; data?: Record<string, unknown> };

export interface BranchNode {
  id: string;
  name: string;
  parent_id: string;
  max_power_w: number;
  color: string;
}

export interface TopologyEdge {
  from: string;
  to: string;
  kind: "branch" | "circuit";
}

export interface CircuitNode {
  id: string;
  name: string;
  priority: number;
  max_current_a: number;
  sheddable: boolean;
  critical: boolean;
  bus_branch: string;
  branch_id?: string;
  parent_id?: string;
  gpio_pin: string;
  ina219_addr: string;
  source: TelemetrySource | string;
  node: string;
  voltage_v: number;
  current_a: number;
  power_w: number;
  relay_on: boolean;
  status: string;
}

export interface TopologyBus {
  id: string;
  label: string;
  total_power_cap_w: number;
  effective_power_cap_w: number;
  quiet_hours_active: boolean;
  bus_voltage_v: number;
  total_power_w: number;
  active_source: TelemetrySource | string;
  active_node: string;
}

export interface TopologyResponse {
  bus: TopologyBus;
  count: number;
  circuits: CircuitNode[];
  branches?: BranchNode[];
  edges?: TopologyEdge[];
}

export interface BranchCreateInput {
  id: string;
  name: string;
  parent_id: string;
  max_power_w: number;
  color: string;
}

export interface CircuitCreateInput {
  id: string;
  name: string;
  priority: number;
  max_current_a: number;
  sheddable: boolean;
  critical: boolean;
  bus_branch: string;
  branch_id?: string;
  parent_id?: string;
  gpio_pin: string;
  ina219_addr: string;
}

export type CircuitUpdateInput = Partial<Omit<CircuitCreateInput, "id">> & {
  branch_id?: string;
  parent_id?: string;
};

export type TopologyExportFormat = "esp32" | "python" | "json";

export interface TopologyExportResponse {
  format: TopologyExportFormat;
  filename: string;
  mime_type: string;
  content: string;
  circuit_count: number;
  branch_count: number;
  generated_at: string;
}

export interface CircuitTopologyProps {
  topology: TopologyResponse | null;
  loads: LoadState[];
  latestTelemetry: TelemetryPayload | null;
  policy: PolicyConfig | null;
  sourceState: SourceState | null;
  judgeMode: boolean;
  busy?: boolean;
  onAddCircuit?: (input: CircuitCreateInput) => Promise<void> | void;
  onUpdateCircuit?: (
    loadId: string,
    patch: CircuitUpdateInput
  ) => Promise<void> | void;
  onRemoveCircuit?: (loadId: string) => Promise<void> | void;
  onAddBranch?: (input: BranchCreateInput) => Promise<void> | void;
  onRemoveBranch?: (branchId: string) => Promise<void> | void;
  onExportTopology?: (
    format: TopologyExportFormat
  ) => Promise<TopologyExportResponse>;
}

export interface AutomationFlowProps {
  latestTelemetry: TelemetryPayload | null;
  policy: PolicyConfig | null;
  incidents: Incident[];
  approvals: ApprovalItem[];
  auditEntries: AuditLogEntry[];
  latency: LatencyMetrics | null;
  sourceState: SourceState | null;
  streamStatus: StreamConnectionStatus;
}

export interface PowerCapChartProps {
  history: TelemetryPayload[];
  policy: PolicyConfig | null;
  latest: TelemetryPayload | null;
}

export interface LoadCardsProps {
  loads: LoadState[];
  latestTelemetry: TelemetryPayload | null;
  policyLoads?: LoadPolicyConfig[];
}

export interface MachineHealthChartsProps {
  history: TelemetryPayload[];
  incidents: Incident[];
  thresholds?: PolicyThresholds | null;
}

export interface IncidentFeedProps {
  incidents: Incident[];
  selectedIncidentId?: string | null;
  judgeMode: boolean;
}

export interface ApprovalQueueProps {
  approvals: ApprovalItem[];
  judgeMode: boolean;
  pendingActionId?: string | null;
  onApprove?: (id: string) => Promise<void> | void;
  onDeny?: (id: string) => Promise<void> | void;
}

export interface AuditLogProps {
  entries: AuditLogEntry[];
  latency: LatencyMetrics | null;
  judgeMode: boolean;
  filters?: AuditQueryParams;
  onFiltersChange?: (next: AuditQueryParams) => void;
}

export interface PolicyViewProps {
  policy: PolicyConfig | null;
}

export interface OperatorConsoleProps {
  sourceState: SourceState | null;
  health: HealthResponse | null;
  streamStatus: StreamConnectionStatus;
  streamTransport: StreamTransport;
  judgeMode: boolean;
  busy?: boolean;
  activeScenario?: SimulatorScenario | null;
  onSourceChange?: (source: TelemetrySource) => Promise<void> | void;
  onTriggerScenario?: (scenario: SimulatorScenario) => Promise<void> | void;
}

export type DashboardPageSection =
  | "overview"
  | "topology"
  | "automation"
  | "health"
  | "governance";

export interface DashboardShellProps {
  initialJudgeMode?: boolean;
  lockedJudgeRoute?: boolean;
  initialSection?: DashboardPageSection;
}
