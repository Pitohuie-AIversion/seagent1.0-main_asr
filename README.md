# SEAgent 1.0 (深海多 Agent 任务规划与 ASR 交互系统)

> 基于多 Agent 架构的深海作业任务规划、强约束对话管理与语音/文本多模态交互系统。

---

## 1. 项目解决的问题

深海水下机器人（ROV/AUV）作业具有海况复杂、设备层级繁多、物理限制（水深、载荷、机械臂能力）严苛的特点。传统交互系统容易遇到：
- **任务参数丢失与混淆**：多轮对话中用户补充或修改参数时容易导致已有槽位被误覆盖或混淆。
- **查询与写入不分**：用户询问设备能力或状态时，提取器误将提问词更新至任务状态。
- **静态历史替代动态遥测**：系统使用历史对话数据而非机器人实时遥测状态进行物理安全校验。
- **任务文件并发安全隐患**：任务落盘过程中由于并发覆盖、半写入或重名导致任务 JSON 损坏。

SEAgent 通过 **WRITE/QUERY 双通道路由**、**SlotStore 统一状态中心**、**实时遥测物理约束校验** 以及 **TaskIntent 排他锁原子持久化**，为上述问题提供状态隔离与发布保护。

---

## 2. 当前核心能力与模块成熟度边界

当前支持管缆巡检、管缆埋设和采油树控制面板阀门插拔三类模板。拔出任务可归档，但当前 ROS 2 协议不支持拔出指令，执行派发会阻断；详见 [执行下发契约](docs/execution_dispatch_contract.md)。

### 2.1 生产主链路能力（默认启用）

- **多模态自然语言交互**：支持文本输入与基于 Qwen ASR 的语音转写输入，结合领域词汇+上下文纠错与油田实体 Link 打分匹配。
- **结构化语义路由与 Pydantic SSOT 抽取（ADR-005）**：以 `InteractionPlan.operation` 组织路由，低置信度写操作和模型协议失败转入澄清；`src/extraction/schemas.py` 基于 Pydantic v2 定义结构化契约并编译为 `xgrammar` 兼容 JSON Schema，`ParameterExtractor` 支持不污染 `SlotStore` 的有界校验失败自修复重试。
- **WRITE / QUERY 意图解耦**：精准区分写任务参数 (`WRITE`) 与读知识/状态 (`QUERY`)，确保查询交互绝对不污染任务状态。
- **SlotStore 状态中心**：提供 Single Source of Truth，支持全局版本自增、只读快照断言与事务回滚。
- **物理与海况强约束校验**：集成水深、海况、载荷及机器人在 `config/state.yaml` 中的实时遥测状态校验；硬约束失败直接阻断，软约束仅在明确确认后放行。
- **TaskIntent 原子落盘与隔离保护**：基于 Staging 暂存区、跨进程排他锁 `TaskPublishLock`、`os.link` 无覆盖提交、自属 `.claimed_*` 清理与 `quarantine` 异常文件隔离（`src/dispatch/storage/`），确保任务文件全有或全无落盘。
- **ROS 2 MCP 执行派发（可选集成）**：经由 `src/dispatch/task_dispatch.py` 与 `mcp/ros-mcp/` 对接 `rosbridge` 下发与系统状态跟踪（需运行配置与桥接端）。
- **OpenTelemetry 分布式链路追踪 (`src/observability/`)**：支持内存环形缓冲导出、`OTLPSpanExporter`，并对 LLM 调用与 MCP 工具/派发记录标准 `gen_ai.*` / `mcp.*` 属性（默认严格不采集原始 Prompt/Completion 与敏感凭证）。

### 2.2 实验演练与原型扩展模块（挂载于 `/api/dev/*` 与控制台）

> [!NOTE]
> 以下模块已在代码库中实现并附带独立单元测试，但**当前仅挂载于 `/api/dev/*`（`src/web/routes/dev.py`）与 [Mission Control 控制台](frontend/ros2_dashboard.html)**，尚未接入 `DialogueManager` 生产主发布流；`config/features.yaml` 中 `v2` 与网关开关默认均为 `false`。

