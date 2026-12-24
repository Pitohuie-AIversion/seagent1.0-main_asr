# SEAgent 1.0 回归集 v1

第 0 批的十组已知问题、成功对照和独立运行命令见[第 0 批复现记录](batch0-ab4f9fb.md)。这组测试按正确业务行为断言，保留未修复问题的失败退出码。

用这套数据复验任务收集、准入和确认发布。每条用例保留来源编号。测试集 05 提供业务场景，测试集 02 只取小标题，8 月 31 日 Excel 提供已修复事项的回归入口。合法设备、坐标、载荷和状态字段以实际运行的 1.0 配置为依据。已确认的 TS-22 验收要求直接写进用例预期。

[cases.yaml](cases.yaml) 保存固定时钟、遥测、输入和断言。[coverage.yaml](coverage.yaml) 对照三份资料，记录已覆盖、部分覆盖及待确定的条目。TS-09 当前软警告与文档禁止发布的要求有冲突，严重度待确认。TS-13 的软底阻断入集，补测硬底恢复需要先确定硬底数据。

## 第 5 批　对话事务与恢复

第 4 批提交 `e5498c5` 是本轮行为基准。固定测试使用脚本模型，发布测试使用模拟网关。每个版本单独运行一次，差分工具只读两个独立目录中的结果，不调用服务。以下文件已纳入 [field_gate.txt](field_gate.txt)。

| 编号 | 入口 | 必须核对 |
|---|---|---|
| R01 | [身份](../../tests/test_device_identity.py)、[恢复](test_turn_flow.py) | 旧型号和当前型号都保留暂缓机号。修改水深、切换紧急模式、恢复草稿后，设备显示一致且没有执行控制。 |
| R02 | [版本](../../tests/test_verified_draft.py)、[提交边界](test_turn_flow.py) | 托管页面缺版本或版本落后时拒绝写入。提交冲突不得修改可见草稿、生成成功回执或继续推荐。 |
| R03 | [CR097、CR098](../../tests/test_cross_recovery.py) | 确认与核对同时中断时先返回未知，按落库事实恢复。重试后只有一次版本变化，回执和历史保持一致。 |
| R04 | [跨轮重放](../../tests/test_cross_recovery.py)、[回执](../../tests/test_trial_draft_outcomes.py) | 后续修改、缓存清空、重启后重放，原回执和当前草稿各自保持正确。同编号改内容被拒绝。 |
| R05 | [工具冲突](../../tests/test_payload_conflict.py) | 未决选择阻止发布，刷新后确认或取消只处理获准修改。 |
| R06 | [固定回放](test_turn_flow.py)、[阶段与授权](test_draft_transition.py) | 比对字段、阶段、版本、未决项、历史、回执、控制请求和页面按钮。七条期望保存在 [第 4 批样本](fixtures/turn_flow_e5498c5.json)。 |

从候选版本根目录执行。将 `BASE_TREE` 指向已检出的第 4 批独立副本，两套环境使用同一份 CPU 依赖。需要更新期望时先审查差异，保留原样本。

```bash
set -e
export ENABLE_MCP=0 DISABLE_HOT_RELOAD=1 PYTHONDONTWRITEBYTECODE=1
python -m pytest -q -p no:cacheprovider regression/seagent1/test_{turn_flow,draft_transition}.py \
  tests/test_{device_identity,verified_draft,cross_recovery,payload_conflict,trial_draft_outcomes}.py
runs=$(mktemp -d)
(cd "${BASE_TREE:?请指定第 4 批副本}" && SEAGENT_BASELINE_DIR="$runs/before" python -m pytest -q -p no:cacheprovider regression/seagent1/batch0_baseline.py)
SEAGENT_BASELINE_DIR="$runs/after" python -m pytest -q -p no:cacheprovider regression/seagent1/batch0_baseline.py
python regression/seagent1/compare_turn_runs.py "$runs/before" "$runs/after"
```

差分覆盖 32 条草稿和 10 条中英文定时发布记录。只归一化槽位的写入时间戳及通过格式、唯一性和关联检查的生成编号。任务时间、固定发布编号、归档数量和模拟网关发送次数必须一致。

## 第 4 批　独立指令和关联编辑

