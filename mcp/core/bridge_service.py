"""Runtime bridge between finalized SEAgent tasks and a rosbridge gateway.

本服务的任务闭环严格使用 `sealien_ctrlpilot_llmbridge` 的主协议：
`/task_cmd`（SysTaskCmd）/`/task/sys_config`（SysConfig）/`/task/system_status`（SysStatus）。
`msgmanagement` 消息（如 Keypoints、Heartbeat、ThrusterStatus、机械臂等）属于可选辅助通道，不参与主流程判定。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from time import monotonic
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from src.dispatch_journal import (
    ControlNotSent, DispatchJournal, DispatchOutcomeUnknown, DispatchPreflightBlocked, DispatchStateError,
)
from src.ros_policy import live_ros_policy
from src.task_intent_builder import needs_runtime_validation
from src.exceptions import StateSelectorError, StateSnapshotValidationError, StateVersionConflict
from src.telemetry_observations import live_observation_evidence, observation_problem_message

from .rosbridge_client import (
    PilotMode,
    RosbridgeClient,
    SEAGENT_TO_ROS2_TASK_TYPE,
    TaskManageAction,
    build_task_manage_cmd,
    generate_task_id,
    intent_to_syscmd,
)
from .sealien_protocol import AI_TASK_ID_MIN, geodetic_to_odom_position
from .runtime_config import (
    GatewayConfig, GatewayOverride, GatewayOverrideConflict, Ros2RuntimeConfig, Ros2RuntimeConfigError,
    SubscriptionConfig, load_ros2_runtime_config,
)
from .task_status_tracker import ROVTelemetry, TaskStatusItem, TaskStatusTracker


logger = logging.getLogger(__name__)


class SEAgentMCPBridgeService:
    """Owns the live rosbridge connection, dispatch idempotency and telemetry."""

    TELEMETRY_MAX_AGE_SECONDS = 5.0

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9090,
        state_info: Optional[Any] = None,
        connect_timeout: float = 5.0,
        journal: DispatchJournal | None = None,
        runtime_config_path: str | Path | None = None,
        protocol_config_path: str | Path | None = None,
        gateway_override: GatewayOverride | GatewayConfig | None = None,
    ):
        self._runtime_config_path = (
            Path(runtime_config_path) if runtime_config_path is not None else None
        )
        self._protocol_config_path = (
            Path(protocol_config_path)
            if protocol_config_path is not None
            else Path(__file__).resolve().parents[2] / "config" / "ros2_protocol_spec.yaml"
        )
        if isinstance(gateway_override, GatewayConfig):
            gateway_override = GatewayOverride(gateway_override.host, gateway_override.port, gateway_override.mode)
        self._gateway_override = gateway_override or GatewayOverride()
        self._runtime_config: Optional[Ros2RuntimeConfig] = None
        if self._runtime_config_path is not None:
            self._runtime_config = load_ros2_runtime_config(
                self._runtime_config_path, self._protocol_config_path
            )
            self._runtime_config = replace(
                self._runtime_config, gateway=self._gateway_override.apply(self._runtime_config.gateway),
            )
            host, port = self._runtime_config.gateway.host, self._runtime_config.gateway.port
        self.host = host
        self.port = port
        self.state_info = state_info
        self.connect_timeout = connect_timeout
        self.journal = journal
        self.client = self._new_client(host, port, self._runtime_config)
        self.tracker = self._new_tracker(self.client, self._runtime_config)
        self._running = False
        self._lock = threading.RLock()
        self._dispatch_lock = threading.Lock()
        self._dispatch_records: Dict[str, Dict[str, Any]] = {}
        self._last_error: Optional[str] = None
        self._runtime_lock = threading.RLock()
        self._dynamic_lock = threading.Lock()
        self._dynamic_callbacks: Dict[str, Any] = {}
        self._dynamic_messages: Dict[str, Dict[str, Any]] = {}
        self._runtime_config_error: Optional[str] = None
        self._runtime_generation = 1 if self._runtime_config is not None else 0
        self._lost_link: tuple[str, int, float] | None = None
        self._runtime_loaded_at = self._now()
        self._runtime_config_mtime_ns = self._runtime_mtime()
        self._watcher_stop = threading.Event()
        self._watcher_thread: Optional[threading.Thread] = None

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def _runtime_mtime(self) -> Optional[int]:
        if self._runtime_config_path is None:
            return None
        try:
            return self._runtime_config_path.stat().st_mtime_ns
        except OSError:
            return None

    @staticmethod
    def _new_tracker(
        client: RosbridgeClient, config: Optional[Ros2RuntimeConfig]
    ) -> TaskStatusTracker:
        if config is None:
            return TaskStatusTracker(client)
        status = config.system_status
        return TaskStatusTracker(
            client,
            status_topic=client.task_namespace + status.topic,
            status_message_type=status.message_type,
        )

    def _new_client(self, host, port, config):
        client = RosbridgeClient(host=host, port=port, connect_timeout=self.connect_timeout)
        policy = config.live_dispatch if config is not None else None
        route = policy.route_for(host, port) if policy else None
        if route:
            if config.gateway.mode != "real":
                raise Ros2RuntimeConfigError("已绑定实机的网关必须使用 real 模式")
            client.task_namespace = route.namespace
        return client

    def _record_dynamic_message(
        self, subscription: SubscriptionConfig, message: dict, messages: dict
    ) -> None:
        with self._dynamic_lock:
            previous = messages.get(subscription.id, {})
            messages[subscription.id] = {
                "message": dict(message),
                "received_at": self._now(),
                "message_count": int(previous.get("message_count", 0)) + 1,
            }

    def _register_subscriptions(
        self,
        client: RosbridgeClient,
        tracker: TaskStatusTracker,
        config: Optional[Ros2RuntimeConfig],
        messages: dict,
    ) -> Dict[str, Any]:
        tracker.start()
        callbacks: Dict[str, Any] = {}
        if config is None:
            return callbacks
        for subscription in config.enabled_subscriptions:
            if subscription.parser == "system_status":
                continue

            def callback(message, spec=subscription):
                self._record_dynamic_message(spec, message, messages)

            client.subscribe(subscription.topic, subscription.message_type, callback)
            callbacks[subscription.id] = callback
        return callbacks

    def _start_watcher(self) -> None:
        if self._watcher_thread is not None:
            return
        self._watcher_stop.clear()
        self._watcher_thread = threading.Thread(
            target=self._watch_runtime_config,
            daemon=True,
            name="ros2-connection-supervisor",
        )
        self._watcher_thread.start()

    def _stop_watcher(self) -> None:
        self._watcher_stop.set()
        thread = self._watcher_thread
        self._watcher_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _watch_runtime_config(self) -> None:
        delay, next_retry = 0.5, 0.0
        next_config_check = 0.0
        while not self._watcher_stop.wait(0.25):
            with self._runtime_lock:
                if self._watcher_stop.is_set():
                    return
                config = self._runtime_config
                now = monotonic()
                if config and config.reload.mode == "automatic" and now >= next_config_check:
                    next_config_check = now + config.reload.check_interval_seconds
                    current_mtime = self._runtime_mtime()
                    if current_mtime != self._runtime_config_mtime_ns:
                        self._runtime_config_mtime_ns = current_mtime
                        try:
                            self._reload_runtime_config()
                        except Exception as exc:
                            logger.warning("ROS 2 运行配置未生效: %s", exc)
                if self.is_healthy():
                    self._lost_link = None
                    delay, next_retry = 0.5, 0.0
                elif now >= next_retry:
                    if self._lost_link is None:
                        self._lost_link = (self.host, self.port, now)
                    try:
                        self._replace_connection(self.host, self.port, self._runtime_config)
                    except Exception as exc:
                        self._last_error = str(exc)
                        logger.warning("ROS 2 重连失败，%.1f 秒后重试: %s", delay, exc)
                        next_retry = monotonic() + delay
                        delay = min(15.0, delay * 2)

    def start(self) -> None:
        """Connect and subscribe to robot telemetry."""
        with self._runtime_lock:
            if self.is_healthy():
                return
            try:
                self._replace_connection(self.host, self.port, self._runtime_config)
            except Exception as exc:
                self._last_error = str(exc)
                raise
            finally:
                self._start_watcher()
        logger.info("[MCPBridgeService] 服务已启动 (ws://%s:%s)", self.host, self.port)

    def stop(self) -> None:
        """Stop telemetry tracking and disconnect."""
        self._watcher_stop.set()
        with self._runtime_lock:
            with self._lock:
                self._running = False
                tracker, client = self.tracker, self.client
                self._dynamic_callbacks = {}
                self._dynamic_messages = {}
            try:
                tracker.stop()
            finally:
                client.disconnect()
        self._stop_watcher()
        logger.info("[MCPBridgeService] 服务已停止")

    def _replace_connection(
        self,
        host: str,
        port: int,
        config: Optional[Ros2RuntimeConfig],
        *,
        before_activation: Callable[[], None] | None = None,
    ) -> None:
        """Prepare a fully subscribed replacement before dropping the old link."""
        replacement_client = self._new_client(host, port, config)
        replacement_tracker = self._new_tracker(replacement_client, config)
        messages: dict = {}
        try:
            replacement_client.connect()
            replacement_callbacks = self._register_subscriptions(
                replacement_client, replacement_tracker, config, messages
            )
            if before_activation is not None:
                before_activation()
        except Exception:
            replacement_client.disconnect()
            raise

        with self._lock:
            old_client = self.client
            old_tracker = self.tracker
            self.client = replacement_client
            self.tracker = replacement_tracker
            self.host = host
            self.port = port
            self._runtime_config = config
            self._dynamic_callbacks = replacement_callbacks
            self._dynamic_messages = messages
            self._running = True
            self._last_error = None
        try:
            old_tracker.stop()
        except Exception as exc:
            logger.warning("旧 ROS 连接取消订阅失败: %s", exc)
        finally:
            old_client.disconnect()
        if self._lost_link and self._lost_link[:2] == (host, port):
            policy = config.live_dispatch if config else None
            route = policy.route_for(host, port) if policy else None
            if route:
                logger.info("ros_link_recovered %s", json.dumps({"unit_id": route.unit_id,
                             "recovery_seconds": round(monotonic() - self._lost_link[2], 3)}))
        self._lost_link = None

    def reconnect(
        self, host: str, port: int, mode: Optional[str] = None, *,
        before_activation: Callable[[], None] | None = None,
    ) -> None:
        with self._runtime_lock:
            config = self._runtime_config
            gateway = GatewayConfig(host, port, mode or self.gateway_mode)
            conflicts = [
                key for key, value in self._gateway_override.values().items()
                if getattr(gateway, key) != value
            ]
            if conflicts:
                raise GatewayOverrideConflict(conflicts)
            if config is not None:
                config = replace(config, gateway=gateway)
            self._replace_connection(host, port, config, before_activation=before_activation)
            # Initial startup may have failed before the config watcher could start.
            self._start_watcher()
        logger.info("[MCPBridgeService] 已切换网关至 ws://%s:%s", host, port)

    @property
    def gateway_mode(self) -> str:
        config = self._runtime_config
        if config is not None:
            return config.gateway.mode
        return "real" if self.port == 9090 else "mock"

    @property
    def gateway_locked_fields(self) -> tuple[str, ...]:
        return tuple(self._gateway_override.values())

    def reload_runtime_config(self) -> bool:
        with self._runtime_lock:
            return self._reload_runtime_config()

    def _reload_runtime_config(self) -> bool:
        """Apply a new valid runtime config while preserving the last good link."""
        if self._runtime_config_path is None:
            raise Ros2RuntimeConfigError("未配置 ros2_runtime.yaml 路径")
        try:
            candidate = load_ros2_runtime_config(
                self._runtime_config_path, self._protocol_config_path
            )
            candidate = replace(candidate, gateway=self._gateway_override.apply(candidate.gateway))
        except (OSError, ValueError) as exc:
            self._runtime_config_error = str(exc)
            raise

        current = self._runtime_config
        if candidate == current and self.is_healthy():
            self._runtime_config_error = None
            self._runtime_loaded_at = self._now()
            self._runtime_config_mtime_ns = self._runtime_mtime()
            return False

        try:
            self._replace_connection(candidate.gateway.host, candidate.gateway.port, candidate)
        except (OSError, RuntimeError) as exc:
            self._runtime_config_error = str(exc)
            raise
        self._runtime_generation += 1
        self._runtime_config_error = None
        self._runtime_loaded_at = self._now()
        self._runtime_config_mtime_ns = self._runtime_mtime()
        return True

    @property
    def runtime_config_path(self) -> Path | None:
        return self._runtime_config_path

    def is_healthy(self) -> bool:
        """Return transport health; telemetry freshness is reported separately."""
        with self._lock:
            return self._running and self.client.is_connected()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()

    @staticmethod
    def _intent_identity(task_intent: Dict[str, Any]) -> str:
        identity = task_intent.get("intent_id") or task_intent.get("task_id")
        if isinstance(identity, str) and identity.strip():
            return identity.strip()
        try:
            canonical = json.dumps(
                task_intent,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("TaskIntent 缺少稳定 ID 且无法生成内容指纹") from exc
        return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"

    @staticmethod
    def _task_type_code(task_intent: Dict[str, Any]) -> int:
        key = task_intent.get("task_type_key") or task_intent.get("task_type")
        mapped = SEAGENT_TO_ROS2_TASK_TYPE.get(key)
        if mapped is None:
            raise ValueError(f"不支持的 SEAgent task_type: {key}")
        return int(mapped)

    def dispatch_intent(
        self,
        task_intent: Dict[str, Any],
        task_id: Optional[int] = None,
        use_geodetic: bool = False,
        origin: Optional[Any] = None,
        *,
        validate_before_send: Callable[[dict], None] | None = None,
        recheck_scheduled: Callable[[dict], str | None] | None = None,
        expected_risk_token: str | None = None,
        retry_token: str | None = None,
    ) -> int:
        """Send a finalized intent using the configured handoff journal.

        Adapter-only callers without a journal retain process-local dispatch records.
        """
        if self.journal is not None:
            with self._runtime_lock, self.journal.send_guard(task_intent):
                return self._dispatch_registered_intent(
                    task_intent, task_id, use_geodetic, origin, validate_before_send, recheck_scheduled,
                    expected_risk_token, retry_token,
                )
        if validate_before_send is not None:
            validate_before_send(task_intent)
        return self.dispatch_unmanaged_intent(task_intent, task_id, use_geodetic, origin)

    def dispatch_unmanaged_intent(
        self,
        task_intent: Dict[str, Any],
        task_id: Optional[int] = None,
        use_geodetic: bool = False,
        origin: Optional[Any] = None,
    ) -> int:
        """Send an adapter/debug intent in the process-local namespace."""
        if not self.is_healthy():
            raise RuntimeError(
                f"MCPBridgeService 未连接到支持船网关 (ws://{self.host}:{self.port})"
            )
        identity = self._intent_identity(task_intent)

        with self._runtime_lock, self._dispatch_lock:
            if live_ros_policy(self):
                raise DispatchPreflightBlocked("实机只允许下发已归档并登记的工单")
            existing = self._dispatch_records.get(identity)
            if existing and existing["dispatch_state"] != "FAILED":
                return int(existing["task_id"])

            assigned_task_id = (
                int(existing["task_id"])
                if existing is not None
                else (int(task_id) if task_id is not None else generate_task_id())
            )
            record = {
                "task_id": assigned_task_id,
                "intent_id": identity,
                "task_type": self._task_type_code(task_intent),
                "dispatch_state": "SENDING",
                "dispatched_at": None,
                "error": None,
            }
            self._dispatch_records[identity] = record
            try:
                self.client.publish_task_cmd(
                    task_intent,
                    task_id=assigned_task_id,
                    use_geodetic=use_geodetic,
                    origin=origin,
                )
            except Exception as exc:
                record["dispatch_state"] = "FAILED"
                record["error"] = str(exc)
                self._last_error = str(exc)
                logger.error(
                    "[MCPBridgeService] TaskIntent 下发失败 intent_id=%s: %s",
                    identity,
                    exc,
                )
                raise

            record["dispatch_state"] = "SENT"
            record["dispatched_at"] = datetime.now(timezone.utc).isoformat(
                timespec="milliseconds"
            )
            self._last_error = None
            logger.info(
                "[MCPBridgeService] TaskIntent 已写入 ROS 2 传输: intent_id=%s task_id=0x%X",
                identity,
                assigned_task_id,
            )
            return assigned_task_id

    def _live_route(self):
        policy = self._runtime_config.live_dispatch if self._runtime_config else None
        route = policy.route_for(self.host, self.port) if policy else None
        if (route is None or (self.client.host, self.client.port, self.client.task_namespace)
                != (route.host, route.port, route.namespace)):
            raise DispatchPreflightBlocked("当前实机网关缺少已确认的坐标、遥测或单机绑定")
        return policy, route

    def _live_work_order(self, intent, task_id):
        from src.ros_execution import check_schedule

        check_schedule(intent, datetime.now(timezone.utc))
        policy, route = self._live_route()
        conditions = intent.get("conditions") or {}
        validated = (conditions.get("validation") or {}).get("state_snapshot") or {}
        planned = (conditions.get("runtime_validation") or {}).get("task_state") or {}
        unit_ids = [unit for unit in (validated.get("unit_id"), planned.get("equipment_unit_id"),
                                    (intent.get("equipment") or {}).get("unit_id")) if unit is not None]
        if not unit_ids or any(unit != route.unit_id for unit in unit_ids):
            raise DispatchPreflightBlocked("工单单机与当前网关绑定不一致")
        try:
            command = intent_to_syscmd(intent, task_id=task_id, site=policy.coordinates)
        except (TypeError, ValueError) as exc:
            raise DispatchPreflightBlocked(str(exc)) from exc
        if not command.pos_target or command.frame_id != policy.coordinates.frame_id:
            raise DispatchPreflightBlocked("当前现场协议无法核验该指令的目标点与坐标系")
        return policy, route, command

    def _live_snapshot(self, route):
        if self.state_info is None:
            raise DispatchPreflightBlocked("缺少实机单机状态存储")
        try:
            return self.state_info.get_unit_state_snapshot(route.unit_id)
        except (OSError, StateSelectorError, StateSnapshotValidationError) as exc:
            raise DispatchPreflightBlocked("无法读取网关绑定单机的现场遥测") from exc

    def _site_evidence(self, work_order, snapshot):
        policy, route, command = work_order
        telemetry = self.tracker.latest_telemetry()
        if not self.is_healthy() or not self._live_status_matches(policy, telemetry):
            raise DispatchPreflightBlocked("原网关缺少当前命名空间内的新鲜 odom 状态帧")
        if snapshot["state"].get("_telemetry_source") != "registered_ros_ingress":
            raise DispatchPreflightBlocked("单机缺少已认证的现场遥测来源")

        def project(location):
            latitude, longitude, depth = (location[key] for key in ("latitude", "longitude", "depth_m"))
            policy.coordinates.check_target(latitude, longitude, depth, "观测位置")
            return geodetic_to_odom_position(latitude, longitude, depth, policy.coordinates.origin)

        problems, samples = live_observation_evidence(
            snapshot["state"], datetime.now(timezone.utc), policy.telemetry,
            [(pose.x, pose.y, pose.z) for pose in command.pos_target], project,
        )
        if problems:
            raise DispatchPreflightBlocked(observation_problem_message(problems))
        return {"policy_version": policy.version, "unit_id": route.unit_id,
                "status_ref": snapshot["status_ref"], "status_received_at": telemetry.received_at,
                "observations": samples}

    def review_live_site(self, intent):
        with self._runtime_lock:
            if not live_ros_policy(self):
                return None
            work_order = self._live_work_order(intent, AI_TASK_ID_MIN)
            return self._site_evidence(work_order, self._live_snapshot(work_order[1]))

    def _dispatch_registered_intent(
        self, intent, task_id, use_geodetic, origin, validate_before_send, recheck_scheduled,
        expected_risk_token, retry_token,
    ) -> int:
        journal = self.journal
        if needs_runtime_validation(intent) and recheck_scheduled is None:
            raise DispatchStateError("该工单仍需完成执行前准入，暂不能下发")

        current = journal.get(intent)
        if current and current["state"] in {"SENT", "CONFIRMED"}:
            return int(current["task_id"])
        if current and current["state"] in {"SENDING", "UNKNOWN"}:
            raise DispatchOutcomeUnknown(f"下发结果待确认 (task_id=0x{current['task_id']:X})，请核对机器人遥测")

        live = live_ros_policy(self)
        if live and validate_before_send is None and recheck_scheduled is None:
            raise DispatchPreflightBlocked("实机下发必须经过当前工单执行准入")
        gateway = self._live_route()[1].identity if live else f"ws://{self.host}:{self.port}"
        record = journal.reserve(intent, self._task_type_code(intent),
                                 generate_task_id if task_id is None else lambda: int(task_id),
                                 gateway=gateway, retry_token=retry_token)
        assigned = int(record["task_id"])
        if record["state"] in {"SENT", "CONFIRMED"}:
            return assigned
        if record["state"] in {"SENDING", "UNKNOWN"}:
            raise DispatchOutcomeUnknown(f"下发结果待确认 (task_id=0x{assigned:X})，请核对机器人遥测")

        with self._lock:
            client = self.client
            connected = self._running and client.is_connected()
        if not connected:
            raise ConnectionError("MCP 桥接服务未连接，工单仍待下发")

        intent_id = record["intent_id"]
        attempted = False
        work_order = None
        guard = ExitStack()

        def before_send() -> None:
            nonlocal attempted
            journal.begin(intent_id, gateway, risk_token=expected_risk_token, retry_token=retry_token)
            try:
                if work_order:
                    route = work_order[1]
                    snapshot = self._live_snapshot(route)
                    try:
                        guard.enter_context(self.state_info.guard_unit_state_version(route.unit_id, snapshot["state_version"]))
                    except (OSError, StateSelectorError, StateSnapshotValidationError, StateVersionConflict) as exc:
                        raise DispatchPreflightBlocked("单机状态在下发准备期间变化，请重新执行准入") from exc
                if recheck_scheduled is not None:
                    if recheck_scheduled(intent) != expected_risk_token:
                        raise DispatchPreflightBlocked("复检证据已变化，请重新确认")
                elif validate_before_send is not None:
                    validate_before_send(intent)
                if work_order:
                    evidence = self._site_evidence(work_order, snapshot)
                    journal.record_attempt_evidence(intent_id, evidence)
            except Exception as exc:
                try:
                    journal.release_unsent_claim(intent_id, str(exc))
                except DispatchStateError as release_error:
                    raise DispatchOutcomeUnknown("无法撤回未发送的记录，请核对原网关回执") from release_error
                raise
            attempted = True

        try:
            if live:
                work_order = self._live_work_order(intent, assigned)
            with guard:
                if work_order:
                    client.publish_syscmd_raw(work_order[2], before_send=before_send)
                    sent_id = work_order[2].task_id
                else:
                    sent_id = client.publish_task_cmd(intent, task_id=assigned, use_geodetic=use_geodetic,
                                                      origin=origin, before_send=before_send)
            if not attempted or sent_id != assigned:
                raise RuntimeError("ROS 2 适配器返回了不一致的下发结果")
            journal.finish(intent_id, sent=True)
        except DispatchOutcomeUnknown:
            raise
        except Exception as exc:
            self._last_error = str(exc)
            if not attempted:
                journal.note_preflight_failure(intent_id, str(exc))
                raise
            try:
                journal.finish(intent_id, sent=False, error=str(exc))
            except Exception:
                logger.exception("[MCPBridgeService] Could not record uncertain dispatch for %s", intent_id)
            raise DispatchOutcomeUnknown(f"下发结果待确认 (task_id=0x{assigned:X})，请核对机器人遥测") from exc

        self._last_error = None
        logger.info("[MCPBridgeService] TaskIntent 已写入 ROS 2 传输: intent_id=%s task_id=0x%X", intent_id, assigned)
        return assigned

    def control_archived_task(self, intent: dict, action: str) -> dict:
        """Issue one command to the gateway recorded for the archived task."""
        with self._runtime_lock, self.journal.control_guard(intent):
            _, record = self._archived_control_target(intent)
            previous = self.journal.control_record(intent)
            if previous and previous["outcome"] in {"sending", "unknown"}:
                raise DispatchOutcomeUnknown("上次控制结果待确认，请先核对原网关遥测")
            if previous and previous["action"] == action and previous["outcome"] in {"transmitted", "confirmed"}:
                return {"action": action, "outcome": previous["outcome"], "cmd_task_id": previous["command_id"]}
            action_code = {"pause": TaskManageAction.SUSPEND, "stop": TaskManageAction.SUSPEND,
                           "resume": TaskManageAction.RESUME, "cancel": TaskManageAction.DELETE,
                           "abort": TaskManageAction.DELETE}[action]
            attempted = False

            def before_send():
                nonlocal attempted
                self.journal.begin_control(intent, action, command.task_id)
                attempted = True

            try:
                command = build_task_manage_cmd(action_code, record["task_id"])
                self.client.publish_syscmd_raw(command, before_send=before_send)
                if not attempted:
                    raise RuntimeError("控制帧未取得发送权")
                self.journal.finish_control(intent, "transmitted", command.task_id)
            except Exception as exc:
                if not attempted:
                    raise ControlNotSent("控制帧未发送，可恢复连接后重试") from exc
                try:
                    self.journal.finish_control(intent, "unknown", command.task_id)
                except DispatchStateError:
                    logger.exception("Unable to record uncertain ROS control")
                raise DispatchOutcomeUnknown("控制结果待确认，请核对机器人遥测") from exc
            return {"action": action, "outcome": "transmitted", "cmd_task_id": command.task_id}

    def _archived_control_target(self, intent: dict) -> tuple[str, dict]:
        record = self.journal.get(intent)
        gateway = self._live_route()[1].identity if live_ros_policy(self) else f"ws://{self.host}:{self.port}"
        if record is None or not self.is_healthy() or record["gateway"] != gateway:
            raise DispatchStateError("工单原网关未连接，请先核对机器人状态")
        return gateway, record

    def reconcile_archived_dispatch(self, intent, verdict, operator, evidence, expected_token):
        with self._runtime_lock:
            if not self.is_healthy():
                raise DispatchPreflightBlocked("请连接工单原网关后再核销")
            gateway = self._live_route()[1].identity if live_ros_policy(self) else f"ws://{self.host}:{self.port}"
            return self.journal.review_dispatch_result(intent, gateway, verdict, operator, evidence, expected_token)

    def reconcile_archived_control(self, intent: dict, verdict: str, evidence: str, expected_token: str) -> dict:
        with self._runtime_lock, self.journal.control_guard(intent):
            gateway, _ = self._archived_control_target(intent)
            if not self._telemetry_is_fresh(self.tracker.latest_telemetry()):
                raise DispatchPreflightBlocked("原网关遥测已过期，等待恢复后再核对")
            return self.journal.reconcile_control(intent, gateway, verdict, evidence, expected_token)

    def suspend_task(self, task_id: int) -> int:
        return self._manage_mock_task(TaskManageAction.SUSPEND, task_id)

    def resume_task(self, task_id: int) -> int:
        return self._manage_mock_task(TaskManageAction.RESUME, task_id)

    def delete_task(self, task_id: int) -> int:
        return self._manage_mock_task(TaskManageAction.DELETE, task_id)

    def _manage_mock_task(self, action: TaskManageAction, task_id: int) -> int:
        with self._runtime_lock:
            if live_ros_policy(self):
                raise DispatchPreflightBlocked("实机任务需通过正式工单控制入口操作")
            return self.client.task_manage(action, task_id)

    def emergency_clear_block(self) -> int:
        return self.client.clear_block()

    def control_device(self, device_id: int, value: float) -> int:
        return self.client.ctrl_task(device_id=device_id, value=value)

    def wait_for_task_finish(
        self, task_id: int, timeout: float = 120.0
    ) -> Optional[TaskStatusItem]:
        return self.tracker.wait_for_finish(task_id=task_id, timeout=timeout)

    def get_task_status(self, task_id: int) -> Optional[TaskStatusItem]:
        return self.tracker.get_task_status(task_id)

    @staticmethod
    def _status_progress(status_name: str) -> float:
        return {
            "SENT": 0.0,
            "READY": 5.0,
            "PLAN": 15.0,
            "ENTER": 30.0,
            "ONGOING": 60.0,
            "EXIT": 90.0,
            "FINISH": 100.0,
            "PAUSE": 60.0,
            "FAIL": 100.0,
        }.get(status_name, 0.0)

    @staticmethod
    def _format_pilot_mode(ctr_mode: int) -> str:
        try:
            return f"{PilotMode(ctr_mode).name} ({int(ctr_mode)})"
        except Exception:
            return str(ctr_mode)

    @classmethod
    def _telemetry_is_fresh(cls, telemetry: Optional[ROVTelemetry]) -> bool:
        if telemetry is None or not telemetry.received_at:
            return False
        try:
            received = datetime.fromisoformat(telemetry.received_at)
            age = (datetime.now(timezone.utc) - received).total_seconds()
            return 0.0 <= age <= cls.TELEMETRY_MAX_AGE_SECONDS
        except (TypeError, ValueError):
            return False

    def _live_status_matches(self, policy, telemetry):
        if not self._telemetry_is_fresh(telemetry):
            return False
        pose = telemetry.raw_msg.get("pose")
        header = pose.get("header") if isinstance(pose, dict) else None
        return isinstance(header, dict) and header.get("frame_id") == policy.coordinates.frame_id

    def refresh_dispatch_evidence(self) -> tuple[str, Optional[ROVTelemetry]]:
        """Reconcile recent telemetry from the same gateway as the send."""
        with self._lock:
            gateway = f"ws://{self.host}:{self.port}"
            telemetry = self.tracker.latest_telemetry()
            connected = self._running and self.client.is_connected()
            if live_ros_policy(self):
                try:
                    policy, route = self._live_route()
                    gateway = route.identity
                    connected = connected and self._live_status_matches(policy, telemetry)
                except DispatchPreflightBlocked:
                    connected = False
        if self.journal is not None and connected and self._telemetry_is_fresh(telemetry):
            self.journal.reconcile(gateway, [(item.task_id, item.task_type) for item in telemetry.task_list],
                                   received_at=telemetry.received_at)
        return gateway, telemetry

    def runtime_snapshot(self) -> Dict[str, Any]:
        """Build the dashboard view from transport records and ROS telemetry."""
        gateway, telemetry = self.refresh_dispatch_evidence()
        with self._dispatch_lock:
            records = [dict(record) for record in self._dispatch_records.values()]
        if self.journal is not None:
            records.extend({**row, "dispatch_state": "UNKNOWN" if row["state"] == "SENDING" else row["state"]}
                           for row in self.journal.records(gateway=gateway))

        by_task_id = {int(record["task_id"]): record for record in records}
        tasks = []
        if telemetry is not None:
            for item in telemetry.task_list:
                record = by_task_id.pop(item.task_id, {})
                status_name = item.status_name or f"UNKNOWN({item.status})"
                tasks.append({
                    "task_id": f"0x{item.task_id:X}",
                    "intent_id": record.get("intent_id", ""),
                    "task_type": item.task_type,
                    "status": status_name,
                    "status_code": item.status,
                    "progress": self._status_progress(status_name),
                    "error": record.get("error"),
                })
        for record in by_task_id.values():
            state = record["dispatch_state"]
            tasks.append({
                "task_id": f"0x{int(record['task_id']):X}",
                "intent_id": record["intent_id"],
                "task_type": record["task_type"],
                "status": state,
                "status_code": None,
                "progress": self._status_progress(state),
                "error": record.get("error"),
            })

        return {
            "last_update": telemetry.received_at if telemetry else None,
            "telemetry_fresh": self.is_healthy() and self._telemetry_is_fresh(telemetry),
            "water_depth_m": telemetry.water_depth if telemetry else None,
            "altitude_m": telemetry.altitude if telemetry else None,
            "ctr_mode": self._format_pilot_mode(telemetry.ctr_mode) if telemetry else None,
            "health": telemetry.health if telemetry else None,
            "current_pose": {
                "x_m": telemetry.pose_x,
                "y_m": telemetry.pose_y,
                "z_m": telemetry.pose_z,
            } if telemetry else None,
            "active_tasks_count": len(tasks),
            "active_tasks": tasks,
            "dynamic_subscriptions": self._dynamic_subscription_views(telemetry),
        }

    def _dynamic_subscription_views(
        self, telemetry: Optional[ROVTelemetry]
    ) -> list[dict[str, Any]]:
        config = self._runtime_config
        if config is None:
            return []
        with self._dynamic_lock:
            dynamic_messages = {
                key: dict(value) for key, value in self._dynamic_messages.items()
            }

        views = []
        for subscription in config.enabled_subscriptions:
            if subscription.parser == "system_status":
                message = telemetry.raw_msg if telemetry is not None else None
                received_at = telemetry.received_at if telemetry is not None else None
                message_count = self.tracker.message_count
            else:
                record = dynamic_messages.get(subscription.id, {})
                message = record.get("message")
                received_at = record.get("received_at")
                message_count = int(record.get("message_count", 0))
            views.append(subscription.build_view(
                message,
                received_at=received_at,
                message_count=message_count,
            ))
        return views

    def runtime_config_payload(self) -> Dict[str, Any]:
        config = self._runtime_config
        if config is None:
            return {
                "path": None,
                "generation": 0,
                "loaded_at": None,
                "last_error": self._runtime_config_error,
                "reload": None,
                "dashboard": {"refresh_interval_ms": 1000},
            }
        return {
            "path": str(self._runtime_config_path),
            "generation": self._runtime_generation,
            "loaded_at": self._runtime_loaded_at,
            "last_error": self._runtime_config_error,
            "reload": {
                "mode": config.reload.mode,
                "check_interval_seconds": config.reload.check_interval_seconds,
            },
            "dashboard": {
                "refresh_interval_ms": config.dashboard.refresh_interval_ms,
                "max_raw_message_bytes": config.dashboard.max_raw_message_bytes,
            },
        }

    def status_payload(self) -> Dict[str, Any]:
        snapshot = self.runtime_snapshot()
        return {
            "mcp_connected": self.is_healthy(),
            "host": self.host,
            "port": self.port,
            "ws_url": f"ws://{self.host}:{self.port}",
            "telemetry_fresh": snapshot["telemetry_fresh"],
            "last_error": self._last_error or self.client.last_transport_error,
            "snapshot": snapshot,
            "runtime_config": self.runtime_config_payload(),
        }
