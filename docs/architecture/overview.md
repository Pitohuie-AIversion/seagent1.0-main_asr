# 系统架构总览

本文档描述 SEAgent 当前的运行架构和边界，基准日期为 2026-11-27。实现状态以代码、测试和运行配置为准；本页不替代 ADR、执行下发契约或历史验收报告。

## 1. 系统范围

SEAgent 接收文本或 ASR 转写结果，将用户请求路由为普通对话、知识查询、任务参数写入或控制操作。任务路径收集并规范化槽位，执行环境、设备和遥测约束校验，在用户确认后生成不可覆盖的 TaskIntent 文件；可选的 ROS 2 MCP 桥接器负责后续派发和状态跟踪。

当前 `config/task_schemas.yaml` 中的任务模板为：

- 管缆巡检（`pipeline_inspection`）；
- 管缆埋设（`pipeline_burial`）；
- 采油树控制面板阀门操作（`tree_valve_operation`，包含插入和拔出动作）。

`src/task_graph/`、`src/world_model/`、`src/replanning/`、`src/weak_comm/`、`src/orchestration/` 与 `src/robot_gateway/` 已作为原型模块存在于仓库中，但当前仅挂载于 `/api/dev/*`（`src/web/routes/dev.py`）和 [ros2_dashboard.html](../../frontend/ros2_dashboard.html)，**尚未接入 `DialogueManager` 生产主发布链路**；`config/features.yaml` 中 `robot_gateway_enabled` 等 9 项开关默认均为 `false`。现有 ROS 2 MCP 桥接器是可选的生产执行集成，不代表上述原型能力已启用为默认主链路。

## 2. 运行架构

```mermaid
flowchart TD
    User[用户文本 / ASR 转写] --> API[Web API 与 SSE]
    API --> DM[DialogueManager 状态机]
    DM --> Plan[InteractionPlan]
    Plan --> Router[IntentRouter]

    Router -->|READ / CLARIFY| Query[知识、状态与普通对话]
    Query --> ReadGuard[只读快照与不变性断言]

    Router -->|WRITE| Extract[Extractor 与规范化]
    Router -->|CONTROL| Control[阶段与控制动作处理器]
    Control --> Commit
    Extract --> Store[SlotStore 单一事实源]
    Store --> Validate[Validator 约束门禁]
    Validate -->|缺失或违规| Reply[追问 / 阻断 / 软警告]
    Validate -->|可确认| Commit[确认与发布处理器]
    Commit --> Builder[TaskIntentBuilder]
    Builder --> Files[staging / final / history]

    Files -->|可选| Dispatch[ROS 2 MCP 派发与遥测跟踪]
```

### 2.1 入口与模块职责

| 层 | 主要模块 | 当前职责 | 状态 |
| --- | --- | --- | --- |
| Web/API | `src/web/`, `web_backend.py` | 聊天、SSE（全量后切片）、ASR、时间、历史、MCP 和设备控制接口；全量 `/api/*` 路由受 `@_require_api_token` 保护 | 已实现 |
| 会话与路由 | `src/dialogue_manager.py`, `src/session/` | 会话生命周期、InteractionPlan、普通对话与任务路径分流 | 已实现；部分 v2 功能受开关控制 |
| 抽取与规范化 | `src/extraction/`, `src/extraction/schemas.py`, `src/handlers/slot_extraction_pipeline.py` | 任务类型、字段、时间、坐标、设备和载荷候选处理；Pydantic v2 SSOT Schema 编译与有界校验自修复 | 已实现 |
| 状态中心 | `src/slots/` | SlotStore、候选值、字段补丁、快照和列表槽位事务 | 已实现 |
| 知识与约束 | `src/knowledge/`, `src/validation/`, `src/state_info.py` | 项目事实、设备候选域、环境、遥测和硬/软约束 | 已实现 |
| 持久化 | `src/dispatch/task_intent_builder.py`, `src/dispatch/storage/atomic_task_storage.py`, `src/dispatch/storage/result_paths.py`, `src/dispatch/task_intent_schema_validator.py`, `src/session/history_manager.py` | TaskIntent 原子排他锁与无覆盖提交、自属 `.claimed_*` 清理、`quarantine` 隔离区、双模态 Schema 校验与 `flock`+目录`fsync` 历史写入 | 已实现 |
| 执行集成 | `mcp/ros-mcp/core/`, `src/dispatch/task_dispatch.py` | 可选 ROS 2 WebSocket/MCP 桥接、任务状态和发送结果 | 已实现，需运行配置和桥接端 |
| 可观测性 | `src/observability/tracer.py` | OpenTelemetry Span 追踪（`gen_ai.*` / `mcp.*` 标准语义，默认关闭原始内容捕获）与 `/api/dev/observability/*` 导出 | 已实现（本地/调试导出） |
| 演练原型扩展 | `src/task_graph/`, `src/world_model/`, `src/replanning/`, `src/weak_comm/`, `src/orchestration/`, `src/robot_gateway/` | DAG 拓扑分解、4D 世界模型、规则动态重规划、弱通信编码、MissionOrchestrator/FlightRecorder 与 RobotGateway（包括 `ROS2BridgeDriver`） | 原型实现（仅挂载 `/api/dev/*` 与控制台，未接入主链路） |

