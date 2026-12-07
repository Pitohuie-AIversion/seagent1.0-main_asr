# SEAgent 1.0 与端侧 ROS 2 联调

参考版本为 GitHub `main` 的 `20cba88`（2026-11-30）。本分支基于 `7ee2baa`，归档确认、SQLite 下发记录及近期遥测校验沿用现有实现。

| 交接范围 | 对应落点 |
| --- | --- |
| Q2 通信 | rosbridge WebSocket 连接、自动或手动重载、动态订阅、任务 ID 沿用协议预留区 `0x80000..0x8FFFF` 为准 |
| Q2 复检 | 工单到点后显式复检。硬约束拦截，软告警通过独立操作确认。发送前再校验一次，确认结果绑定当前证据 |
| Q2 插拔 | `task.details.operation` 保存 `insert` 或 `withdraw`。插入沿用 SysTaskCmd 指令 4 和空 params。拔出可以归档，执行拦截等待接收端定义指令 |
| D2/D3 联调 | ROS 适配器、状态接口、网关地址配置和联调页面接入现有 Flask 与任务流程 |
| D4 通信 | 机器人驱动接口、指定单机的 ROS 遥测视图、模拟驱动、弱通信编码和丢包演练。弱通信演练数据在本地处理 |
| D5 配置 | 静态消息契约与运行配置拆开。传感器和网关按 ROS YAML 配置，机器人机群及业务字段以交接版本为准 |

## 模拟启动

```bash
SEAGENT_OFFLINE_MOCK=1 ENABLE_MCP=1 python run.py
python dashboard_server.py
```

应用默认使用 `http://127.0.0.1:8890/dashboard`，独立联调页面默认绑定 `127.0.0.1:8088`。内置 Mock rosbridge 固定使用环回地址和 `mock` 模式，端口默认为 `9091`，可在启动前用 `MCP_PORT` 指定。连接外置模拟网关时设置 `MCP_EMBEDDED_MOCK=0`。如需浏览器外置看板，`SEAGENT_BACKEND_URL` 指向同一后端。

若需要从看板切换端侧网关，设置 `SEAGENT_ROS2_RUNTIME_CONFIG` 指向现场 YAML 副本，在其中配置地址、端口和模式。`MCP_HOST`、`MCP_PORT`、`MCP_MODE` 分别覆盖且锁定各自字段，其余字段仍可通过 YAML 热加载或从看板修改。看板会标明锁定字段。接口收到修改锁定字段的请求时返回 HTTP 409。保存其它字段时，YAML 中的原始默认值会保留，移除环境变量并重启后重新生效。

网关操作环境设定 `SEAGENT_ROS_OPERATOR_TOKEN`，操作页转发 `X-ROS-Operator-Token`。按归档编号执行复检或补发时，同时要求独立的 `SEAGENT_DISPATCH_RECOVERY_TOKEN`。建议通过部署环境注入令牌。真实网关和非环回地址的写操作走运维凭据。

实机部署设置 `SEAGENT_ROS_SITE_MODE=real`，使网关断开或切换期间继续使用系统时钟和实机权限。实机单机状态写入使用独立的 `SEAGENT_ROS_TELEMETRY_TOKEN`，采集端通过 `X-ROS-Telemetry-Token` 上报完整的已对齐单机观测，服务端按系统时钟登记接收时间。旧记录和模拟记录须等待受信来源重新上报。模拟时钟在实机模式下关闭。若需要在独立测试环境调时，使用离线 Mock 或显式设置 `SEAGENT_ALLOW_SIMULATION_CONTROLS=1`。

## 联调顺序

