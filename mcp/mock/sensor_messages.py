"""Synthetic sensor messages for ROS integration tests."""

import time

_SENSOR_TOPICS = {
    "/sensor/depth": "sealien_ctrlpilot_msgmanagement/msg/DepthStatus",
    "/sensor/imu_dvl": "sealien_ctrlpilot_msgmanagement/msg/ImuDvlStatus",
    "/sensor/thruster_status": (
        "sealien_ctrlpilot_msgmanagement/msg/ThrusterStatus"
    ),
    "/system/heartbeat": "sealien_ctrlpilot_msgmanagement/msg/HeartbeatStatus",
}


def _sensor_header() -> dict:
    now_ns = time.time_ns()
    return {
        "stamp": {
            "sec": now_ns // 1_000_000_000,
            "nanosec": now_ns % 1_000_000_000,
        },
        "frame_id": "base_link",
    }


def _timestamp_ms() -> int:
    return int(time.time() * 1000) & 0xFFFFFFFF


def _build_sensor_messages(tick: int) -> dict[str, dict]:
    """Build realistic changing values for the four confirmed sensor topics."""
    phase = tick % 20
    header = _sensor_header()
    timestamp_ms = _timestamp_ms()
    depth = 84.5 + phase * 0.05
    rpm = 1180 + phase * 8
    vector_zero = {"x": 0.0, "y": 0.0, "z": 0.0}

    return {
        "/sensor/depth": {
            "header": header,
            "timestamp_ms": timestamp_ms,
            "depth_m": [round(depth + offset, 2) for offset in (0.0, 0.1, -0.1, 0.05)],
            "temperature_c": [4.2, 4.3, 4.1, 4.2],
        },
        "/sensor/imu_dvl": {
            "header": header,
            "timestamp_ms": timestamp_ms,
            "latitude_deg": 20.815 + phase * 0.000001,
            "longitude_deg": 115.735 + phase * 0.000001,
            "altitude_m": -depth,
            "velocity_mps": {"x": 0.32, "y": 0.04, "z": -0.01},
            "linear_acceleration_mps2": vector_zero,
            "roll_deg": round(1.0 + phase * 0.02, 2),
            "pitch_deg": -0.5,
            "yaw_deg": round(87.0 + phase * 0.1, 2),
            "angular_velocity_dps": {"x": 0.01, "y": 0.02, "z": 0.1},
            "angular_acceleration_mps2": vector_zero,
            "heading_turns": 0,
            "imu_status_code": 0,
            "imu_error_code": 0,
            "poweron_calibrating": 9,
            "dvl_velocity_mps": {"x": 0.31, "y": 0.04, "z": -0.01},
            "dvl_velocity_bottom_mps": {"x": 0.30, "y": 0.03, "z": -0.01},
            "dvl_height": round(2.5 + phase * 0.01, 2),
            "dvl_status": 7,
        },
        "/sensor/thruster_status": {
            "header": header,
            "timestamp_ms": timestamp_ms,
            "speed_rpm": [rpm, -rpm, rpm - 30, -(rpm - 30)] + [0] * 8,
            "power_w": [42, 41, 40, 40] + [0] * 8,
            "temperature_c": [286, 288, 285, 287] + [0] * 8,
            "thruster_status_code": [0] * 12,
            "thruster_error_code": [0] * 12,
            "power_lock": 0,
        },
        "/system/heartbeat": {
            "header": header,
            "timestamp_ms": timestamp_ms,
            "type": 1,
            "system_status": 0,
            "mavlink_version": 3,
        },
    }


