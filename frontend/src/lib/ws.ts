import { getApiBaseUrl } from "@/lib/api";
import type {
  StreamConnectionStatus,
  StreamEvent,
  StreamTransport,
} from "@/lib/types";

const DEFAULT_INITIAL_DELAY_MS = 1000;
const DEFAULT_MAX_DELAY_MS = 30000;
const DEFAULT_BACKOFF_MULTIPLIER = 2;
const DEFAULT_JITTER_MS = 250;
const DEFAULT_WS_FAILURES_BEFORE_SSE = 2;

const NAMED_SSE_EVENTS = [
  "telemetry",
  "incident",
  "approval",
  "audit",
  "latency",
  "source_changed",
  "topology_updated",
  "anomaly",
  "connected",
  "heartbeat",
] as const;

const KNOWN_EVENT_TYPES = new Set<string>(NAMED_SSE_EVENTS);

function readNonEmptyEnv(value: string | undefined): string | undefined {
  if (!value) return undefined;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : undefined;
}

export function getWsUrl(): string {
  const configured = readNonEmptyEnv(process.env.NEXT_PUBLIC_WS_URL);
  if (configured) {
    return configured.replace(/\/+$/, "");
  }
  const base = getApiBaseUrl();
  const wsBase = base.startsWith("https://")
    ? `wss://${base.slice("https://".length)}`
    : base.startsWith("http://")
      ? `ws://${base.slice("http://".length)}`
      : `ws://${base}`;
  return `${wsBase}/ws/stream`;
}

export function getSseUrl(): string {
  const configured = readNonEmptyEnv(process.env.NEXT_PUBLIC_SSE_URL);
  if (configured) {
    return configured.replace(/\/+$/, "");
  }
  return `${getApiBaseUrl()}/api/stream`;
}

export function normalizeStreamMessage(
  rawInput: unknown,
  fallbackType?: string
): StreamEvent | null {
  if (rawInput === null || rawInput === undefined) return null;

  let parsed: unknown = rawInput;
  if (typeof rawInput === "string") {
    const trimmed = rawInput.trim();
    if (!trimmed) return null;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      return null;
    }
  }

  if (typeof parsed !== "object" || parsed === null) {
    return null;
  }

  const record = parsed as Record<string, unknown>;
  const rawType =
    typeof record.type === "string"
      ? record.type
      : typeof record.event === "string"
        ? record.event
        : fallbackType;

  if (!rawType) return null;
  if (rawType === "ping") {
    return {
      type: "heartbeat",
      ts:
        typeof record.ts === "string" && record.ts
          ? record.ts
          : new Date().toISOString(),
    };
  }
  if (!KNOWN_EVENT_TYPES.has(rawType)) {
    return null;
  }

  const ts =
    typeof record.ts === "string" && record.ts
      ? record.ts
      : new Date().toISOString();
  const data = "data" in record ? record.data : record.payload;

  if (rawType === "heartbeat" || rawType === "connected") {
    if (data !== undefined && typeof data === "object" && data !== null) {
      return {
        type: rawType,
        ts,
        data: data as Record<string, unknown>,
      };
    }
    return { type: rawType, ts };
  }

  if (data === undefined) {
    return null;
  }

  return {
    type: rawType,
    ts,
    data,
  } as StreamEvent;
}

export interface StreamClientOptions {
  wsUrl?: string;
  sseUrl?: string;
  initialDelayMs?: number;
  maxDelayMs?: number;
  backoffMultiplier?: number;
  jitterMs?: number;
  wsFailuresBeforeSseFallback?: number;
  onEvent: (event: StreamEvent) => void;
  onStatusChange?: (
    status: StreamConnectionStatus,
    transport: StreamTransport,
    error?: string
  ) => void;
}

export interface StreamClientStatus {
  status: StreamConnectionStatus;
  transport: StreamTransport;
  reconnectAttempt: number;
}

export class GridGuardStreamClient {
  private readonly wsUrl?: string;
  private readonly sseUrl?: string;
  private readonly initialDelayMs: number;
  private readonly maxDelayMs: number;
  private readonly backoffMultiplier: number;
  private readonly jitterMs: number;
  private readonly wsFailuresBeforeSseFallback: number;
  private readonly onEvent: (event: StreamEvent) => void;
  private readonly onStatusChange?: (
    status: StreamConnectionStatus,
    transport: StreamTransport,
    error?: string
  ) => void;

  private ws: WebSocket | null = null;
  private es: EventSource | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private disposed = true;
  private wsFailureCount = 0;
  private reconnectAttempt = 0;
  private status: StreamConnectionStatus = "disconnected";
  private transport: StreamTransport = "none";
  private sseListenerMap = new Map<string, (event: MessageEvent) => void>();

  constructor(options: StreamClientOptions) {
    this.wsUrl = options.wsUrl;
    this.sseUrl = options.sseUrl;
    this.initialDelayMs = options.initialDelayMs ?? DEFAULT_INITIAL_DELAY_MS;
    this.maxDelayMs = options.maxDelayMs ?? DEFAULT_MAX_DELAY_MS;
    this.backoffMultiplier =
      options.backoffMultiplier ?? DEFAULT_BACKOFF_MULTIPLIER;
    this.jitterMs = options.jitterMs ?? DEFAULT_JITTER_MS;
    this.wsFailuresBeforeSseFallback =
      options.wsFailuresBeforeSseFallback ?? DEFAULT_WS_FAILURES_BEFORE_SSE;
    this.onEvent = options.onEvent;
    this.onStatusChange = options.onStatusChange;
  }