- **DAG 任务拓扑与分层调度 (`src/task_graph/`)**：将意图分解为原子子任务节点，基于 Kahn 算法计算拓扑分层执行批次，支持 Mermaid 导出与基础机群分配。
- **水下 4D 世界模型与空间安全原型 (`src/world_model/`)**：基于配置加载油田设施、矩形禁入区与 3D/4D 旁通航线规划原型。
- **机器人抽象层网关原型 (`src/robot_gateway/`)**：定义 `BaseRobotDriver`，包含 `SimulatedRobotDriver` 与 `ROS2BridgeDriver`（`robot_gateway_enabled: false` 时主流程不调用）。
- **水下弱通信帧原型 (`src/weak_comm/`)**：实现 32 字节二进制编解码、CRC-16 与内存级 ARQ / 存储转发仿真。
- **动态重规划与流程编排原型 (`src/replanning/`, `src/orchestration/`)**：包含基于规则触发的 DAG 自愈演示、`MissionOrchestrator` 与 `FlightRecorder`（默认日志落盘至仓库外运行时目录）。
- **Mission Control 控制台 (`frontend/ros2_dashboard.html`)**：集成遥测监控、双后端探测、物理工具台、机群网关与 DAG/路径演练面板。

---

## 3. 简化系统架构图

```mermaid
flowchart TD
    UserInput[用户输入 / ASR语音转写] --> IntentRouter[IntentRouter 意图路由器]
    IntentRouter -->|READ / CLARIFY 生产主链路| KnowledgeQuery[_handle_non_task_route 只读保护 & 知识/状态查询]
    IntentRouter -->|WRITE 生产主链路| Extractor[ParameterExtractor Pydantic SSOT + 有界校验自修复]
    Extractor --> SlotStore[SlotStore 状态中心 Single Source of Truth]
    SlotStore --> Validator[Validator 软/硬约束门禁]
    Validator --> TaskIntentBuilder[TaskIntentBuilder 原子提交 / quarantine 隔离]
    TaskIntentBuilder --> TaskIntentPersistence[(TaskIntent JSON 不可覆盖持久化)]
    TaskIntentPersistence -->|可选生产派发| TaskDispatch[task_dispatch.py -> ROS 2 MCP Bridge]

    Dashboard[Mission Control / api dev 原型演练入口] -.->|未接入主发布流| MissionOrchestrator[MissionOrchestrator 原型编排]
    MissionOrchestrator -.-> TaskGraph[TaskGraph / Replanning 原型]
    MissionOrchestrator -.-> WorldModel[SubseaWorldModel 4D 原型]
    MissionOrchestrator -.-> RobotGateway[RobotGateway / WeakComm 原型]
```

---

## 4. 仓库主要目录说明

```
.
├── config/              # 业务与系统配置文件 (ASR, 资产, 物理约束, 地理环境, 机器人舰队, 状态)
├── docs/                # 正式项目文档体系 (架构总览, 开发测试指南, ADR 决策记录, 阶段进度报表)
├── requirements/        # Python 依赖管理 (base.txt, test.txt, gpu.txt)
├── src/                 # 系统核心 Python 源码模块
│   ├── asr/             # ASR 语音转写服务与领域专有名词纠偏
│   ├── temporal/        # 时间语义抽取、相对时间计算与时间范围引擎
│   ├── slots/           # 槽位存储 (SlotStore)、版本控制、候选仲裁与快照持久化
│   ├── validation/      # 规则引擎、空间范围校验、综合约束门禁与遥测安全
│   ├── dispatch/        # TaskIntent 构建、原子发布 (Staging/Lock)、派发与适配器
│   ├── extraction/      # NLU 槽位抽取、语义规范化、Prompt 模板与油田实体对齐
│   ├── session/         # 对话会话生命周期、影子跟踪、交互计划与意图路由
│   ├── handlers/        # DialogueManager 状态机各业务处理子模块
│   ├── knowledge/       # 油田知识图谱、设备层次图与本体查询引擎
│   ├── task_graph/      # 有向无环图 (DAG) 任务拓扑与多机协同分配
│   ├── world_model/     # 水下 4D 世界模型与空间安全防御引擎
│   ├── robot_gateway/   # 机器人抽象层 (RAL) 与机群驱动网关
│   ├── weak_comm/       # 水下微弱声学通信、32字节紧凑编码与 ARQ 重传
│   ├── replanning/      # 执行反馈驱动的动态重规划与容灾自愈引擎
│   ├── orchestration/   # 水下任务全流程编排与闭环执行引擎
│   ├── observability/   # OpenTelemetry 链路追踪与指标度量
│   ├── llm_backends/    # 双卡 vLLM / Mock / API 大模型统一推理后端
│   ├── tools/           # 水下 ROV 8 大物理作业工具注册表
│   ├── types/           # 核心数据结构与路由类型定义
│   ├── utils/           # 跨进程文件锁与通用辅助工具
│   └── web/             # Web API 蓝图路由与 SSE 服务端点
├── frontend/            # 前端交互 Web 资源 (ros2_dashboard.html, js/, css/)
├── tests/               # 自动化单元测试与回归测试套件
├── run.py               # 系统主入口服务
├── web_backend.py       # Web 后端 API 服务
├── CONTRIBUTING.md      # 团队协作与贡献指南
└── CHANGELOG.md         # Keep a Changelog 格式演进历史
```