### 2.2 功能开关

`config/features.yaml` 中的 `model_profiles_v2`、`task_type_fast_path`、`normalization_contract_v2`、`task_patch_v2`、`qa_scope_v2`、`semantic_router_v2`、`session_state_v2`、`robot_gateway_enabled`、`shadow_compare_enabled` 共 9 项开关默认全部关闭（`false`）。对应模块已经存在并可经由单元测试或 `/api/dev/*` 验证，但默认部署下 v2 契约与网关路由不会接管主链路；文档不得将其描述为默认启用。

## 3. 路由和状态不变量

### 3.1 查询路径

- `READ` 和 `CLARIFY` 路径不得修改 SlotStore、任务槽位、任务阶段或版本号。
- 查询可以读取当前任务上下文，但不得将知识问答结果写入任务字段。
- 查询处理前后执行快照一致性检查；检查失败时返回错误而不是静默继续。

### 3.2 写入路径

- `WRITE` 路径负责候选抽取与字段更新；`CONTROL` 由阶段处理器执行确认、取消、警告确认等动作，不要求每个控制操作经过抽取器。
- InteractionPlan 的 `operation` 是路由计划字段；协议非法或 WRITE / CONTROL 置信度不足时进入澄清，合法低置信度 READ 仍可只读回答。当前 Router 对特定候选选择和任务启动表达保留 READ / CLARIFY 到 WRITE 的修正，见 [ADR-005 实现状态](../decisions/ADR-005-llm-semantic-authority.md)。
- 字段写入经过允许值、来源和规范化检查；Validator 对已收集任务执行业务约束校验，违规任务保留可修正的上下文并阻断确认或发布。
- 硬约束阻断不能通过“确认”“继续”或“忽略警告”绕过；软约束只能由明确的忽略动作继续。

### 3.3 终态会话

`done` 和 `rejected` 任务的任务字段保持只读，但会话仍可接收普通对话和只读查询；后续 WRITE 可沿事务创建新草稿，不能覆盖已发布文件。前端状态由 `src/session/ui_state_builder.py` 统一构建，相关行为由 `tests/test_issue_31_ui_state_contract.py` 覆盖。

HTTP 发布和执行风险确认绑定用户所见的 `confirmation_token`，历史恢复另开会话并先保存未完成草稿；配置刷新等待会话事务且保留请求重放记录。接口字段、冲突恢复及保存失败行为见[会话确认与恢复契约](session-confirmation-recovery.md)。

## 4. 约束与遥测

约束来源包括：

- `config/constraints.yaml`：规则、严重级别和阈值；
- `config/oilfield.yaml`：油田、禁入区、海床和 DVL 风险区域；
- `config/robot_fleet.yaml`：设备层级、能力和物理上限；
- `config/state.yaml` 或底层遥测：机器人运行状态和更新时间。

候选机器人域由 `KnowledgeBase.get_feasible_robot_selection_domain()` 统一计算。入口按任务 `required_capabilities` 筛选系列，再用 `VariantEvaluator` 按已确认水深和载荷筛选型号，组装 Class → Family → Variant → Unit 层级；`rejected_variants` 记录被排除型号及原因，候选同时记录需要额外安装的载荷。海床过滤和软警告排序尚未接入。默认 `purpose="interactive"` 不用当前忙闲状态过滤候选；非交互用途且任务开始时间位于未来 0～60 分钟时，才额外过滤不可用 Unit，并以 `has_available_units` 标记型号。用户明确选择的设备仍通过不带任务条件的静态准入域保留，由 Validator 报告具体组合冲突。候选域不等于完整的任务可执行性结论，发布和执行仍须校验物理及环境约束。

