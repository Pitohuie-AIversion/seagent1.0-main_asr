"""
mcp.mock
========
SEAgent 本地仿真服务器与适配器包
"""

import sys
from pathlib import Path

MOCK_DIR = Path(__file__).resolve().parent
if str(MOCK_DIR) not in sys.path:
    sys.path.insert(0, str(MOCK_DIR))

from .mock_rosbridge_server import MockRosbridgeServer


def __getattr__(name):
    """Load optional MCP tooling only when a caller requests it."""
    if name == "mock_ros2_mcp_app":
        try:
            from .mock_ros2_mcp_server import mcp
        except ImportError:
            return None
        return mcp
    if name in {"SeagentROS2MCPAdapter", "TASK_TYPE_MAPPING"}:
        from . import seagent_mcp_adapter
        return getattr(seagent_mcp_adapter, name)
    if name == "run_mcp_bridge_main":
        from .run_mcp_bridge import main
        return main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "MockRosbridgeServer",
    "mock_ros2_mcp_app",
    "SeagentROS2MCPAdapter",
    "TASK_TYPE_MAPPING",
    "run_mcp_bridge_main",
]