---

## 5. 快速开始与启动方式

### 5.1 环境准备与依赖安装

```bash
# 1. 安装 CPU 测试依赖，与普通 CI 对齐
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -e '.[test]'

# 2. 真实模型环境需要 GPU 推理依赖；请使用独立环境
# python -m pip install -e '.[test,gpu]'
```

### 5.2 启动主服务

先选择运行模式：

```bash
# 无需下载或加载本地模型的接口/前端联调模式
OFFLINE_MOCK=1 ENABLE_MCP=0 python run.py

# 真实本地模型模式；需要 GPU extra 及本地 Qwen 模型目录
TRANSFORMERS_OFFLINE=1 HF_HUB_OFFLINE=1 \
LOCAL_MODEL_PATH=/path/to/Qwen3.5-9B \
python run.py

# 单张 RTX PRO 6000 96 GB，同卡运行 Qwen3.8-27B BF16 和 Qwen3-ASR-1.7B
CUDA_VISIBLE_DEVICES=0 /root/miniconda3/envs/seagent/bin/python run.py --full
```

`--full` 默认使用 `/root/autodl-tmp/model/Qwen3.8-27B` 和
`/root/autodl-tmp/model/Qwen3-ASR-1.7B`。所有对话角色使用同一个本地引擎。
引擎的上下文上限为 65,536 tokens，调度序列上限为 4，vLLM 显存比例为 0.80。其余显存供同卡 ASR 和运行时使用。
更换权重存放位置时可设置 `LOCAL_MODEL_PATH` 和 `SEAGENT_ASR_MODEL_PATH`，ASR 设备可由 `SEAGENT_ASR_DEVICE` 指定。
主模型预热和 ASR 加载成功后，工作台通过同一端口提供 `POST /api/chat`、`POST /api/chat/stream` 和 `POST /api/asr`。
英文工作台上传录音时带上表单字段 `language=English` 和 `translate_to_chinese=false`，将英文原文填入输入框，点击发送后才进入对话。
其他客户端只传 `language=English` 时，`text` 仍返回英文原文，`corrected_text` 默认返回译成中文后经术语纠正的文本。

`run.py` 默认走真实模型模式，并从 `LOCAL_MODEL_PATH`、`SEAGENT_MODEL_DIR`
或 `/root/autodl-tmp/model/Qwen3.5-9B` 读取模型。没有本地模型或 GPU 依赖时，
请使用 `OFFLINE_MOCK=1`。

真实 ASR 还需安装提供 `qwen_asr.Qwen3ASRModel` 的运行包，并在
`config/asr.yaml` 中配置本地 ASR 模型路径。仓库的 GPU 依赖列表未包含该包；
ASR 加载失败时语音接口返回不可用。Mock 模式只用于接口和页面联调，不代表真实模型效果。

开发配置刷新默认关闭。仅在本机开发时，可添加 `SEAGENT_ENABLE_CODE_RELOAD=1`
启用自动检测和 `/api/dev/reload`；`DISABLE_HOT_RELOAD=1` 始终优先禁用自动刷新。
该入口支持 task_schemas、robot_fleet、assets、constraints、oilfield、state 的 YAML 配置。
Python 源码、模型和 ASR 等启动期配置变化会提示重启，不再局部替换 Python 模块。
ROS 2 运行配置的独立重载不受此开关影响。

