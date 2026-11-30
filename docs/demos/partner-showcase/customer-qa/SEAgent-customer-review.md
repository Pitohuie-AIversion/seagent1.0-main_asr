# SEAgent 海外客户试用报告

2026-11-30 · Chrome 150 · 英国英语与美国英语 · 当前开发工作区

同一份英文委托同时暴露了两项规划错误：起点被水深中的千分位覆盖，UTC 作业窗口提前了 32 小时，两项都在工作单上被标为已确认。演示前应优先修复规划错误，并核清监控中的设备在线与健康口径。

P1 会让计划或设备状态产生错误判断，或中断常见建单路径；P2 明显影响操作、交接或联调；P3 影响语言一致性。

基线 ea5bebe，含当前工作区既有改动。主服务运行本地真实模型。未发布共享服务草稿；发布、历史及运行前复核在同机的独立服务进程完成。没有操作实机，没有改动产品代码。手机为浏览器视口模拟；英式语音为安静环境的合成音。

## 同一张工作单的输入与结果

| 字段 | 客户输入 / 应得结果 | 实际工作单 |
|---|---|---|
| 时间（上海） | 12 月 1 日 18:00–20:00 | 11 月 30 日 10:00–12:00 |
| 巡检起点 | 19.80°N, 113.00°E | 1°N, 0°E |
| 巡检终点 | 20.00°N, 113.00°E | 20°N, 113°E |
| 作业水深 | 1,000 ft = 304.8 m | 304.8 m |

## 问题与验收条件

### 01 · P1 · 水深中的千分位逗号改写了起点

**测试环境**　真实工作台及离线函数对照

**如何复现**　在同一条巡检委托中输入起点 19.80 N, 113.00 E、终点 20.00 N, 113.00 E，以及水深 1,000 feet。

**观察与影响**　工作单把起点写成 1°N, 0°E，并标记为 Confirmed，来源为 User provided。终点正确，水深也正确换算为 304.8 米。离线对照中，即使先传入正确的起点候选，坐标校正层仍将 1,000 解释为一对经纬度，并用置信度 1.0 覆盖起点。移除千分位逗号后，这条覆盖消失。

**修复验收**　原句应保留两组坐标并将水深换算为 304.8 米。仅输入含千分位的水深时，系统不应产生坐标。字段依据不足时应请客户确认。

**相关代码**　`src/extraction/coord_parser.py:235`、`src/extraction/coord_parser.py:442`、`src/handlers/extraction/explicit_value_grounding.py:605`

**证据**　[01-draft.png](evidence/01-draft.png) · [coordinates.json](evidence/coordinates.json) · [observed.json](evidence/observed.json)

### 02 · P1 · 两条英文委托都把作业窗口提前了 32 小时

**测试环境**　真实工作台，分别创建两份草稿

**如何复现**　输入 1 December 2026, from 10:00 to 12:00 UTC；另开会话改用 starting at 10:00 UTC and ending at 12:00 UTC。

**观察与影响**　按上海时间应为 12 月 1 日 18:00–20:00。两次工作单均记为 11 月 30 日 10:00–12:00，并将字段标为已确认。完整任务触发 C030 过期提醒；英文回复注意到了日期不符，但工作单仍保留错值，页面提供继续接受提醒的选项。会话状态保留了包含 1 December 2026 和 UTC 的原始字段文本。

**修复验收**　同一绝对时间转换为上海时间后，应保留正确日期和时段。无法识别输入的年月日或时区时，应让客户澄清，不应以当天日期直接确认。

**相关代码**　`src/temporal/context/time_range_engine.py:180`、`src/temporal/temporal_parser.py:1041`

**证据**　[01-draft.png](evidence/01-draft.png) · [02-short-utc.png](evidence/02-short-utc.png) · [observed.json](evidence/observed.json)

### 03 · P1 · 换成带 Z 的 ISO 时间后，建单报内部错误

**测试环境**　真实工作台及后端日志

**如何复现**　在新会话粘贴本报告附录的 ISO 委托，两端时间均为 UTC 的 Z 格式。

**观察与影响**　工作台显示 InternalServerError / Retryable，工作单停在 Not started。该请求的服务端堆栈显示，时间范围比较把带时区和不带时区的 datetime 放在一起。独立函数对照也能复现这一类型错误；两端都按带时区对象进入函数时可以解析。

**修复验收**　原始 ISO 委托应产生可复核的同一绝对时间；字段不完整时显示可操作的补充提示。处理时统一两个端点的时区语义，再比较先后。

**相关代码**　`src/temporal/context/time_range_engine.py:440`、`src/temporal/temporal_parser.py:1041`

**证据**　[03-iso-error.png](evidence/03-iso-error.png) · [time-controls.json](evidence/time-controls.json) · [observed.json](evidence/observed.json)

