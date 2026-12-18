"""
run.py - 应用启动入口（完全离线版本）
"""

import logging
import os
import socket

from backend_logging import setup_backend_logging


def _ensure_positive_int_env(name: str, default: str) -> None:
    value = os.environ.get(name, "").strip()
    if not value.isdigit() or int(value) <= 0:
        os.environ[name] = default


_ensure_positive_int_env("OMP_NUM_THREADS", "1")
_ensure_positive_int_env("MKL_NUM_THREADS", "1")

import sys
import time
from pathlib import Path
from flask import request, jsonify

import web_backend
from web_backend import app

sys.path.insert(0, str(Path(__file__).parent))

from src.llm_client import LLMClient
from src.knowledge_retriever import KnowledgeBase
from src.dialogue_manager import DialogueManager
from src.dispatch_journal import DispatchJournal
from src.review_events import review_event_worker
from src.result_paths import get_result_dir, get_task_dir
from src.runtime_config import llm_model_path, load_asr_config
from src.simulated_time import get_simulated_time
from src.asr_service import ASRConfig, ASRService, RemoteASRService
from src.model_http import ModelHTTP
from scripts.ensure_local_models import ASR_ID, ASR_URL, QWEN_ID, QWEN_URL, ensure_service, model_ready

# 强制离线
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

LOCAL_MODEL_PATH = str(llm_model_path())
PORT = int(os.environ.get("PORT", "8890"))

# ====================== 配置路径（与你的代码一致）======================
CONFIG_DIR = Path(__file__).parent / "config"
# ======================================================================