交互收集阶段允许延后遥测检查。默认立即任务判定窗口为未来 60 分钟，并包含正在执行的任务；未来计划可延后动态状态校验。`purpose="runtime_execution"` 在派发前强制执行最新设备与环境检查，未来归档不表示已取得执行许可。

当前时效规则需分别理解：

| 检查 | 当前值与含义 | 来源 |
| --- | --- | --- |
| C019 | 超过 1800 秒产生软警告 | `config/constraints.yaml`、`TelemetryGate.check_rule` |
| 候选域运行可用性 | `StateInfo.check_runtime_availability` 默认 1800 秒；过期单机不可用 | `src/state_info.py`、`src/knowledge/selection_engine.py` |
| 知识库可用性查询 | `KnowledgeBase.check_runtime_availability` 默认传入 600 秒，可由调用者覆盖 | `src/knowledge_retriever.py` |
| 未来时间偏斜 | 遥测时间超前系统时间超过 300 秒视为非法 | `src/state_info.py`、`src/validation/telemetry_gate.py` |

这些检查不是统一的“24 小时快照窗口”。历史记录中的阈值不可直接用于当前运行判断。

## 5. TaskIntent 发布

发布过程如下：

1. 在内存中构建并校验 TaskIntent；
2. 在任务目录创建独占临时文件；
3. 获取 `TaskPublishLock`；
4. 校验并认领 staging，再从内存 intent 写入私有临时文件，回读核对内容；
5. 使用 `os.link` 将该私有临时文件以 no-overwrite 方式提交为正式文件；
6. 对正式文件和父目录执行必要的 `fsync`；
7. 清理可证明属于本事务的 `.claimed_*` 与临时文件并记录历史；出现冲突或不可恢复残留时，通过 `quarantine_artifact()` 无覆盖迁入 `quarantine/` 隔离目录，避免不安全删除。

正式目录由 `SEAGENT_TASK_DIR` 或 `SEAGENT_RESULT_DIR` 决定；未设置时使用生产默认目录，在默认目录不可写时回退到仓库 `result/` 目录。流程不使用 symlink 覆盖正式文件。

若正式文件尚未生成即发生错误，系统回滚内存事务并保留必要证据。若正式文件已经生成但后续持久化确认失败，系统返回不确定提交状态，保留原任务编号，等待再次核对，不重复发布或覆盖文件。详细契约见 [execution_dispatch_contract.md](../execution_dispatch_contract.md)。

## 6. ROS 2 MCP 边界

`mcp/ros-mcp/` 提供可选的 ROS 2 桥接、协议转换、遥测订阅和任务状态跟踪。`src/dispatch/task_dispatch.py` 统一处理 Web 自动派发、`POST /api/mcp/dispatch` 和对话结果派发。

任务归档不等于机器人已经执行：

- `SCHEDULED`：任务已保存但未到计划时间；
- `SENT`：已有发送或接收证据；
- `UNKNOWN`：发送结果尚未确认；
- `FAILED`：校验异常、桥接离线或可确定尚未发送的错误；
- `BLOCKED`：执行前校验未通过。

真实机器人、Copernicus 海流服务和第三方 ROS 对比测试都需要额外运行环境，默认回归测试使用 mock/synthetic 数据。

未来任务没有后台自动调度，到期后需要显式检查并下发。阀门拔出计划可归档，但当前协议不支持该动作，派发返回 `BLOCKED`。归档、传输接收和机器人执行完成是不同状态。

## 7. 验证入口

```bash
python -m compileall -q src tests mcp/ros-mcp mcp/operation-time-window
TRANSFORMERS_OFFLINE=1 HF_HUB_OFFLINE=1 python -m pytest -q
```

真实模型、ASR 和 Chrome 流程由 `.github/workflows/real-e2e.yml` 及 `tests/run_*.py` 独立执行，不应与普通离线 CI 的结果混为一谈。