[组合指令回归](test_independent_instructions.py)已加入固定回归清单。使用受控的计划和抽取候选，固定北京时间为 2026-12-23 14:00。检查实际提交字段、草稿版本、回复、恢复结果和禁止的副作用。原始复现和对照仍保留在第 0 批。

| 编号 | 核对内容 |
| --- | --- |
| M01、M02 | 交换排除机号、改水深、其他不变的顺序。禁止发布或暂缓选工具时仍可独立编辑。条件、全局暂停、未知或残缺机号不产生授权。 |
| M03–M05 | 前置和后置推荐读取已保存的草稿。验证裸水深条件、候选冲突、菜单故障、恢复后按可见序号选择及失效选项。 |
| M06–M08 | 按标签处理起终点。单独暂缓机号或工具不阻止坐标编辑，起点待定不清除旧坐标。非法端点、保留与修改冲突均不得写半条路线。 |
| M09 | 换机与携带不兼容工具同时出现时，原设备、工具和未决核对项完整保留。 |
| M10 | 调换水深、相对开工加持续时间、暂缓选机的顺序。核对一次提交、14:05 至 16:05 的时间窗口、全局暂停和同轮推荐。 |

```bash
ENABLE_MCP=0 DISABLE_HOT_RELOAD=1 python -m pytest -q \
  regression/seagent1/test_independent_instructions.py regression/seagent1/batch0_baseline.py \
  tests/test_device_hints.py tests/test_device_authorization.py tests/test_coordinate_evidence.py \
  tests/test_route_boundaries.py tests/test_device_consistency.py tests/test_payload_conflict.py
```

## 第 3 批　归档回执与下发状态

归档回执只记录工单和北京时间。发送、接收和控制指令分别查各自的证据。工作单按工单编号刷新，原请求回执只说明该次尝试。旧版回执只在读取时转换，历史文件保留原文。模拟网关收到一帧不等于任务已执行。

```bash
python -m pytest -q regression/seagent1/batch0_baseline.py::test_publication \
  regression/seagent1/test_publication_status.py tests/test_dispatch_recovery.py \
  tests/test_trial_operation_results.py tests/test_trial_draft_outcomes.py \
  tests/test_workspace_continuity.py tests/test_published_control_receipts.py \
  tests/test_pre_publish_environment_and_robot_state_validation.py tests/test_safety_admission_contract.py
python tests/run_trial_browser_regression.py
```

| 用例 | 核对内容 |
| --- | --- |
| P01 | 中英文分别覆盖开工前 1 秒、5、59、60、61 分钟。只归档一份，时间一致，零发送。 |
| P02、P03 | 从“5 分钟后开始，持续 2 小时”推进到开工前 1 秒和恰好开工。重开网关和日志后提醒仍只有一次，显式复检确认后只发一帧，重复请求和迟到回执不触发重发。 |
| P04、P05 | 首次发布恰好到点或处于窗口内允许按现有策略发送。恰好结束或已过期时阻断。 |
| P06、P07 | 使用下发恢复、发布前校验与准入套件。区分相同采样和风险变化，检查旧确认、硬约束、过期遥测和发送前复核。 |
| P08、P09 | 注入网关离线、健康检查超时、日志不可读、未知结果、无记录和不同尝试的回执。核对下发次数及工作单、监控、历史和重放结果。 |
| P10 | 归档前后分别注入故障，恢复原请求、旧历史和跨秒发布。归档待核查只允许独立知识查询，禁止继续编辑或发布。 |

第一条命令中的归档基线和新增接口用例已加入 `field_gate.txt`。浏览器脚本使用临时浏览器配置和本机模拟接口，覆盖语言切换、复检依据变化、断线和跨会话回包。现场复验需另在两个入口核实归档、日志与实际回环帧数。

## 知识查询与任务准入隔离

设备介绍、额定参数、载荷和油田资料以项目目录为准。明确询问当前任务、适用性或实时状态时，再读取对应任务或单机的证据。询问型号不会选中设备，也不代表具备发布资格。归档待核查时只开放独立的静态查询，工单和对话快照维持冻结。

在项目根目录执行以下离线回归。四份测试也已加入 `field_gate.txt`。

```bash
python -m pytest -q regression/seagent1/test_knowledge_isolation.py regression/seagent1/test_catalogue_matrix.py regression/seagent1/test_catalogue_followups.py regression/seagent1/test_knowledge_admission.py
```