def check_port_available(port: int, host: str = "0.0.0.0") -> None:
    """Start model initialization only if the web address can be bound."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as exc:
            raise RuntimeError(
                f"无法绑定 Web 地址 {host}:{port}。请检查占用或权限，或使用 PORT 选择其他端口。"
            ) from exc



def load_asr_service() -> ASRService:
    cfg, raw_model_path = load_asr_config(CONFIG_DIR)

    asr = ASRService(
        ASRConfig(
            model_path=raw_model_path,
            device=cfg.get("device", "auto"),
            language=cfg.get("language", "Chinese"),
            max_new_tokens=int(cfg.get("max_new_tokens", 256)),
            max_inference_batch_size=int(cfg.get("max_inference_batch_size", 1)),
        )
    )
    asr.load()
    return asr


def startup():
    # 启动模拟计时器（默认使用系统时间）
    sim_time = get_simulated_time()
    sim_time.start()
    print("⏱️ 模拟时间模块已启动，当前时间:", sim_time.get_current_time().strftime("%Y-%m-%d %H:%M:%S"))

    if os.environ.get("OFFLINE_MOCK") == "1" or os.environ.get("SEAGENT_OFFLINE_MOCK") == "1":
        print("🛠️ OFFLINE_MOCK 模式开启，跳过 vLLM 和 ASR 模型物理加载！")
        kb = KnowledgeBase()
        llm_client = LLMClient(None, None)
        manager = DialogueManager(llm_client, kb)
        web_backend.init_manager(manager)
        
        asr_service = ASRService(ASRConfig(model_path=Path("mock")))
        asr_service.load()
        web_backend.init_asr_service(asr_service)

        # 启动 MCP 桥接服务 (OFFLINE_MOCK 模式自动连通 Mock 9091)
        _init_mcp_service_if_requested(kb, is_mock=True)
        print("✅ Mock models loaded successfully (Dry Run Mode)")
        return

    model_backend = os.environ.get("SEAGENT_MODEL_BACKEND", "shared")
    if model_backend == "shared":
        kb = start_shared_models()
        _init_mcp_service_if_requested(kb, is_mock=False)
        return
    if model_backend != "embedded":
        raise ValueError("SEAGENT_MODEL_BACKEND must be shared or embedded")

    # 延迟导入：仅在全量启动时引入 vllm/torch，避免 mock 模式崩溃
    import torch
    from vllm import LLM
    from transformers import AutoTokenizer

    print("Loading tokenizer...")
    tok = AutoTokenizer.from_pretrained(
        LOCAL_MODEL_PATH,
        trust_remote_code=True,
        local_files_only=True,
    )

    print("Loading vLLM model...")
    llm_engine = LLM(
        model=LOCAL_MODEL_PATH,
        trust_remote_code=True,
        dtype="bfloat16" if torch.cuda.is_bf16_supported() else "float16",
        max_num_seqs=4,
        enable_prefix_caching=True,
    )

    print("Loading knowledge base...")
    kb = KnowledgeBase()

    llm_client = LLMClient(llm_engine, tok)
    manager = DialogueManager(llm_client, kb)
    web_backend.init_manager(manager)

    # 预热后端核心 JSON Schema 与基本推理
    _warmup_llm_client(llm_client)

    #增加asr模块260611
    print("Loading ASR model...")
    try:
        asr_service = load_asr_service()
        web_backend.init_asr_service(asr_service)
        if asr_service.is_degraded:
            print("⚠️ ASR model unavailable; ASR requests will fail closed")
        else:
            print(f"ASR model loaded successfully on {asr_service.device}")
    except Exception as exc:
        print(f"⚠️ ASR initialization failed ({exc}); ASR requests will return unavailable")
        web_backend.init_asr_service(None)

    _init_mcp_service_if_requested(kb, is_mock=False)
    print("✅ Model loaded successfully")


def _connect_shared_model(service, url, model, key, *, reuse_only):
    if not reuse_only:
        return ensure_service(service, url, model, key)
    if not model_ready(url, model, key):
        raise RuntimeError(f"Existing model {model} is unavailable at {url}")
    return "reused"


def start_shared_models(*, reuse_only=False, enable_asr=True):
    logger = logging.getLogger(__name__)
    qwen_url = os.environ.get("SEAGENT_MODEL_URL", QWEN_URL)
    qwen_id = os.environ.get("SEAGENT_SERVED_MODEL_NAME", QWEN_ID)
    qwen_key = os.environ.get("SEAGENT_MODEL_API_KEY")
    status = _connect_shared_model("qwen4", qwen_url, qwen_id, qwen_key, reuse_only=reuse_only)
    logger.info("Qwen4 service %s at %s", status, qwen_url)
    kb = KnowledgeBase()
    web_backend.init_manager(DialogueManager(LLMClient(remote=ModelHTTP(qwen_url, qwen_id, qwen_key)), kb))

    if not enable_asr:
        web_backend.init_asr_service(None)
        return kb

    asr_url = os.environ.get("SEAGENT_ASR_URL", ASR_URL)
    asr_id = os.environ.get("SEAGENT_ASR_MODEL_NAME", ASR_ID)
    asr_key = os.environ.get("SEAGENT_ASR_API_KEY")
    try:
        asr_config, _ = load_asr_config(CONFIG_DIR)
        status = _connect_shared_model("asr", asr_url, asr_id, asr_key, reuse_only=reuse_only)
        web_backend.init_asr_service(
            RemoteASRService(ModelHTTP(asr_url, asr_id, asr_key), asr_config.get("language", "Chinese"))
        )
        logger.info("ASR service %s at %s", status, asr_url)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.error("ASR unavailable: %s", exc)
        web_backend.init_asr_service(None)
    return kb


def _warmup_llm_client(llm_client: LLMClient) -> None:
    """在对外提供 HTTP 服务之前，预热 JSON Schema FSM 编译与核心 Token 缓存"""
    if llm_client.is_mock:
        return
    print("🔥 预热 LLM 引擎...")
    start_t = time.time()
    try:
        warmup_msgs = [{"role": "user", "content": "你好"}]
        llm_client.generate_text(warmup_msgs, max_tokens=32)
        elapsed = time.time() - start_t
        print(f"⚡ LLM 预热完成，耗时 {elapsed:.2f} 秒")
    except Exception as exc:
        print(f"⚠️ LLM 预热跳过: {exc}")


_mock_rosbridge_srv = None


def _init_mcp_service_if_requested(kb, is_mock: bool = False, *, strict_mock=False):
    """Initialize one bridge with the configured runtime policy."""
    global _mock_rosbridge_srv
    enabled = os.environ.get("ENABLE_MCP")
    if not strict_mock and (enabled == "0" or not (enabled == "1" or "--mcp" in sys.argv or is_mock)):
        return

    from mcp.core.bridge_service import SEAgentMCPBridgeService
    from mcp.core.runtime_config import GatewayOverride, load_ros2_runtime_config
    from mcp.mock.mock_rosbridge_server import MockRosbridgeServer

    runtime = Path(os.environ.get("SEAGENT_ROS2_RUNTIME_CONFIG") or CONFIG_DIR / "ros2_runtime.yaml")
    protocol = CONFIG_DIR / "ros2_protocol_spec.yaml"
    server = None
    try:
        config = load_ros2_runtime_config(runtime, protocol)
        embedded = is_mock and os.environ.get("MCP_EMBEDDED_MOCK", "1") != "0"
        port = os.environ.get("MCP_PORT")
        if strict_mock:
            server = MockRosbridgeServer(port=0)
            server.start()
            _mock_rosbridge_srv = server
            override = GatewayOverride("127.0.0.1", server.port, "mock")
        elif embedded:
            override = GatewayOverride("127.0.0.1", 9091 if port is None else int(port), "mock")
        else:
            override = GatewayOverride(
                host=os.environ.get("MCP_HOST"), port=None if port is None else int(port), mode=os.environ.get("MCP_MODE"),
            )
        gateway = override.apply(config.gateway)
        if (not gateway.host or len(gateway.host) > 253 or any(char.isspace() for char in gateway.host)
                or not 1 <= gateway.port <= 65535 or gateway.mode not in {"real", "mock"}):
            raise ValueError("MCP_HOST、MCP_PORT 或 MCP_MODE 非法")
        if embedded and _mock_rosbridge_srv is None:
            server = MockRosbridgeServer(port=gateway.port)
            server.start()
            _mock_rosbridge_srv = server
        os.environ.setdefault("SEAGENT_ROS2_ID_DIR", str(get_result_dir(create=True)))

        bridge = SEAgentMCPBridgeService(
            state_info=getattr(kb, "state_info", None), connect_timeout=3.0,
            journal=DispatchJournal(get_task_dir(create=True)),
            runtime_config_path=runtime, protocol_config_path=protocol, gateway_override=override,
        )
        web_backend.init_mcp_bridge_service(bridge)
        bridge.start()
    except Exception as exc:
        if strict_mock:
            if server is not None:
                server.stop()
            raise
        import logging
        logging.getLogger(__name__).warning("MCP 桥接服务暂不可用: %s", exc)


if __name__ == "__main__":
    check_port_available(PORT)
    if os.environ.get("SEAGENT_MODEL_BACKEND", "shared") == "shared":
        state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "seagent1.0"
        os.environ.setdefault("SEAGENT_LOG_DIR", str(state_dir / "log"))
        os.environ.setdefault("SEAGENT_RESULT_DIR", str(state_dir / "result"))
    setup_backend_logging()
    startup()
    print(f"🌐 Server running at http://localhost:{PORT}")
    with review_event_worker(web_backend.scan_due_review_events):
        app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
