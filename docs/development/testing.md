# SEAgent 1.0 开发与验证

## CPU 开发环境

CPU 管线使用 Linux x86_64、Python 3.12.3 和带 `libopus` 的 FFmpeg。所有虚拟环境由 uv 管理。为测试创建独立环境，避免推理环境里的可选包和 pytest 插件改变结果。在 Ubuntu 上可以用 `sudo apt-get install ffmpeg` 安装系统依赖。

```bash
uv venv --python 3.12.3 "$HOME/.venvs/seagent1.0-test"
uv pip sync --python "$HOME/.venvs/seagent1.0-test/bin/python" requirements/test-cpu.lock
uv pip check --python "$HOME/.venvs/seagent1.0-test/bin/python"
make test
make test-full
```

| 入口 | 验证内容 |
|---|---|
| `make test` | 编译检查、受维护的 CPU 回归（包括 WebM/Opus）、热重载专项、回环 ROS 协议与桥接专项、17 条准入用例 |
| `make test-full` | 历史全量 pytest。用例失败时命令退出非零，可用 JUnit 定位失败及子用例 |
| GPU 工作流 | 真实模型推理和浏览器联调，使用单独的 GPU Runner 和模型环境 |

### 隔离与结果比较

一次运行先复制 Git 跟踪和未忽略的工作区文件，记录提交、工作区是否有修改和快照 SHA-256。每阶段从此快照创建独立工程副本，再启动独立 Python 进程。测试使用单独的 HOME、临时目录、业务产物和日志目录。阶段超时会终止该阶段的进程组。普通 pytest 在收集前关闭两处自动热重载入口。会改写产物路径的遥测测试和需要开启 MCP 的启动测试使用用例级夹具，退出时恢复环境变量并关闭测试服务。热重载专项通过 Flask 手动入口和独立子进程内实际修改临时 YAML 验证；后者会检查类重新加载后的 ASR 错误响应。

命令会打印报告目录，包含 `pipeline.json`、各阶段退出码和日志、pytest JUnit、准入 JSON。需要指定报告路径时，可用以下命令，目录须位于项目外且尚未存在。

```bash
"$HOME/.venvs/seagent1.0-test/bin/python" scripts/test_pipeline.py --suite gate --output /tmp/seagent-gate-example
```

[CPU 工作流](../../.github/workflows/tests.yml) 与本地使用同一个入口。历史全量可通过手动触发工作流并选择 `historical_full` 运行。跨机器比较时，使用相同提交、相同快照 SHA-256 和相同命令，核对报告中 Python、FFmpeg 及依赖版本，再按 JUnit 的用例 ID 比较失败、跳过和超时。对全量失败，先在干净副本单独重跑，再用相反顺序组合重跑。历史全量进程内仍可能有夹具共享状态，独立执行也失败的用例应按各自断言核查。

## GPU 运行与全量回归

GPU 验证使用 Linux x86_64、Python 3.12.3、CUDA 12.8 对应的 PyTorch 运行库，以及磁盘上的 Qwen3.5-9B 和 Qwen ASR。`requirements/gpu.txt` 固定推理、语音和相关兼容性依赖，可在单独环境安装。仓库根目录的 `requirements.txt` 保存历史机器的环境快照。现场已有 CUDA 和模型环境时，可以通过 uv 建立独立环境复验。基础 GPU 环境中的包由服务器维护。

```bash
uv venv --python 3.12.3 .venv-gpu
source .venv-gpu/bin/activate
uv pip install -r requirements/gpu.txt
uv pip check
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