- `test_knowledge_isolation.py` 覆盖不同任务阶段、错误意图、口语追问、待确认项、混合指令、状态证据和归档锁定。
- `test_catalogue_matrix.py` 对照设备及油田配置生成多种问法，同时检查修改、否定和条件句不会被识别为独立查询。
- `test_catalogue_followups.py` 对照载荷和管缆目录检查名称、别名、歧义、载荷反查、设备与油田的跨轮切换。仅沿用上轮唯一对象的已知属性，不用候选列表授权选机。
- `test_knowledge_admission.py` 使用临时目录和模拟会话，对照插问前后的准入明细、发布凭证和归档文件。
- 浏览器验收的 `excel_browser.check_catalogue` 在巡检草稿中交替查询任务设备、其他型号、油田和工具。刷新后继续追问，逐轮核对已收集字段、版本和控制请求。

手工复验时，先创建水深 300 米的管缆巡检任务并指定 `OBSROV-75-001`，依次输入以下问题。任何一步都不应替换已选单机或把目录中的水深写到草稿。

| 输入 | 应看到的结果 |
| --- | --- |
| 什么是凤凰座？ | 600HP 特种工作级深海机器人 |
| 它的功率呢？ | 600 HP |
| 刷新后输入「那金牛座呢？」 | 沿用功率属性，返回 1600 HP |
| 凤凰座能搭载侧扫声呐吗？ | 目录中为选配，草稿不增加工具 |
| 什么是侧扫声呐？ | 根据工具目录说明用途 |
| 哪些机器人能搭载它？ | 按设备目录列出支持该工具的型号，区分固有与选配 |
| 流花11-1油田有多深 | 参考水深 305 米 |
| 当前任务的机器人是什么？ | 仍是 `OBSROV-75-001` |
| 凤凰座的额定水深是多少？ | 3000 米，任务水深仍为 300 米 |

## 2026-08-31 Excel 回归

[逐项业务分支与验收依据](excel_branches.md)列出每项的正反例、跨轮检查和浏览器入口。

[逐项登记表](excel_20260831.txt) 按《SEAgent1.0debug记录 20260831.xlsx》“新工作簿”第 3 至 22 行编号，依次列出问题、判据和测试模块。原文件 SHA-256 为 `f302e0e3780b61612301825a34c4bef9dd3ff7ca54abd71342b825ccdc677b16`。第 3 项对照当前目录，不能替代外部实物台账。第 15 项隔离无关和损坏文件，不删除用户历史。第 16 项限制多余请求并记录耗时，原表未指定秒数。第 19 项持续增加自然语言和否定反例。

在项目根目录运行。日常 maintained 测试自动读取登记表，发布检查 field_gate.txt 包含跨轮对话用例。单独复跑这两部分可使用

```bash
python -m pytest -q regression/seagent1/test_excel_*.py $(python -c 'from scripts.test_pipeline import EXCEL_TESTS; print(*EXCEL_TESTS)')
```

浏览器检查使用已暂存或已提交的代码、共享模型和临时回环服务。使用安装了 Playwright 和 Chromium 的 Python 执行下列命令，APP_PYTHON 指向服务端解释器，CHROME_BIN 可指定浏览器路径。

```bash
export ENABLE_MCP=0 DISABLE_HOT_RELOAD=1 SEAGENT_MODEL_BACKEND=shared
python -c 'import os,tempfile,sys; from regression.seagent1.isolated_http import run; sys.exit(run("excel",os.environ["APP_PYTHON"],tempfile.mkdtemp(prefix="excel-qa-")))'
```

## 应用路径与测试入口

~~~mermaid
flowchart LR
    Front["前端文字与语音"] --> Web["Web API"]
    Web -->|上传音频| ASR["ASR 转写"]
    ASR -->|用户确认或配置直送| Web
    Web --> DM["DialogueManager"]
    DM --> Router["IntentRouter · LLM 规划"]
    Router -->|知识查询| Query["只读查询与回复"]
    Router -->|任务写入| Extract["ParameterExtractor · LLM 提取"]
    Extract --> Slot["归一化 · SlotStore"]
    Slot --> Validator["TaskValidator · YAML 与遥测"]
    Validator -->|需要补项或修正| DM
    Validator -->|允许待确认| Confirm["用户确认发布"]
    Confirm --> Build["TaskIntentBuilder"]
    Build --> Store["工单与历史持久化"]
    Store --> ROS["可选 ROS 适配器"]