1. 在 `GET /api/mcp/status` 核验连接、核心状态与动态订阅。深度、IMU/DVL、推进器和心跳为已迁入的配置样例。图像和插孔视觉订阅可按现场能力启用。
2. 核对正式工单，使用 `GET /api/mcp/dispatch?intent_id=...` 的摘要标识。未来计划显示 `SCHEDULED`，到点后以 `DEFERRED` 等待人工复检。开始时间和结束时间来自已归档计划。
3. 用 `POST /api/mcp/execution-review` 提交工单编号与 `expected_confirmation_token`。有软告警时，核对回包后再次提交 `acknowledge_risk_token`。该操作只登记风险确认。随后单独调用 `POST /api/mcp/dispatch`。下发可按正式编号或已完成会话触发，重复请求返回已知回执。
4. 待发工单可用 `POST /api/mcp/execution-control` 暂停、恢复待发或撤销。对已发工单按原网关与已有 ROS 任务编号操作。控制指令的 `transmitted` 表示写入传输，设备结果看遥测。结果 `unknown` 需要人工核对。
5. 需要定义端侧字段时，先对齐消息包安装、三个核心 topic、坐标系及原点、时间和状态回传。待确认内容包括拔出 opcode、单机遥测映射、可用传感器及续期规则。在同一个网关同时只有一方发布模拟遥测。

## 故障处理与核对

- 同地址断线或启动时网关晚于服务就绪，桥接会退避重连并恢复订阅。配置热加载与重连分别运行。重连只恢复连接与遥测，工单发送及补发仍使用原持久记录。
- 通过 `/api/mcp/gateway` 切换网关时，后端先连接并订阅候选网关，持久化配置后才启用。若写入失败，原连接继续服务。磁盘故障期间若留下 `.ros2_runtime.yaml.gateway-rollback`，启动和热加载会读取其中最后一次确认的配置。磁盘恢复后重新提交网关切换即可恢复常规配置读取。
- 实机任务的挂起、恢复和撤销走 `/api/mcp/execution-control`，按正式工单操作。`/api/mcp/task-manage` 的三个旧动作仍可在隔离模拟环境使用。实机调用会收到 HTTP 409 及正式控制入口。
- 内置模拟网关在空闲时每 0.4 秒继续向订阅方推送核心 `SysStatus`，可在无任务期间验证遥测保鲜。
- 缺项和非法核心遥测不会刷新有效状态。任务回执要求发送权取得后收到的合法状态，以及原网关、任务编号和任务类型一致。看板显示最近 200 条登记任务，正式工单可按编号查询完整持久状态。进程内任务历史保存最近 256 个任务，每个最多 64 次不同状态。
- 任务帧超时会保留待确认记录。已经取得发送权但在最后校验被拦截的工单可回到待发，ROS 编号保留。软告警确认绑定单机和具体告警证据，重复上报相同数值会刷新遥测时间，仍沿用已确认的告警证据。
- 控制指令如在写帧前失败，会返回 `not_sent`。如果写入结果未知，从看板重新查看工单，在原网关最新遥测可用后，依据端侧日志选择“已执行”或“未执行”。`POST /api/mcp/execution-control/reconcile` 核验工单标识和当前控制记录的标识，保存控制编号、网关、核对依据、结果及时间。此次核对不会发出指令。只有确认未执行后，才可另行显式重试。仅凭列表中没有看到任务，不能据此确认取消或跳过核对。

`SEAGENT_ROS_UNIT_ID` 将已配置桥接映射到指定机群视图。现场 YAML 中的字段路径属于联调样例，`SysStatus` 和原始传感器数据先用于监控。设备身份及准入遥测仍经现有注册单机状态入口核验。与名为 `ros-deployment` 的独立 HoloOcean/stdio 原型分支对接时，先核对端侧实际使用的传输。

## 验证与回退

```bash
python -m pytest -q tests/test_dispatch_recovery.py tests/test_ros_interop.py tests/test_ros_sensor_messages.py tests/test_ros_weak_comm.py mcp/tests/test_bridge_runtime_contract.py
```

在真机环境回退前，暂停外发并核对归档、下发和控制记录。备份正式工单、`.dispatch.sqlite3` 及 ROS 任务编号序列，再切换至 `7ee2baa` 对应分支。

本轮 ROS 工程化收尾前的代码回退点为 `3c93491`，回退时同样先处理 (或交接) 未知下发和控制记录。

此次网关持久化、控制入口和模拟状态修复的代码回退点为 `21076a7`。如果运行目录留有 `.ros2_runtime.yaml.gateway-rollback`，回退前先恢复已确认的运行配置。
