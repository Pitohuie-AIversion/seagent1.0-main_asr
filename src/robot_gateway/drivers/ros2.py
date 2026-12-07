"""ROS 2 fleet adapter backed by the existing durable bridge."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from mcp.core.bridge_service import SEAgentMCPBridgeService
from src.dispatch_journal import DispatchOutcomeUnknown

from ..driver import BaseRobotDriver
from ..models import (
    CommandExecutionStatus, RobotCommandResult, RobotConnectionStatus, StandardTelemetrySnapshot,
)


class ROS2BridgeDriver(BaseRobotDriver):
    def __init__(
        self,
        unit_id: str = "ROS2-ROV-001",
        host: str = "127.0.0.1",
        port: int = 9090,
        *,
        bridge: SEAgentMCPBridgeService | None = None,
        dispatch_verified: Callable[[dict], int] | None = None,
    ):
        super().__init__(unit_id=unit_id, driver_name="ros2_driver")
        self.bridge = bridge if bridge is not None else SEAgentMCPBridgeService(host=host, port=port)
        self._owns_bridge = bridge is None
        self._dispatch_verified = dispatch_verified

    def connect(self) -> bool:
        try:
            if self._owns_bridge:
                self.bridge.start()
        except (OSError, RuntimeError):
            self._status = RobotConnectionStatus.ERROR
            return False
        ready = self.is_connected()
        self._status = RobotConnectionStatus.CONNECTED if ready else RobotConnectionStatus.DISCONNECTED
        return ready

    def disconnect(self) -> None:
        if self._owns_bridge:
            self.bridge.stop()
        self._status = RobotConnectionStatus.DISCONNECTED

    def is_connected(self) -> bool:
        return self.bridge.is_healthy()

    def submit_task(self, intent: dict) -> RobotCommandResult:
        command_id = uuid.uuid4().hex
        if not self.is_connected() or self._dispatch_verified is None or self.bridge.journal is None:
            return RobotCommandResult(
                command_id=command_id, status=CommandExecutionStatus.FAILED,
                error_message="需要已连接的网关及启用持久化的执行校验入口",
            )
        runtime = (intent.get("conditions") or {}).get("runtime_validation") or {}
        snapshot = ((intent.get("conditions") or {}).get("validation") or {}).get("state_snapshot") or {}
        unit = (runtime.get("task_state") or {}).get("equipment_unit_id") or snapshot.get("unit_id")
        if unit != self.unit_id:
            return RobotCommandResult(
                command_id=command_id, status=CommandExecutionStatus.FAILED,
                error_message="工单单机编号与选定 ROS 驱动不一致",
            )
        try:
            task_id = self._dispatch_verified(intent)
        except DispatchOutcomeUnknown as exc:
            return RobotCommandResult(command_id=command_id, status=CommandExecutionStatus.UNKNOWN,
                                      error_message=str(exc))
        except (RuntimeError, ValueError, OSError) as exc:
            return RobotCommandResult(command_id=command_id, status=CommandExecutionStatus.FAILED,
                                      error_message=str(exc))
        return RobotCommandResult(command_id=command_id, status=CommandExecutionStatus.SENT,
                                  task_id=str(task_id), task_id_hex=f"0x{task_id:X}")

    def cancel_task(self, task_id: str) -> RobotCommandResult:
        return RobotCommandResult(command_id=uuid.uuid4().hex, status=CommandExecutionStatus.FAILED,
                                  error_message="请通过正式工单的执行控制接口取消任务")

    def emergency_stop(self) -> RobotCommandResult:
        return RobotCommandResult(command_id=uuid.uuid4().hex, status=CommandExecutionStatus.FAILED,
                                  error_message="需要已确认的设备控制接口")

    def poll_telemetry(self) -> StandardTelemetrySnapshot:
        telemetry = self.bridge.tracker.latest_telemetry()
        if telemetry is None:
            return StandardTelemetrySnapshot(unit_id=self.unit_id, timestamp_iso="")
        return StandardTelemetrySnapshot(
            unit_id=self.unit_id, timestamp_iso=telemetry.received_at,
            pose_x=telemetry.pose_x, pose_y=telemetry.pose_y, pose_z=telemetry.pose_z,
            vel_x=telemetry.vel_x, vel_y=telemetry.vel_y, vel_z=telemetry.vel_z,
            altitude_m=telemetry.altitude, control_mode=telemetry.ctr_mode,
            health_status=telemetry.health, raw_data=telemetry.raw_msg,
        )