~~~

| 入口 | 运行方式 | 关键断言 |
|---|---|---|
| admission | 固定结构化任务，通过仓库的 TaskValidator 预检 | 阶段、硬约束编号、软警告编号 |
| intake | Flask 应用内测试客户端，经真实本地模型执行 /api/chat | HTTP、任务类型、字段、缺项和紧急模式 |
| e2e | 同一会话经过真实模型、准入、确认和 TaskIntent 持久化 | 工单数量、格式、水深与重复确认后的文件内容 |

1.0 代码、配置和每例状态在临时目录运行。真实模型复用应用启动函数，模型保持离线，ROS 连接关闭。测试用 Flask 客户端直接进入实际路由。在旧 8 月底启动入口有清理端口和终止 vLLM 的导入调用时，临时副本屏蔽这两处，保障共享服务。每项独立注入遥测和模拟时钟。

## 常用字段

| 字段 | 当前用法 |
|---|---|
| task_type_key、task_type | 任务模板键和具体任务动作。面板插入和拔出由 task_type 区分。 |
| equipment_class、equipment_family、equipment_type、equipment_unit_id | 类别、系列、具体型号和注册单机。指定编号后用机群库回查前三层。 |
| start_time、end_time | 收集并归一化任务时间。与模拟时钟共同决定当前任务和未来排期。 |
| water_depth | 米。既用于设备能力检查，也用于写入工单 location.water_depth_m。 |
| cable_type、start_point、end_point | 管缆类型和路线起终点。坐标结构含 lat、lon。 |
| oilfield_name、oilfield_coordinates、wellhead_id | 面板作业的油田、坐标与井口。关联库校验坐标范围、参考水深。 |
| payload | 任务载荷。使用当前机型和任务允许的标准名称。 |
| emergency | 对话回包中的紧急模式。TS-22 的原句应触发此值并在本轮列全缺项。发布优先级由系统按模式生成。 |

配置入口是 config/task_schemas.yaml、config/robot_fleet.yaml、config/assets.yaml、config/oilfield.yaml、config/constraints.yaml 和隔离状态快照。用例设计保留真实口语输入才能覆盖语义提取，准入层则直接设置合法的结构化数据，避免模型波动掩盖业务规则行为。

对话回归统一检查支持船编号不出现在已收集字段、缺项、界面槽位或新工单中。使用 `VAR-VESSEL-01` 可复现定向取消船号、忽略不可用船号以及继续修改和发布任务。

## 执行

在 SEAgent 1.0 工程根目录，用该项目的 Python 环境执行。默认跑原始 15 条离线准入。需要验证对话和发布时，使用能够加载 SEAgent 配置的真实本地模型的环境。

| `--suite` | 用例数 | 数据与验收来源 |
|---|---:|---|
| `base` | 28 | [cases.yaml](cases.yaml)，由 8 月 31 日 Excel、测试集 05 和测试集 02 梳理 |
| `variants` | 32 | [intake_variants_v1.yaml](intake_variants_v1.yaml)，对应验收场景的首批合成措辞 |
| `q1-q4` | 4 | [q1_q4_v1.yaml](q1_q4_v1.yaml)，C033、英文任务和英文语音链路 |
| `task-contracts` | 3 | [task_contracts_v1.yaml](task_contracts_v1.yaml)，载荷替换、中文缺项拦截和重复发布 |
| `full` | 67 | 17 条准入、39 条任务收集、11 条端到端 |

Q4 英文音频是合成的 16 kHz 单声道 WAV，保存在 [fixtures](fixtures)。执行器相对用例文件定位音频，把音频内容一并记录进数据集指纹。该用例验证转写文本进入任务收集并写入水深，音频样本只有一条。