  connect(): void {
    if (!this.disposed && (this.ws || this.es || this.reconnectTimer !== null)) {
      return;
    }

    this.disposed = false;
    this.wsFailureCount = 0;
    this.reconnectAttempt = 0;

    if (typeof WebSocket !== "undefined") {
      this.openWebSocket();
      return;
    }

    if (typeof EventSource !== "undefined") {
      this.openSse();
      return;
    }

    this.setStatus("error", "none", "Neither WebSocket nor EventSource is available");
  }

  disconnect(): void {
    this.disposed = true;
    this.clearReconnectTimer();
    this.closeWebSocket();
    this.closeEventSource();
    this.wsFailureCount = 0;
    this.reconnectAttempt = 0;
    this.setStatus("disconnected", "none");
  }

  getStatus(): StreamClientStatus {
    return {
      status: this.status,
      transport: this.transport,
      reconnectAttempt: this.reconnectAttempt,
    };
  }

  private setStatus(
    status: StreamConnectionStatus,
    transport: StreamTransport,
    error?: string
  ): void {
    this.status = status;
    this.transport = transport;
    this.onStatusChange?.(status, transport, error);
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private computeBackoffDelayMs(attempt: number): number {
    const exp = Math.max(0, attempt - 1);
    const base = Math.min(
      this.maxDelayMs,
      this.initialDelayMs * Math.pow(this.backoffMultiplier, exp)
    );
    const jitter =
      this.jitterMs > 0 ? Math.floor(Math.random() * (this.jitterMs + 1)) : 0;
    return base + jitter;
  }

  private closeWebSocket(): void {
    const socket = this.ws;
    if (!socket) return;
    this.ws = null;
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    socket.onclose = null;
    try {
      socket.close();
    } catch {
      // Ignore close errors during disposal
    }
  }

  private closeEventSource(): void {
    const source = this.es;
    if (!source) return;
    this.es = null;
    source.onopen = null;
    source.onmessage = null;
    source.onerror = null;
    if (typeof source.removeEventListener === "function") {
      for (const [eventName, listener] of this.sseListenerMap.entries()) {
        source.removeEventListener(eventName, listener as EventListener);
      }
    }
    this.sseListenerMap.clear();
    try {
      source.close();
    } catch {
      // Ignore close errors during disposal
    }
  }

  private openWebSocket(): void {
    if (this.disposed) return;
    this.clearReconnectTimer();
    this.closeEventSource();
    this.closeWebSocket();

    const url = this.wsUrl ?? getWsUrl();
    this.setStatus("connecting", "websocket");

    let socket: WebSocket;
    try {
      socket = new WebSocket(url);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "WebSocket creation failed";
      this.handleWsFailure(msg);
      return;
    }

    this.ws = socket;

    socket.onopen = () => {
      if (this.disposed || this.ws !== socket) return;
      this.wsFailureCount = 0;
      this.reconnectAttempt = 0;
      this.setStatus("connected", "websocket");
    };

    socket.onmessage = (event: MessageEvent) => {
      if (this.disposed || this.ws !== socket) return;
      const normalized = normalizeStreamMessage(event.data);
      if (normalized) {
        this.onEvent(normalized);
      }
    };

    socket.onerror = () => {
      if (this.disposed || this.ws !== socket) return;
      this.handleWsFailure("WebSocket connection error");
    };

    socket.onclose = () => {
      if (this.disposed || this.ws !== socket) return;
      this.handleWsFailure("WebSocket connection closed");
    };
  }

  private handleWsFailure(reason: string): void {
    if (this.disposed) return;
    this.closeWebSocket();
    this.wsFailureCount += 1;

    if (
      this.wsFailureCount >= this.wsFailuresBeforeSseFallback &&
      typeof EventSource !== "undefined"
    ) {
      this.openSse();
      return;
    }

    this.reconnectAttempt += 1;
    const delay = this.computeBackoffDelayMs(this.reconnectAttempt);
    this.setStatus("reconnecting", "websocket", reason);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.disposed) {
        this.openWebSocket();
      }
    }, delay);
  }

  private openSse(): void {
    if (this.disposed) return;
    this.clearReconnectTimer();
    this.closeWebSocket();
    this.closeEventSource();

    const url = this.sseUrl ?? getSseUrl();
    this.setStatus("connecting", "sse");

    let source: EventSource;
    try {
      source = new EventSource(url);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "EventSource creation failed";
      this.handleSseFailure(msg);
      return;
    }

    this.es = source;

    source.onopen = () => {
      if (this.disposed || this.es !== source) return;
      this.reconnectAttempt = 0;
      this.setStatus("fallback_sse", "sse");
    };

    source.onmessage = (event: MessageEvent) => {
      if (this.disposed || this.es !== source) return;
      const normalized = normalizeStreamMessage(event.data);
      if (normalized) {
        this.onEvent(normalized);
      }
    };

    if (typeof source.addEventListener === "function") {
      for (const eventName of NAMED_SSE_EVENTS) {
        const listener = (event: MessageEvent) => {
          if (this.disposed || this.es !== source) return;
          const normalized = normalizeStreamMessage(event.data, eventName);
          if (normalized) {
            this.onEvent(normalized);
          }
        };
        this.sseListenerMap.set(eventName, listener);
        source.addEventListener(eventName, listener as EventListener);
      }
    }

    source.onerror = () => {
      if (this.disposed || this.es !== source) return;
      this.handleSseFailure("SSE connection error");
    };
  }

  private handleSseFailure(reason: string): void {
    if (this.disposed) return;
    this.closeEventSource();
    this.reconnectAttempt += 1;
    const delay = this.computeBackoffDelayMs(this.reconnectAttempt);
    this.setStatus("reconnecting", "sse", reason);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.disposed) {
        this.openSse();
      }
    }, delay);
  }
}
