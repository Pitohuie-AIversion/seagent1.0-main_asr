"""Shared selection of the live ROS runtime policy."""

import os


def live_ros_policy(bridge) -> bool:
    if os.environ.get("SEAGENT_ROS_SITE_MODE") == "real" or os.environ.get("MCP_MODE") == "real":
        return True
    return (getattr(bridge, "gateway_mode", None) == "real"
            or getattr(bridge, "host", None) not in {None, "127.0.0.1", "localhost", "::1"})