服务启动后，在浏览器打开 [http://localhost:8890](http://localhost:8890) 使用对话页面，或打开 [监控页面](http://localhost:8890/dashboard)。页面需要由后端渲染，请通过服务地址访问；若设置了 `PORT`，将地址中的端口替换为对应值。

---

## 6. 核心测试命令

在提交代码或发布前，必须在项目根目录运行以下测试验证：

```bash
# 1. Python 语法与编译检查
python -m compileall -q src tests mcp/ros-mcp mcp/operation-time-window

# 2. 全量测试套件（自动使用独立临时产物目录）
TRANSFORMERS_OFFLINE=1 HF_HUB_OFFLINE=1 python -m pytest -q
```

详细测试说明请参阅 [docs/development/testing.md](docs/development/testing.md)。

---

## 7. 配置入口说明

所有核心参数定义集中在 `config/` 目录：
- [config/asr.yaml](config/asr.yaml)：ASR 模型路径、语言及 `direct_to_llm` 模型直送开关。
- [config/robot_fleet.yaml](config/robot_fleet.yaml)：ROV/AUV 舰队定义、物理参数、设备别名及 `status_ref` 映射。
- [config/constraints.yaml](config/constraints.yaml)：物理约束规则限值与硬/软违规阈值。
- [config/oilfield.yaml](config/oilfield.yaml)：海床地理边界、油田坐标定义及电子围栏。
- [config/state.yaml](config/state.yaml)：机器人实时遥测状态与传感器健康度节点。

---

## 8. 文档导航

- **完整文档索引与当前/历史边界**：[docs/README.md](docs/README.md)
- **当前设计契约**：[docs/current_design_contract.md](docs/current_design_contract.md)
- **任务归档与执行下发**：[docs/execution_dispatch_contract.md](docs/execution_dispatch_contract.md)

- 📘 **系统架构总览**：[docs/architecture/overview.md](docs/architecture/overview.md)
- 🏛️ **治理基线**：[docs/architecture/governance-baseline.md](docs/architecture/governance-baseline.md)
- 🛠️ **开发与测试指南**：[docs/development/testing.md](docs/development/testing.md)
- 🤝 **团队贡献指南**：[CONTRIBUTING.md](CONTRIBUTING.md)
- 🏛️ **架构决策记录 (ADR)**：
  - [ADR-001: WRITE/QUERY 双通道路由](docs/decisions/ADR-001-write-query-routing.md)
  - [ADR-002: SlotStore 作为统一状态中心](docs/decisions/ADR-002-slotstore-source-of-truth.md)
  - [ADR-003: TaskIntent 安全原子持久化](docs/decisions/ADR-003-task-intent-atomic-persistence.md)
  - [ADR-004: 确定性任务请求守卫](docs/decisions/ADR-004-deterministic-task-request-guard.md)
  - [ADR-005: LLM 语义权威](docs/decisions/ADR-005-llm-semantic-authority.md)
  - [ADR-006: 双能力欢迎消息](docs/decisions/ADR-006-two-capability-welcome-message.md)
  - [ADR-007: 快照恢复内存原子性](docs/decisions/ADR-007-atomic-snapshot-restore.md)
  - [ADR-008: 约束驱动机器人候选收敛](docs/decisions/ADR-008-constraint-aware-robot-selection.md)
  - [ADR-009: 测试与用户运行产物隔离](docs/decisions/ADR-009-test-runtime-artifact-isolation.md)
- 📊 **阶段进展报表**：[docs/progress/phase-1-5-validation.md](docs/progress/phase-1-5-validation.md)
- 📜 **版本演进日志**：[CHANGELOG.md](CHANGELOG.md)

---

## 9. 当前项目状态与已知限制

- **状态**：
  - **已实现且验证（生产主链路）**：普通对话只读路径、ASR 转写入口、意图路由、`DialogueManager` 四层 HSM 状态机、`SlotStore` 乐观锁事务、软/硬约束门禁、`TaskIntentBuilder`（含 `.claimed_*` 清理与 `quarantine` 异常隔离）、锁定原子持久化会话历史（`history_manager.py`）、全路由 API Token 鉴权保护、Pydantic SSOT 抽取与有界自修复，以及可选的 ROS 2 MCP 派发与 OpenTelemetry `gen_ai.*`/`mcp.*` 语义观测。
  - **已实现但仅限 Dev 原型演练**：`src/world_model/`、`src/task_graph/`、`src/replanning/`、`src/weak_comm/`、`src/orchestration/` 与 `src/robot_gateway/` 当前通过 `/api/dev/*` 与控制台演练，尚未接入主生产发布链路；`config/features.yaml` 中 9 项开关默认全部为 `false`。
- **已知限制**：
  - 极度冷门或未录入别名表的设备俗称仍需依赖 LLM 语义解析，可能带来微小延时。
  - 遥测规则 C019 当前为超过 30 分钟产生软警告；运行可用性门禁另有时效检查，不能以单一“24 小时窗口”概括，详见架构总览。
  - TaskIntent 原子落盘依靠 `os.link`；提交临时文件与正式文件必须位于同一支持硬链接的文件系统，网络挂载需单独验证。
  - 候选域尚未接入海床过滤与软警告排序；`burial_depth`、航程和续航也没有对应的当前任务字段。详见 ADR-008。
  - `done` / `rejected` 任务保持任务字段只读，但允许继续进行只读对话；该行为由 `tests/test_issue_31_ui_state_contract.py` 覆盖。
