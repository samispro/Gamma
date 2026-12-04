from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt
import yaml

from app.schemas import (
    AckPayload,
    AckStatus,
    CommandAction,
    CommandPayload,
    LoadPolicyConfig,
    LoadTelemetryPayload,
    LocalSafetyPayload,
    NodeStatusPayload,
    PolicyConfig,
    SourceType,
    TelemetryPayload,
    VibrationPayload,
)
from simulator.scenarios import (
    SCENARIO_PROFILES,
    compute_fault_readings,
    compute_nominal_readings,
    validate_scenario_name,
)

logger = logging.getLogger("gridguard.simulator")


def _epoch_ms_to_iso(epoch_ms: int) -> str:
    dt = datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _default_policy_config() -> PolicyConfig:
    return PolicyConfig(
        total_power_cap_w=100.0,
        loads=[
            LoadPolicyConfig(
                id="load_1",
                name="Cooling Fan",
                priority=1,
                max_current_a=2.5,
                sheddable=False,
                critical=True,
            ),
            LoadPolicyConfig(
                id="load_2",
                name="Primary Motor",
                priority=2,
                max_current_a=4.0,
                sheddable=True,
                critical=False,
            ),
            LoadPolicyConfig(
                id="load_3",
                name="Aux Heater",
                priority=3,
                max_current_a=3.5,
                sheddable=True,
                critical=False,
            ),
            LoadPolicyConfig(
                id="load_4",
                name="Workshop Lamp",
                priority=4,
                max_current_a=2.0,
                sheddable=True,
                critical=False,
            ),
        ],
    )


def _load_policy_config(
    policy_config: PolicyConfig | None = None,
    policy_path: str | Path | None = None,
) -> PolicyConfig:
    if policy_config is not None:
        return policy_config
    candidate = Path(policy_path or os.getenv("POLICY_PATH", "config/policy.yaml"))
    if candidate.exists():
        with candidate.open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        return PolicyConfig.model_validate(raw)
    return _default_policy_config()