~~~bash
python regression/seagent1/run_suite.py --list
python regression/seagent1/run_suite.py --layer admission --output /tmp/seagent1-admission.json
python regression/seagent1/run_suite.py --id INT-22 --output /tmp/seagent1-ts22.json
python regression/seagent1/run_suite.py --suite full --list
python regression/seagent1/run_suite.py --suite full --layer admission --output /tmp/seagent1-all-admission.json
python regression/seagent1/run_suite.py --suite full --output /tmp/seagent1-full.json
python regression/seagent1/run_suite.py --suite task-contracts --output /tmp/seagent1-task-contracts.json
python -m pytest -q regression/seagent1
~~~

使用 --source 指向另一份 1.0 协议相同的代码目录。报告记录 Git 提交、运行代码是否有本地修改、数据集指纹和真实模型版本。每次指定新的报告路径，旁边会生成完整的运行日志。报告标记 `complete` 并记录预计用例数，聊天与语音步骤可按请求编号查找日志。业务断言失败或指定设备无法准备时返回 1，运行器或环境出错返回 2。注册库缺少用例所需设备时，该用例记为 blocked，其他用例继续执行。

基线记录保存当前实测状态，cases.yaml 保存应达到的预期。修复后可以用相同输入执行以下命令，其中 --against 要求用例定义指纹一致。已知失败依然在报告里列出。该模式在旧基线通过项转为失败时返回 1，同时报告恢复通过的用例。

~~~bash
python regression/seagent1/run_suite.py --suite base \
  --against regression/seagent1/baseline-94bfa2f.json --output /tmp/seagent1-compare.json
~~~

更新用例的输入或判据后生成新的基线。保留原始记录和新旧数据集的来源。前端浏览器、语音准确率、实机及待补条目的范围见覆盖表。真实模型的结论以相同模型、固定数据和本轮实测为准。

新增场景时使用全局唯一的用例编号，填写来源、夹具和可检查的断言。状态机、数据写入和边界逻辑可先写成 `test_*.py`，用显式的模型响应固定前提。自然语言、语音与跨层流程继续通过 YAML 执行。每项修复连同专项用例单独提交，便于用 `git revert <提交>` 撤销。整批工程化前的本地参照为 `seagent1-pre-engineering-20261207`（`00eb6b7`），可以在独立工作树检出该标签复验。

## 首批合成输入扩展

[intake_variants_v1.yaml](intake_variants_v1.yaml) 收录 32 个带预期结果的合成案例。输入覆盖明确紧急、普通催办和只读询问、注册设备与未知编号、载荷增删替换、字段修改以及发布确认。英文样例集中在与这些场景对应的文本输入。用例引用原验收条目，预期根据现行任务规则和注册数据确定。

扩展集沿用首版的模拟时钟、设备夹具和断言执行器，报告使用独立的数据集指纹和基线。载荷集合按成员和重复次数校验。发布场景校验工单数量，验证明确确认、缺项拦截和重复确认。

~~~bash
python regression/seagent1/run_suite.py --suite variants --list
python regression/seagent1/run_suite.py --suite variants \
  --id VAR-URG-01 VAR-PAYLOAD-03 VAR-PUBLISH-04 --output /tmp/seagent1-variants-sample.json
python regression/seagent1/run_suite.py --suite variants \
  --output /tmp/seagent1-variants-v1.json
~~~

## 首版实测基线

[baseline-94bfa2f.json](baseline-94bfa2f.json) 是 2026-12-04 用真实 Qwen3.5-9B 测出的基线。最终 28 项中，26 项沿用第一次运行的原始结果，隔离配置、输入和断言均逐项核对一致。拆开的完整首轮收集与巡检发布两项，在同一代码和模型上按最终用例单独复跑。

| 层 | 通过 | 失败 |
|---|---:|---:|
| 准入 | 15 | 0 |
| 任务收集 | 6 | 4 |
| 端到端 | 3 | 0 |

准入 15 项在八月底版 db80bb5 与改进版 94bfa2f 分别通过。端到端实测了缺字段无法发布、补齐后确认发布、重复确认时文件内容一致，以及修改水深后工单记录为 1000 米。

首轮基线记录了四项失败，其验收预期继续保存在用例中。

- INT-17 的口语设备匹配在现用推理环境触发 uniqueItems 结构化输出错误，HTTP 400。
- INT-18 的混合域内外请求调用缺失的 get_missing_fields，HTTP 500。
- INT-22 没识别为紧急模式，回复也没一次列全缺项。
- INT-25 的完整巡检首轮漏写多波束声呐系统，停在收集阶段。

