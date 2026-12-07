"""ROS fleet views and a purely simulated weak-link lab."""

import json
import os
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from src.robot_gateway import ROS2BridgeDriver, RobotGateway, SimulatedRobotDriver
from src.weak_comm import (
    AcousticARQSession, AcousticChannelSimulator, decode_task_intent, encode_task_intent,
)


def create_ros_lab(get_bridge, operator_allowed) -> Blueprint:
    lab = Blueprint("ros_lab", __name__)

    def fleet() -> RobotGateway:
        gateway = RobotGateway()
        bridge = get_bridge()
        unit_id = os.getenv("SEAGENT_ROS_UNIT_ID")
        if bridge is not None and unit_id:
            gateway.register_driver(ROS2BridgeDriver(unit_id, bridge=bridge), is_default=True)
        else:
            driver = SimulatedRobotDriver(unit_id="SIM-ROV-001")
            driver.connect()
            gateway.register_driver(driver, is_default=True)
        return gateway

    @lab.get("/api/dev/gateway/drivers")
    def drivers():
        if not operator_allowed(get_bridge()):
            return jsonify({"code": 403, "msg": "机群网关需要运维凭据"}), 403
        return jsonify({"ok": True, "code": 200, "drivers": fleet().list_drivers()})

    @lab.get("/api/dev/gateway/telemetry")
    def telemetry():
        if not operator_allowed(get_bridge()):
            return jsonify({"code": 403, "msg": "机群遥测需要运维凭据"}), 403
        gateway = fleet()
        snapshots = gateway.poll_fleet_telemetry()
        now = datetime.now(timezone.utc)
        result = {}
        for driver in gateway.list_drivers():
            unit_id = driver["unit_id"]
            snapshot = snapshots[unit_id]
            connected = driver["is_connected"]
            status = snapshot.monitoring_state(connected, now)
            data = snapshot.to_dict() if snapshot.timestamp_iso else {"unit_id": unit_id}
            simulated = driver["driver_name"] == "simulated_driver"
            if not simulated:
                simulated = get_bridge().gateway_mode == "mock"
            result[unit_id] = {**data, "source": "simulator" if simulated else "device",
                               "connected": connected, "telemetry_state": status}
        return jsonify({"ok": True, "code": 200, "fleet_telemetry": result})

    @lab.post("/api/dev/weak-comm/encode-task")
    def encode_task():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("intent"), dict):
            return jsonify({"code": 400, "msg": "请提供 intent 对象"}), 400
        intent = payload["intent"]
        seq = payload.get("seq", 1)
        if type(seq) is not int or not 0 <= seq <= 65535:
            return jsonify({"code": 400, "msg": "seq 必须是在 0..65535 的整数"}), 400
        try:
            original = len(json.dumps(intent, ensure_ascii=False, allow_nan=False).encode())
            frame = encode_task_intent(intent, seq=seq)
            decoded = decode_task_intent(frame)
        except (TypeError, ValueError, OverflowError) as exc:
            return jsonify({"code": 400, "msg": str(exc)}), 400
        return jsonify({"ok": True, "code": 200, "original_size_bytes": original,
                        "compressed_size_bytes": len(frame),
                        "compression_ratio": f"{original / len(frame):.1f}x",
                        "frame_hex": frame.hex(), "decoded_verification": decoded})

    @lab.post("/api/dev/weak-comm/simulate")
    def simulate():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"code": 400, "msg": "请求必须是 JSON 对象"}), 400
        loss = payload.get("packet_loss_rate", 0.3)
        count = payload.get("packet_count", 5)
        if type(loss) not in (int, float) or not 0 <= loss <= 1 or type(count) is not int or not 1 <= count <= 100:
            return jsonify({"code": 400, "msg": "丢包率须在 0..1，包数须在 1..100"}), 400
        simulator = AcousticChannelSimulator(packet_loss_rate=loss, random_seed=42)
        session = AcousticARQSession()
        results = []
        for seq in range(1, count + 1):
            frame = encode_task_intent({"intent_id": f"TI_WEAK_{seq}", "task_type": "pipeline_inspection"}, seq=seq)
            received = simulator.transmit(frame)
            parsed = session.receive_frame(received)[0] if received is not None else None
            results.append({"seq": seq, "status": "DELIVERED" if received else "DROPPED",
                            "crc_ok": parsed is not None})
        return jsonify({"ok": True, "code": 200, "simulation_stats": {
            "packets_transmitted": simulator.packets_transmitted, "packets_dropped": simulator.packets_dropped,
            "loss_rate_simulated": loss, "results": results,
        }})

    return lab