class SensorSimulator:
    """Multi-scenario GridGuard electrical & machine-health sensor simulator.

    Supports both deterministic in-memory stepping (for tests and evaluation)
    and live MQTT publication/subscription against Mosquitto.
    """

    def __init__(
        self,
        *,
        site: str = "lab1",
        node: str = "sim-01",
        scenario: str = "normal",
        policy_config: PolicyConfig | None = None,
        policy_path: str | Path | None = None,
        warmup_ticks: int = 12,
        interval_s: float = 1.0,
        outage_ticks: int | None = None,
        start_epoch_ms: int = 1_700_000_000_000,
        buffer_capacity: int = 120,
    ) -> None:
        self.site = site
        self.node = node
        self.policy = _load_policy_config(policy_config=policy_config, policy_path=policy_path)
        self._load_configs: list[LoadPolicyConfig] = sorted(
            self.policy.loads, key=lambda item: item.priority
        )
        if not self._load_configs:
            self._load_configs = _default_policy_config().loads
        self._loads_by_id: dict[str, LoadPolicyConfig] = {
            item.id: item for item in self._load_configs
        }

        self._lock = threading.RLock()
        self._default_warmup_ticks = max(0, int(warmup_ticks))
        self.interval_s = max(0.05, float(interval_s))
        self._default_outage_ticks = outage_ticks
        self._start_epoch_ms = int(start_epoch_ms)

        self._buffer: deque[TelemetryPayload] = deque(maxlen=max(1, int(buffer_capacity)))
        self._pending_statuses: deque[NodeStatusPayload] = deque()

        self._scenario: str = validate_scenario_name(scenario)
        self._tick: int = 0
        self._seq: int = 0
        self._fault_start_tick: int = self._default_warmup_ticks
        self._last_epoch_ms: int = self._start_epoch_ms - int(self.interval_s * 1000)
        self._current_temp_c: float = 29.0
        self._relay_states: dict[str, bool] = {}
        self._load_statuses: dict[str, str] = {}
        self._local_safety_tripped: bool = False
        self._local_safety_reason: str = ""
        self._online: bool = True
        self._offline_emitted: bool = False
        self._latest_telemetry: TelemetryPayload | None = None
        self._mqtt_client: mqtt.Client | None = None
        self._stop_event = threading.Event()

        self.reset(scenario=self._scenario, warmup_ticks=self._default_warmup_ticks)

    @property
    def scenario(self) -> str:
        with self._lock:
            return self._scenario

    @property
    def tick(self) -> int:
        with self._lock:
            return self._tick

    @property
    def relay_states(self) -> dict[str, bool]:
        with self._lock:
            return dict(self._relay_states)

    @property
    def online(self) -> bool:
        with self._lock:
            return self._online

    @property
    def latest_telemetry(self) -> TelemetryPayload | None:
        with self._lock:
            return self._latest_telemetry

    @property
    def local_safety(self) -> LocalSafetyPayload:
        with self._lock:
            return LocalSafetyPayload(
                tripped=self._local_safety_tripped,
                reason=self._local_safety_reason,
            )

    def reset(
        self,
        scenario: str | None = None,
        *,
        warmup_ticks: int | None = None,
        start_epoch_ms: int | None = None,
    ) -> None:
        with self._lock:
            if scenario is not None:
                self._scenario = validate_scenario_name(scenario)
            if warmup_ticks is not None:
                self._default_warmup_ticks = max(0, int(warmup_ticks))
            if start_epoch_ms is not None:
                self._start_epoch_ms = int(start_epoch_ms)

            self._tick = 0
            self._seq = 0
            self._fault_start_tick = self._default_warmup_ticks
            self._last_epoch_ms = self._start_epoch_ms - int(self.interval_s * 1000)
            self._current_temp_c = 29.0
            self._relay_states = {cfg.id: True for cfg in self._load_configs}
            self._load_statuses = {cfg.id: "on" for cfg in self._load_configs}
            self._local_safety_tripped = False
            self._local_safety_reason = ""
            self._online = True
            self._offline_emitted = False
            self._latest_telemetry = None
            self._buffer.clear()
            self._pending_statuses.clear()

    def set_scenario(
        self,
        scenario: str,
        *,
        skip_warmup: bool = False,
        reset_relays: bool = True,
    ) -> None:
        normalized = validate_scenario_name(scenario)
        with self._lock:
            self._scenario = normalized
            self._fault_start_tick = (
                self._tick if skip_warmup else max(self._tick, self._default_warmup_ticks)
            )
            if reset_relays:
                self._relay_states = {cfg.id: True for cfg in self._load_configs}
                self._load_statuses = {cfg.id: "on" for cfg in self._load_configs}
                self._local_safety_tripped = False
                self._local_safety_reason = ""
            if normalized != "network_loss" and not self._online:
                self._online = True
                self._offline_emitted = False
                self._pending_statuses.append(self.build_online_status(self._last_epoch_ms))

    def build_online_status(self, now_ms: int | None = None) -> NodeStatusPayload:
        ts_val = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        return NodeStatusPayload(
            node=self.node,
            status="online",
            ts=ts_val,
            firmware_version="1.0.0",
        )

    def build_offline_lwt(self) -> NodeStatusPayload:
        return NodeStatusPayload(
            node=self.node,
            status="offline",
            ts=0,
        )

    def pop_pending_statuses(self) -> list[NodeStatusPayload]:
        with self._lock:
            items = list(self._pending_statuses)
            self._pending_statuses.clear()
            return items

    def pop_buffered_telemetry(self) -> list[TelemetryPayload]:
        with self._lock:
            items = list(self._buffer)
            self._buffer.clear()
            return items

    def _apply_local_safety_checks(
        self,
        raw_currents: dict[str, float],
        temperature_c: float | None,
    ) -> None:
        if self._local_safety_tripped:
            return

        over_current_loads = [
            cfg.id
            for cfg in self._load_configs
            if self._relay_states.get(cfg.id, False)
            and raw_currents.get(cfg.id, 0.0) > cfg.max_current_a * 1.15
        ]
        active_total_current = sum(
            raw_currents.get(cfg.id, 0.0)
            for cfg in self._load_configs
            if self._relay_states.get(cfg.id, False)
        )
        temp_crit = self.policy.thresholds.temperature_critical_c

        if over_current_loads or active_total_current >= 10.0:
            self._local_safety_tripped = True
            if over_current_loads:
                self._local_safety_reason = (
                    f"over_current on {', '.join(over_current_loads)}"
                )
            else:
                self._local_safety_reason = (
                    f"total_over_current ({active_total_current:.2f}A >= 10.0A)"
                )
            for cfg in self._load_configs:
                if not cfg.critical and cfg.sheddable:
                    self._relay_states[cfg.id] = False
                    self._load_statuses[cfg.id] = "tripped_over_current"
                elif cfg.id in over_current_loads:
                    self._relay_states[cfg.id] = False
                    self._load_statuses[cfg.id] = "tripped_over_current"
        elif temperature_c is not None and temperature_c >= temp_crit:
            self._local_safety_tripped = True
            self._local_safety_reason = (
                f"over_temperature ({temperature_c:.1f}C >= {temp_crit:.1f}C)"
            )
            for cfg in self._load_configs:
                if not cfg.critical and cfg.sheddable:
                    self._relay_states[cfg.id] = False
                    self._load_statuses[cfg.id] = "tripped_over_temp"

    def _build_telemetry_payload(
        self,
        *,
        epoch_ms: int,
        seq: int,
        buffered: bool,
        readings: Any,
    ) -> TelemetryPayload:
        loads_out: list[LoadTelemetryPayload] = []
        total_power_w = 0.0
        bus_v = float(readings.bus_voltage_v)

        for cfg in self._load_configs:
            relay_on = bool(self._relay_states.get(cfg.id, False))
            if relay_on:
                current_a = round(max(0.0, float(readings.load_currents_a.get(cfg.id, 0.0))), 3)
                voltage_v = round(bus_v, 2)
                power_w = round(voltage_v * current_a, 2)
                status_str = self._load_statuses.get(cfg.id, "on")
                if status_str == "shed":
                    status_str = "on"
            else:
                current_a = 0.0
                voltage_v = 0.0
                power_w = 0.0
                status_str = self._load_statuses.get(cfg.id, "shed")
                if status_str == "on":
                    status_str = "shed"

            total_power_w += power_w
            loads_out.append(
                LoadTelemetryPayload(
                    id=cfg.id,
                    name=cfg.name,
                    priority=cfg.priority,
                    voltage_v=voltage_v,
                    current_a=current_a,
                    power_w=power_w,
                    relay_on=relay_on,
                    status=status_str,
                )
            )

        return TelemetryPayload(
            schema_version="1.0",
            site=self.site,
            node=self.node,
            source=SourceType.SIMULATOR,
            ts=_epoch_ms_to_iso(epoch_ms),
            epoch_ms=epoch_ms,
            seq=seq,
            buffered=buffered,
            total_power_w=round(total_power_w, 2),
            bus_voltage_v=round(bus_v, 2),
            temperature_c=readings.temperature_c,
            vibration=VibrationPayload(
                rms_g=round(float(readings.vib_rms_g), 4),
                peak_g=round(float(readings.vib_peak_g), 4),
                dominant_freq_hz=round(float(readings.vib_dominant_freq_hz), 2),
                sample_rate_hz=800.0,
                valid=bool(readings.vib_valid),
            ),
            loads=loads_out,
            local_safety=LocalSafetyPayload(
                tripped=self._local_safety_tripped,
                reason=self._local_safety_reason,
            ),
        )

    def step(self, now_ms: int | None = None) -> TelemetryPayload | None:
        with self._lock:
            step_ms = int(round(self.interval_s * 1000))
            if now_ms is not None:
                epoch_ms = int(now_ms)
            else:
                epoch_ms = self._last_epoch_ms + step_ms
            self._last_epoch_ms = epoch_ms

            tick = self._tick
            self._seq += 1
            seq = self._seq
            self._tick += 1

            profile = SCENARIO_PROFILES[self._scenario]
            outage_ticks = (
                self._default_outage_ticks
                if self._default_outage_ticks is not None
                else profile.outage_ticks
            )

            if tick < self._fault_start_tick:
                readings = compute_nominal_readings(tick)
            else:
                fault_tick = tick - self._fault_start_tick
                readings = compute_fault_readings(
                    self._scenario,
                    fault_tick,
                    relay_states=self._relay_states,
                    current_temp_c=self._current_temp_c,
                    outage_ticks=outage_ticks,
                )

            if readings.temperature_c is not None:
                self._current_temp_c = float(readings.temperature_c)

            self._apply_local_safety_checks(readings.load_currents_a, readings.temperature_c)

            if readings.offline:
                self._online = False
                if not self._offline_emitted:
                    self._offline_emitted = True
                    self._pending_statuses.append(self.build_offline_lwt())
                buffered_frame = self._build_telemetry_payload(
                    epoch_ms=epoch_ms,
                    seq=seq,
                    buffered=True,
                    readings=readings,
                )
                self._buffer.append(buffered_frame)
                return None

            if not self._online or readings.reconnected:
                self._online = True
                self._offline_emitted = False
                self._pending_statuses.append(self.build_online_status(epoch_ms))

            payload = self._build_telemetry_payload(
                epoch_ms=epoch_ms,
                seq=seq,
                buffered=False,
                readings=readings,
            )
            self._latest_telemetry = payload
            return payload

    def handle_command(
        self,
        cmd_payload: CommandPayload | dict[str, Any] | str | bytes,
        now_ms: int | None = None,
    ) -> AckPayload:
        with self._lock:
            ack_ms = (
                int(now_ms)
                if now_ms is not None
                else (
                    self._last_epoch_ms
                    if self._tick > 0
                    else int(datetime.now(timezone.utc).timestamp() * 1000)
                )
            )
            try:
                if isinstance(cmd_payload, (str, bytes, bytearray)):
                    raw_obj = json.loads(cmd_payload)
                    cmd = CommandPayload.model_validate(raw_obj)
                elif isinstance(cmd_payload, CommandPayload):
                    cmd = cmd_payload
                else:
                    cmd = CommandPayload.model_validate(cmd_payload)
            except Exception as exc:
                raw_cmd_id = (
                    cmd_payload.get("cmd_id", "unknown")
                    if isinstance(cmd_payload, dict)
                    else "unknown"
                )
                return AckPayload(
                    cmd_id=str(raw_cmd_id),
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.REJECTED_INVALID,
                    relay_states=dict(self._relay_states),
                    detail=f"Invalid command payload: {exc}",
                )

            if ack_ms > cmd.expires_at_ms:
                return AckPayload(
                    cmd_id=cmd.cmd_id,
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.REJECTED_EXPIRED,
                    relay_states=dict(self._relay_states),
                    detail=(
                        f"Command expired at {cmd.expires_at_ms} "
                        f"(evaluated at {ack_ms})"
                    ),
                )

            if cmd.action == CommandAction.PING:
                return AckPayload(
                    cmd_id=cmd.cmd_id,
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.OK,
                    relay_states=dict(self._relay_states),
                    detail="pong",
                )

            if cmd.action == CommandAction.EMERGENCY_CUTOFF:
                for cfg in self._load_configs:
                    if cfg.critical or not cfg.sheddable:
                        self._relay_states[cfg.id] = True
                        self._load_statuses[cfg.id] = "on"
                    else:
                        self._relay_states[cfg.id] = False
                        self._load_statuses[cfg.id] = "shed"
                return AckPayload(
                    cmd_id=cmd.cmd_id,
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.OK,
                    relay_states=dict(self._relay_states),
                    detail="Emergency cutoff executed; non-critical loads shed, critical loads preserved",
                )

            target_id = cmd.target_load_id
            if not target_id or target_id not in self._loads_by_id:
                return AckPayload(
                    cmd_id=cmd.cmd_id,
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.REJECTED_INVALID,
                    relay_states=dict(self._relay_states),
                    detail=f"Unknown or missing target_load_id: {target_id!r}",
                )

            load_cfg = self._loads_by_id[target_id]

            if cmd.action == CommandAction.SHED_LOAD:
                if load_cfg.critical or not load_cfg.sheddable:
                    return AckPayload(
                        cmd_id=cmd.cmd_id,
                        node=self.node,
                        ts=_epoch_ms_to_iso(ack_ms),
                        epoch_ms=ack_ms,
                        status=AckStatus.LOCAL_SAFETY_OVERRIDE,
                        relay_states=dict(self._relay_states),
                        detail=(
                            f"Refused shed_load on critical/non-sheddable load {target_id} "
                            f"({load_cfg.name})"
                        ),
                    )
                self._relay_states[target_id] = False
                self._load_statuses[target_id] = "shed"
                return AckPayload(
                    cmd_id=cmd.cmd_id,
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.OK,
                    relay_states=dict(self._relay_states),
                    detail=f"Shed load {target_id} ({load_cfg.name})",
                )

            if cmd.action == CommandAction.RESTORE_LOAD:
                if self._local_safety_tripped:
                    return AckPayload(
                        cmd_id=cmd.cmd_id,
                        node=self.node,
                        ts=_epoch_ms_to_iso(ack_ms),
                        epoch_ms=ack_ms,
                        status=AckStatus.LOCAL_SAFETY_OVERRIDE,
                        relay_states=dict(self._relay_states),
                        detail=(
                            f"Cannot restore {target_id} while local safety is tripped: "
                            f"{self._local_safety_reason}"
                        ),
                    )
                self._relay_states[target_id] = True
                self._load_statuses[target_id] = "on"
                return AckPayload(
                    cmd_id=cmd.cmd_id,
                    node=self.node,
                    ts=_epoch_ms_to_iso(ack_ms),
                    epoch_ms=ack_ms,
                    status=AckStatus.OK,
                    relay_states=dict(self._relay_states),
                    detail=f"Restored load {target_id} ({load_cfg.name})",
                )

            return AckPayload(
                cmd_id=cmd.cmd_id,
                node=self.node,
                ts=_epoch_ms_to_iso(ack_ms),
                epoch_ms=ack_ms,
                status=AckStatus.REJECTED_INVALID,
                relay_states=dict(self._relay_states),
                detail=f"Unsupported command action: {cmd.action}",
            )

    # ------------------------------------------------------------------
    # Live MQTT Runner
    # ------------------------------------------------------------------
    @property
    def telemetry_topic(self) -> str:
        return f"gridguard/{self.site}/{self.node}/telemetry"

    @property
    def status_topic(self) -> str:
        return f"gridguard/{self.site}/{self.node}/status"

    @property
    def cmd_topic(self) -> str:
        return f"gridguard/{self.site}/{self.node}/cmd"

    @property
    def ack_topic(self) -> str:
        return f"gridguard/{self.site}/{self.node}/ack"

    @property
    def sim_control_topic(self) -> str:
        return f"gridguard/{self.site}/{self.node}/sim_control"

    def _on_mqtt_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        rc_val = getattr(reason_code, "value", reason_code)
        if reason_code == 0 or rc_val == 0:
            client.subscribe([(self.cmd_topic, 1), (self.sim_control_topic, 1)])
            online_payload = self.build_online_status(int(time.time() * 1000))
            client.publish(
                self.status_topic,
                json.dumps(online_payload.model_dump(mode="json"), allow_nan=False),
                qos=1,
                retain=True,
            )
            logger.info(
                "Simulator connected to MQTT; subscribed to %s and %s",
                self.cmd_topic,
                self.sim_control_topic,
            )
        else:
            logger.warning("Simulator MQTT connect rejected: %s", reason_code)

    def _on_mqtt_message(
        self,
        client: mqtt.Client,
        userdata: Any,
        message: mqtt.MQTTMessage,
    ) -> None:
        try:
            raw_text = message.payload.decode("utf-8")
            if message.topic == self.cmd_topic:
                now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                ack = self.handle_command(raw_text, now_ms=now_ms)
                client.publish(
                    self.ack_topic,
                    json.dumps(ack.model_dump(mode="json"), allow_nan=False),
                    qos=1,
                )
            elif message.topic == self.sim_control_topic:
                data = json.loads(raw_text)
                scenario = str(data.get("scenario", "")).strip()
                if not scenario:
                    logger.warning("Ignoring sim_control without scenario: %s", raw_text)
                    return
                if data.get("reset", False):
                    self.reset(scenario=scenario)
                else:
                    skip_warmup = bool(data.get("skip_warmup", True))
                    reset_relays = bool(data.get("reset_relays", True))
                    self.set_scenario(
                        scenario,
                        skip_warmup=skip_warmup,
                        reset_relays=reset_relays,
                    )
                logger.info("Simulator scenario switched via sim_control -> %s", self.scenario)
        except Exception:
            logger.exception("Error handling MQTT message on %s", message.topic)

    def connect(
        self,
        *,
        host: str = "localhost",
        port: int = 1883,
        username: str = "",
        password: str = "",
        keepalive: int = 30,
    ) -> mqtt.Client:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"gridguard-sim-{self.site}-{self.node}",
        )
        if username:
            client.username_pw_set(username, password or None)

        lwt_payload = json.dumps(self.build_offline_lwt().model_dump(mode="json"), allow_nan=False)
        client.will_set(self.status_topic, payload=lwt_payload, qos=1, retain=True)
        client.on_connect = self._on_mqtt_connect
        client.on_message = self._on_mqtt_message
        client.reconnect_delay_set(min_delay=1, max_delay=15)

        try:
            client.connect(host, int(port), keepalive=keepalive)
        except OSError as exc:
            logger.warning(
                "MQTT broker %s:%s unreachable at simulator startup (%s); using connect_async",
                host,
                port,
                exc,
            )
            client.connect_async(host, int(port), keepalive=keepalive)

        client.loop_start()
        with self._lock:
            self._mqtt_client = client
        return client

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            client = self._mqtt_client
            self._mqtt_client = None
        if client is not None:
            try:
                offline_json = json.dumps(
                    self.build_offline_lwt().model_dump(mode="json"),
                    allow_nan=False,
                )
                client.publish(self.status_topic, offline_json, qos=1, retain=True)
            except Exception:
                pass
            try:
                client.disconnect()
            except Exception:
                pass
            try:
                client.loop_stop()
            except Exception:
                pass

    def publish_step_mqtt(self, client: mqtt.Client, now_ms: int | None = None) -> TelemetryPayload | None:
        actual_ms = (
            int(now_ms)
            if now_ms is not None
            else int(datetime.now(timezone.utc).timestamp() * 1000)
        )
        telemetry = self.step(now_ms=actual_ms)
        for status_msg in self.pop_pending_statuses():
            client.publish(
                self.status_topic,
                json.dumps(status_msg.model_dump(mode="json"), allow_nan=False),
                qos=1,
                retain=True,
            )
        if telemetry is not None:
            for buffered_frame in self.pop_buffered_telemetry():
                client.publish(
                    self.telemetry_topic,
                    json.dumps(buffered_frame.model_dump(mode="json"), allow_nan=False),
                    qos=1,
                )
            client.publish(
                self.telemetry_topic,
                json.dumps(telemetry.model_dump(mode="json"), allow_nan=False),
                qos=1,
            )
        return telemetry

    def run_loop(
        self,
        *,
        host: str = "localhost",
        port: int = 1883,
        username: str = "",
        password: str = "",
        max_ticks: int | None = None,
    ) -> None:
        self._stop_event.clear()
        client = self.connect(
            host=host,
            port=port,
            username=username,
            password=password,
        )
        ticks_emitted = 0
        try:
            while not self._stop_event.is_set():
                self.publish_step_mqtt(client)
                ticks_emitted += 1
                if max_ticks is not None and ticks_emitted >= max_ticks:
                    break
                self._stop_event.wait(self.interval_s)
        finally:
            self.stop()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    host = os.getenv("MQTT_BROKER_HOST") or os.getenv("MQTT_HOST") or "localhost"
    port = int(os.getenv("MQTT_BROKER_PORT") or os.getenv("MQTT_PORT") or "1883")
    site = os.getenv("MQTT_SITE", "lab1")
    node = os.getenv("MQTT_SIM_NODE") or os.getenv("SIM_NODE") or "sim-01"
    username = os.getenv("MQTT_USERNAME", "")
    password = os.getenv("MQTT_PASSWORD", "")
    scenario = os.getenv("SIMULATOR_SCENARIO", "normal")
    interval_s = float(os.getenv("SIMULATOR_INTERVAL_S", "1.0"))
    policy_path = os.getenv("POLICY_PATH", "config/policy.yaml")

    sim = SensorSimulator(
        site=site,
        node=node,
        scenario=scenario,
        policy_path=policy_path,
        interval_s=interval_s,
    )

    def _handle_signal(signum: int, frame: Any) -> None:
        logger.info("Received signal %s; stopping simulator", signum)
        sim.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    logger.info(
        "Starting GridGuard SensorSimulator site=%s node=%s scenario=%s broker=%s:%s interval=%.2fs",
        site,
        node,
        scenario,
        host,
        port,
        interval_s,
    )
    sim.run_loop(host=host, port=port, username=username, password=password)
    return 0


if __name__ == "__main__":
    sys.exit(main())