### 04 · P1 · 离线模拟驱动被计为活跃设备，并显示绿色健康状态

**测试环境**　真实监控，仅读取

**如何复现**　用英式英语打开 Monitor，先看 Robot Dispatch Gateway，再进入 Fleet Gateway 对照同一时刻的显示。

**观察与影响**　网关写着 Disconnected / No telemetry received。机队页唯一条目是 simulated_driver，标为 DISCONNECTED / OFFLINE；计数却是 1 active units，同时显示水深 120 m、电量 99% 和 HEALTHY。前端按返回条目数显示 active，模拟驱动有默认健康值。客户很容易把这些数读成实机遥测。

**修复验收**　断连且无新鲜遥测时，将已登记数与在线数分开显示；模拟值标记来源和时间，健康状态清楚表明未知或上次读数。

**相关代码**　`frontend/ros2_dashboard.html:2333`、`frontend/ros2_dashboard.html:2353`、`src/robot_gateway/drivers/simulated.py:37`

**证据**　[04-fleet.png](evidence/04-fleet.png) · [04-gateway.png](evidence/04-gateway.png)

### 05 · P2 · 归档后提示客户用另一个编号和找不到的按钮

**测试环境**　隔离发布与历史

**如何复现**　发布 200 米巡检计划，按历史列表的 PI-20261130-001 打开只读记录，再输入 Change the water depth to 215 meters.。

**观察与影响**　系统正确拒绝修改，持久化任务文件哈希保持一致。但拒绝消息写的是 Task ID: TI2026113002，这是意图编号；下一步让客户点 Reset / New Task，实际按钮叫 Restart。按提示报给支持人员的编号与历史列表对不上。

**修复验收**　在消息、列表和工作单中统一展示外部任务编号。需要意图编号时另行标注；操作指引使用页面上的按钮名称。

**相关代码**　`src/handlers/task_commit.py:134`、`src/dialogue_manager.py:804`

**证据**　[05-rejection.png](evidence/05-rejection.png) · [05-history.png](evidence/05-history.png) · [lifecycle.json](evidence/lifecycle.json)

### 06 · P2 · 网页的 Final Task JSON 与实际发布文件使用不同结构

**测试环境**　隔离发布，同号文件比对

**如何复现**　在发布结果和只读历史展开 Final Task JSON，再与同一任务的 TaskIntent v2 归档比对。

**观察与影响**　网页是 18 个平铺的工作单字段，时间缺时区。归档文件包含 schema_version=2、time.start 的 +08:00、location.water_depth_m 和 conditions.runtime_validation.status=pending_runtime_validation。若对方从网页复制“最终 JSON”做接口联调，就无法按归档格式读取。

**修复验收**　若该控件用于交付，则输出与归档一致的版本；若用于查看工作单，名称和说明应清楚写明其格式，并指明规范导出入口。

**相关代码**　`src/web/routes/chat.py:365`、`frontend/js/index.js:1899`、`src/handlers/task_commit.py:456`

**证据**　[06-json.png](evidence/06-json.png) · [lifecycle.json](evidence/lifecycle.json)

### 07 · P2 · 未来作业的提醒在自动校验与手动派发之间切换

**测试环境**　隔离发布与运行前复核

**如何复现**　阅读 C032，归档后看 Task dispatch。仅在隔离实例把时钟推进到 20:00–23:00 作业窗口内的 20:05，再点击 Check conditions and dispatch。

**观察与影响**　C032 提到执行窗口前会自动核验；归档卡提示到期手动检查。到 20:05 状态仍为 SCHEDULED，手动请求后为 BLOCKED，未派发。错误又要求把开始时间改到未来，并称 Cannot publish task，尽管已归档的计划不能原地改。过期遥测和设备忙是该次独立测试的具体拦截条件。

**修复验收**　说明谁在何时发起检查、谁决定派发。已归档任务需重新排程时给出可执行入口；在作业窗口内，区分计划起点已过和窗口已失效。

**相关代码**　`config/constraints.yaml:163`、`src/dispatch/task_dispatch.py:235`、`src/dispatch/task_dispatch.py:274`

**证据**　[07-runtime.png](evidence/07-runtime.png) · [runtime.json](evidence/runtime.json)

### 08 · P2 · 英语浏览器首次进入仍是中文

**测试环境**　桌面与移动浏览器

**如何复现**　清空站点偏好，分别用 en-US 桌面、en-GB 390 像素视口和 en-US 320 像素视口初访。

**观察与影响**　三种首访均为中文，语言选择器闭合时也只显示“中文 (ZH)”。手动选 English 后，导航和帮助会切换，刷新、开新标签及跨标签同步也能保留选择。

**修复验收**　未保存偏好时采用浏览器首选的受支持语言，或给出一眼可识别的双语入口；用户手动选择的偏好应继续优先。