## 2026-12-07 工程化首批结果

同一份 32 条扩展集在 `00eb6b7` 通过 25 条，在工程化分支通过 30 条。两次使用相同的 Qwen3.5-9B、数据指纹和模拟时钟。`VAR-PAYLOAD-03`、`VAR-KEEP-03`、`VAR-PUBLISH-01`、`VAR-PUBLISH-02` 和 `VAR-PUBLISH-04` 恢复通过。`VAR-DEVICE-02` 和 `VAR-PAYLOAD-02` 在两版均复现，分别涉及用户尚未选定单机却填入编号，以及指令要求去掉载荷但原项仍留在草稿。

在 `seagent1-engineering-p1-20261207` 的应用代码上，67 条业务用例分批执行，通过 65 条。准入通过 17/17，任务收集通过 37/39，端到端通过 11/11。其中原始回归集 28/28，Q1/Q4 4/4，工程化新增的 YAML 用例 3/3。`regression/seagent1` 中的 21 项确定性测试全部通过。

### 两项失败的后续复验

`VAR-DEVICE-02` 和 `VAR-PAYLOAD-02` 在 `3a32bfe` 使用原输入、原判据和真实模型复验，均恢复通过。显式暂缓选择时，单机编号留作缺项，后续明确给出登记编号后再绑定。明确移除时只处理指定的已选载荷。针对实测中模型截断完整登记别名的情况，另外验证 `VAR-UNIT-01`、`VAR-UNIT-02` 和 `VAR-UNIT-03`，三项均通过。已将续填、草稿恢复、否定表达和复合载荷修改纳入确定性回归。

## 安全约束与跨模块回归

在干净的分支检出目录执行 `python scripts/test_pipeline.py --suite browser --output /绝对路径/本次新目录`。使用仓库外独立输出目录。设置 SEAGENT_MODEL_PYTHON 和 SEAGENT_BROWSER_PYTHON 指向模型环境和 Playwright 环境的解释器，通过 PLAYWRIGHT_BROWSERS_PATH 与 CHROME_BIN 指定浏览器。SEAGENT_BROWSER_JOBS 控制并发。使用已有模型服务、隔离数据目录和模拟遥测，关闭 MCP。检查各阶段的 pipeline.json、stage.log 与 browser/ui/matrix.jsonl。

可分别运行 quick、full、gate、real-model、browser，或通过 release 组合发布验收。离线验证使用锁定的 Python 测试环境。仅复验指定场景时，在浏览器环境下运行 `python regression/seagent1/safety_browser.py --python "$SEAGENT_MODEL_PYTHON" --output /绝对路径/本次新目录 --jobs 1 --ids S084 S086`。保留首跑结果，复验使用新目录。

### 作业时间与历史漏填复验

在与正式数据分开的测试副本运行，使用已有的本地真实模型服务，禁用 MCP。浏览器环境应已安装 Playwright 和 Chromium，应用解释器由 `--python` 指定。每组使用新输出目录。

```bash
export ENABLE_MCP=0
for group in development holdout serial parallel prior; do
  jobs=4
  if [ "$group" = serial ]; then jobs=1; fi
  "$SEAGENT_BROWSER_PYTHON" regression/seagent1/time_browser.py \
    --python "$SEAGENT_MODEL_PYTHON" --group "$group" --jobs "$jobs" \
    --output "../time-$group" || exit 1
done
```

- `time_cases.jsonl` 固定 300 条合成场景，开发集 240 条、留出集 60 条。期望时间通过独立的日期运算生成。留出集与开发集共享模板，不能据此推算线上准确率。
- `time_replays.jsonl` 另存 20 次 X012 原文重放（串行、并发各 10 次）及 17 条历史样本。每例单独开浏览器上下文、按原场景设置业务时钟和模拟设备状态。
- 逐轮校验实际开始和结束时间、冲突阻断与恢复。联动场景另查发布文件、历史记录与安全约束。30 条故障场景在测试服务收到真实模型响应后再覆盖时间字段。应用服务不提供该测试开关。
- 输出 `matrix.jsonl` 和关键截图。用 `--group prior --ids R021` 等参数作独立复测，保留原始失败记录。测试输出含原始输入和请求编号，勿用于真实用户数据。
