"""
test_run_startup.py
====================
针对 run.py 启动脚本与 MCP 自动注入流程的测试套件

场景：
  - 测试在 OFFLINE_MOCK 模式下调用 startup()，拉起本地 Mock rosbridge 并完成 Web MCP 初始化
"""

import os
import socket
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "mcp"))


class TestRunStartupMCP(unittest.TestCase):

    def setUp(self):
        import run
        import web_backend
        from src.simulated_time import SimulatedTime

        self.enterContext(patch.dict(os.environ, {
            "OFFLINE_MOCK": "1", "ENABLE_MCP": "1", "MCP_HOST": "127.0.0.1",
            "MCP_MODE": "mock", "MCP_EMBEDDED_MOCK": "1",
        }))
        self.enterContext(patch.object(run, "get_simulated_time", return_value=SimulatedTime()))
        self.enterContext(patch.object(run, "_mock_rosbridge_srv", None))
        self.enterContext(patch.multiple(
            web_backend, _shared_llm=None, _shared_kb=None, _shared_asr=None, _shared_mcp_bridge=None,
        ))
        self.external_rosbridge = None
        self.addCleanup(self._stop_startup_services)

    def _stop_startup_services(self):
        import run
        import web_backend

        bridge = web_backend.get_mcp_bridge()
        if bridge is not None:
            bridge.stop()
        if run._mock_rosbridge_srv is not None:
            run._mock_rosbridge_srv.stop()
        if self.external_rosbridge is not None:
            self.external_rosbridge.stop()

    def test_mock_startup_with_mcp(self):
        """验证 OFFLINE_MOCK=1 下 startup() 正确引导 MCP 桥接服务"""
        import run
        import web_backend

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        os.environ["MCP_PORT"] = str(port)
        run.startup()
        time.sleep(0.3)

        bridge = web_backend.get_mcp_bridge()
        self.assertIsNotNone(bridge)
        self.assertTrue(bridge.is_healthy())
        self.assertEqual(bridge.port, port)
        gateway = web_backend.app.test_client().get("/api/mcp/gateway").get_json()["gateway"]
        self.assertEqual(gateway["locked_fields"], ["host", "port", "mode"])

    def test_offline_models_can_connect_to_external_rosbridge(self):
        """离线模型模式可连接独立 Mock rosbridge，而不重复占用其端口。"""
        from mcp.shim.mock_rosbridge_server import MockRosbridgeServer
        import run
        import web_backend

        self.external_rosbridge = MockRosbridgeServer(port=0)
        self.external_rosbridge.start()
        os.environ["MCP_PORT"] = str(self.external_rosbridge.port)
        os.environ["MCP_EMBEDDED_MOCK"] = "0"

        run.startup()
        time.sleep(0.3)

        bridge = web_backend.get_mcp_bridge()
        self.assertIsNotNone(bridge)
        self.assertTrue(bridge.is_healthy())
        self.assertEqual(bridge.port, self.external_rosbridge.port)
        self.assertIsNone(run._mock_rosbridge_srv)


class TestRunPortCheck(unittest.TestCase):
    def test_occupied_port_leaves_existing_listener_alive(self):
        from run import check_port_available

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            with self.assertRaisesRegex(RuntimeError, str(port)):
                check_port_available(port)
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass

    def test_available_port_can_be_checked(self):
        from run import check_port_available

        check_port_available(0, "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