**相关代码**　`frontend/js/language-pref.js:12`、`frontend/js/language-pref.js:23`

**证据**　[08-first-visit.png](evidence/08-first-visit.png)

### 09 · P2 · 小屏客户要先滚动才能完整看到输入与发送

**测试环境**　Chrome 手机视口模拟

**如何复现**　切成英语，在 390×844 和 320×568 的竖屏视口首屏尝试发起任务。

**观察与影响**　390 像素宽时标题栏高 243 像素，Send 仅露出 14 像素，文字和按钮中心位于屏外。320 像素宽时标题栏高 253 像素，输入框与 Send 都在首屏下方。滚动后正常可用，无整页横向溢出。

**修复验收**　压缩手机页首，把输入入口和完整的发送操作放在可见区域；用这两个视口及弹出系统键盘的真机做验收。

**相关代码**　`frontend/css/workspace.css:450`、`frontend/css/workspace.css:463`

**证据**　[09-mobile-390.png](evidence/09-mobile-390.png) · [09-mobile-320.png](evidence/09-mobile-320.png)

### 10 · P3 · 若干关键英文页面仍混用中文和美式日期

**测试环境**　真实监控及隔离发布

**如何复现**　用 en-GB 打开 World Model 中的术语校正工具，再查看英文监控日期和已归档任务的派发卡。

**观察与影响**　术语工具默认示例是一整句中文。监控按美国月/日顺序显示日期；英文派发卡则紧接英文提示又显示同义的中文原文。给英文客户现场解释操作和交班日期时会产生额外疑问。

**修复验收**　英文工具提供可操作的英文示例；日期使用客户区域格式或明确的 ISO 写法；已知的派发状态只显示所选语言的用户提示。

**相关代码**　`frontend/ros2_dashboard.html:1401`、`frontend/ros2_dashboard.html:1458`、`frontend/js/index.js:1146`

**证据**　[10-terminology.png](evidence/10-terminology.png) · [10-dispatch.png](evidence/10-dispatch.png)

## 本轮可正常使用的路径

- 公网 HTTPS 首页、模拟时钟和一条英文对话均返回 200。其余交互直连同机服务。试用浏览器使用 en-GB 和 Europe/London，测试机并非位于英国。
- 询问 LROV-150-001 明日能否作业，系统给出上次状态时间并明确遥测过期、健康与可用性未知。询问 150 HP 型号的登记机号，返回 LROV-150-001 和 LROV-150-002。
- 两段合成英音经 Chrome 的 Voice → Stop → 可编辑文本流程，正确保留了 200 米、侧扫声呐、LROV-150-001 和坐标。停止至显示约 0.80–1.11 秒；两次都停在发送前，未创建草稿。
- 隔离实例通过硬限制 C004 → 改为 200 米 → 处理 C032 → 人工发布 → 查看历史。只读修改测试前后归档文件哈希相同。此分支使用预设语义输入，网页、校验、持久化和恢复为实际代码。

## 复录用英文原句

**带千分位与英文日期的委托**

> Please draft a subsea oil and gas pipeline inspection for 1 December 2026, from 10:00 to 12:00 UTC. Use LROV-150-001 with side-scan sonar and support vessel HYSY 681. Start at 19.80 N, 113.00 E and finish at 20.00 N, 113.00 E. The surveyed water depth is 1,000 feet.

**短句 UTC 对照**

> Create a pipeline inspection for LROV-150-001 on 1 December 2026, starting at 10:00 UTC and ending at 12:00 UTC. Water depth is 304.8 m.

**触发内部错误的 ISO 委托**

> Draft a subsea oil and gas pipeline inspection using LROV-150-001 and side-scan sonar on HYSY 681. Work window: 2026-12-01T10:00:00Z to 2026-12-01T12:00:00Z. Surveyed water depth: 1000 ft. Route: 19.8 N, 113.0 E to 20.0 N, 113.0 E.

**已验证的上海时间与米制临时演示输入**

> Create a subsea oil and gas pipeline inspection task for tomorrow from 6 PM to 8 PM Shanghai time. Use LROV-150-001, Side Scan Sonar, and support vessel HYSY 681. Set the start at 19.8 N, 113.0 E, the end at 20.0 N, 113.0 E, and the water depth to 304.8 meters.

这条完整指令在本轮真实工作台返回 12 月 1 日 18:00–20:00、正确起终点、304.8 米和 LROV-150-001，随后进入未来作业风险复核。tomorrow 相对于系统显示的上海日期；现场应逐项核对日期、水深和坐标，再考虑确认。

[临时演示输入的工作单](evidence/positive-workaround.png) · [过期遥测问答](evidence/positive-availability.png) · [语音输入框](evidence/positive-asr.png)
