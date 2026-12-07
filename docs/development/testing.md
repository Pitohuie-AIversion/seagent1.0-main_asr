# SEAgent 1.0 开发与验证

## CPU 开发环境

CI 使用 Linux 和 Python 3.12.3。`requirements/base.txt` 固定基础运行依赖，`requirements/test.txt` 固定 CPU 测试依赖。使用独立环境可以复验 CI 的安装结果。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements/test.txt
python -m pip check
python -m src.runtime_config --profile cpu
```

从工程根目录执行以下受维护的测试。未指定 `SEAGENT_TEST_RESULT_DIR` 时，pytest 使用一次性产物目录。

```bash
python -m compileall -q backend_logging.py run.py web_backend.py src regression/seagent1
TRANSFORMERS_OFFLINE=1 HF_HUB_OFFLINE=1 ENABLE_MCP=0 \
  python -m pytest -q regression/seagent1 tests/test_runtime_config.py \
    tests/test_backend_request_logging.py tests/test_dispatch_recovery.py tests/test_asr_api.py tests/test_asr_hot_reload.py \
    tests/test_environment_config_contract.py tests/test_task_patch.py tests/test_payload_mutation_restoration.py
python regression/seagent1/run_suite.py --suite full --layer admission --output /tmp/seagent1-admission.json
```

[CPU 工作流](../../.github/workflows/tests.yml) 在工程分支提交和主分支 PR 上运行以上验证，将依赖预检、JUnit、pytest 日志和 17 条准入结果归档。单元用例检验确定性逻辑和接口边界。准入用例以结构化数据检查实际约束。

## GPU 运行与全量回归

GPU 验证使用 Linux x86_64、Python 3.12.3、CUDA 12.8 对应的 PyTorch 运行库，以及磁盘上的 Qwen3.5-9B 和 Qwen ASR。`requirements/gpu.txt` 固定推理、语音和相关兼容性依赖，可在单独环境安装。仓库根目录的 `requirements.txt` 保存历史机器的环境快照。现场已有 CUDA 和模型环境时，可以在继承其系统包的独立 venv 中安装 GPU 约束，再运行 `pip check`。P2 使用此方式复验，基础 GPU 环境中的包继续由服务器维护。

```bash
python3.12 -m venv .venv-gpu
source .venv-gpu/bin/activate
python -m pip install -r requirements/gpu.txt
python -m pip check
python -m src.runtime_config --profile gpu
python regression/seagent1/run_suite.py --suite full --output /tmp/seagent1-full.json
```

| 配置 | 用途 |
|---|---|
| `SEAGENT_LLM_MODEL_PATH` | Qwen 对话模型目录，缺省沿用当前服务器的 `/root/autodl-tmp/model/Qwen3.5-9B` |
| `SEAGENT_ASR_MODEL_PATH` | ASR 模型目录，优先覆盖 `config/asr.yaml` 中的 `model_path` |
| `SEAGENT_GPU_PYTHON` | GitHub 自建 GPU Runner 上准备好的 Python 解释器绝对路径 |
| `SEAGENT_RESULT_DIR` | 服务侧任务与历史产物目录 |
| `SEAGENT_LOG_DIR` | 服务日志目录，缺省沿用 `/root/autodl-tmp/log` |
| `SEAGENT_LOG_TASK_FIELDS=1` | 排障时额外打印任务字段，缺省关闭 |

GPU 预检输出 Python 与推理包版本、可见 CUDA 设备、模型配置指纹和缺失权重分片。真实模型回归在独立临时目录内执行，关闭 ROS 连接并隔离任务产物。报告中的 `complete` 和 `expected_cases` 可用来区分部分结果和完整结果。一次执行对应一份 JSON 和同名日志，同一版本也可以按 `admission`、`intake`、`e2e` 分层验证。用例来源和基线对照见[回归集说明](../../regression/seagent1/README.md)。

[GPU 工作流](../../.github/workflows/real-e2e.yml) 提供真实模型版本化回归，后续作业继续执行现有浏览器及独立 ASR 验证。自建 Runner 需提前准备模型、Python 环境和浏览器作业使用的语音夹具。工作流保存预检、结构化结果和推理日志。

## 运行日志

聊天、语音识别、翻译和机器人状态写入会记录 `api_request` JSON 事件。用 HTTP 响应的 `X-Request-ID` 对应日志中的 `request_id`，可以找到状态码和耗时。聊天事件还包含状态迁移和相关约束编号。日志事件只记录排障元数据，原始任务内容仍由各业务接口按原有规则处理。

ROS 下发状态、故障恢复入口和本地模拟验收见[工单下发恢复与模拟联调](dispatch-recovery.md)。
