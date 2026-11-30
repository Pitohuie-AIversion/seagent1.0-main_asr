# 12 月 1 日对外英文演示彩排记录

| 项目 | 本次核查 |
| --- | --- |
| 系统 | SEAgent 对话工作台与 ROS 2 运行监控台 |
| 日期 | 2026 年 11 月 30 日，上海时间 |
| 版本 | 本机 main 工作区，基线 0f7cfff，含未提交和未跟踪的修复 |
| 环境 | Chrome 150、真实本地 Qwen3.5-9B 和 Qwen ASR、隔离的任务和历史目录。监控台另用模拟驱动、测试遥测和故障响应 |
| 结论 | 英文文字巡检任务已完成两次本地发布。语音输入、整段英文回执、部分监控操作和备用任务表达仍会影响现场展示 |

## 1. 明天可走的演示路线

1. 从主服务打开聊天页，在投屏前选择 **English (EN)**。全新浏览器即使首选语言为英语，页面也默认中文。切换后，刷新和跨标签页均能保留选择。运行监控使用同一主服务的 `/dashboard`。收尾时本机默认 8890 端口未监听，两台临时彩排服务也已退出。请在投屏前启动演示实例并打开首页。[启动说明](../../README.md#52-启动主服务)
2. 用 **What is the current system time?** 开场。真实服务在 Chrome 中约 0.2 秒显示英文模拟时间。宽泛的传感器知识查询也能回答，本次有 4,223 字符，含翻译耗时约 56 秒。短问题更适合现场节奏。
3. 演示 **Pipeline Inspection**。本次使用 LROV-150-001、Side Scan Sonar 和 HYSY 681，起点 19.8 N, 113.0 E，终点 20.0 N, 113.0 E，时间为模拟时钟的次日 20:00 至 23:00。先填水深 4000 米，可以展示 C004 超出设备 600 米上限；发送 **Change the water depth to 200 meters. Keep all other task parameters the same.**
4. 看工作单的缺项，按实际需要发送 **Set the cable type to Subsea Oil/Gas Pipeline.** 或 **Set the payload to Side-Scan Sonar System.** 两种表达都在真实模型上成功补入。未来计划还会提示 C032，阅读后点击 **Acknowledge risk and continue checks**，再点击发布按钮。彩排中确认前发布不可用，确认后按钮可用，发布后工作单显示 **Archived**。
5. 打开 **View History**，展示日期、坐标、水深和只读工作单。可对观众说 “The plan has been saved. Dispatch and execution are tracked separately.” 两条任务都写入隔离计划池；此次关闭真实派发。若展示监控，可单独展示正常模拟 DAG 的四步执行，标明是模拟驱动。

**可直接使用的英文建单原句**（真实模型彩排中仍需按工作单补一项）。

Create a subsea oil and gas pipeline inspection task for tomorrow from 8 PM to 11 PM. Use LROV-150-001, Side Scan Sonar, and support vessel HYSY 681. Set the start at 19.8 N, 113.0 E, the end at 20.0 N, 113.0 E, and the water depth to 4000 meters.

## 2. 会卡住或给出错误结论的监控演示

| 操作 | 实测与现场影响 |
| --- | --- |
| 悬链线工具保留默认值并计算 | 表单把“放缆长度 1000 米”送入海流速度字段，后端按 1000 节返回漂移 59,011,699.45 米。该结果不可用于说明工程能力，建议跳过此工具。[表单](../../frontend/ros2_dashboard.html#L2237) |
| 4D 世界模型中拉取资产快照 | 接口返回 200，页面报 `Cannot read properties of undefined (reading 'toFixed')`，设施明细显示失败。后端发 lat/lon，前端取 latitude/longitude。空旷直航及绕行两个按钮仍可单独算出路径。[前端](../../frontend/ros2_dashboard.html#L2721) · [数据结构](../../src/world_model/models.py#L73) |
| 阀门模板勾选卡阻故障后自动运行 | 页面按数组下标寻找阀门节点，提交请求缺少故障节点。显示 4/4 完成、0 次重规划；勾选框未触发所展示的故障。普通模拟执行可展示，勿将这次结果解读为故障自愈。[注入节点选择](../../frontend/ros2_dashboard.html#L2585) |
| 从独立 8088 入口或子路径反代打开扩展页签 | 独立服务能显示监控框架，但未提供扩展的 /api/dev 接口；在复现的 /proxy/8890/ 挂载方式下，扩展页签请求站点根路径。工具和规划返回 404，页面把 HTML 错误页当作 JSON。请用主服务根路径；现场若使用反代，应在投屏所用网址点击一次规划验证。[独立服务](../../dashboard_server.py#L55) · [规划请求](../../frontend/ros2_dashboard.html#L2790) |
| 展示双 GPU 模型拓扑 | 本次真实服务的本地 9B 后端就绪，配置里的 gpu1_heavy 健康检查为 unreachable。界面有双卡和 50 ms 静态说明，不能作为当前在线状态或实测延迟。以当天后端状态为准。[面板说明](../../frontend/ros2_dashboard.html#L1929) |

监控台的任务编排、世界模型和重规划是单独的演练入口。聊天中发布一条计划，不能据此判断控制台上的模拟任务就是这份计划，或机器人已执行。[项目架构边界](../../README.md#L210)

## 3. 真实英文输入和回执

- **长英文指令会漏参数。** 两个新会话都能正确记录时间、坐标、深度和设备。第一种完整描述含 “subsea oil and gas pipeline inspection”，仍追问管型；第二种显式写了管型、使用 “Side-Scan Sonar System”，仍漏载荷。按工作单分句补充后，两条记录分别成为 PI-20261130-001 和 PI-20261130-002。
- **英文回执偶尔混入中文。** 两次创建回执分别为 2,478 和 2,240 个字符，均全英文。补载荷另一次回执有 1,514 个字符，翻译质量检查失败后保留 “Side-Scan Sonar System (侧扫声呐系统)”。Chrome 里也能看到该原文。知识回答和发布回复有时还要等第二次翻译。本轮首次创建约 43 秒，修改水深约 18 秒，第一次确认发布约 11 秒，均为单次观测。[翻译回退](../../src/web/routes/chat.py#L442)
- **优先用工作单判断是否可发布。** 一次状态问答正确回答已保存 200 米，却称任务在等发布确认；同一时刻工作单为 blocked_soft，发布动作不可用。先处理软警告，等到 confirming。最终一份英文回执与实际任务的三种标识、设备编号、起止时间、起止坐标和水深共九项相符。
- **发布页有两种表示。** 英文解释里，同一艘船在不同回合显示为 Haiyang Shiyou 681 和 CNOOC 681。真实按钮发布后，聊天中还会显示原始任务 JSON，管型、设备、载荷和船名保留内部中文标准值。核对参数以工作单和原始记录为准。[原始 JSON 渲染](../../frontend/js/index.js#L4001)
- **英文语音识别正确，编辑框会变成中文。** 合成录音 “Set the water depth to two hundred meters” 经真实 ASR 返回 “Set the water depth to 200 meters.”，corrected_text 却为“将水深设置为 200 米。”。Chrome 的虚拟麦克风也走通录音、上传、识别，编辑框采用中文，等用户手动发送。损坏音频 422、服务不可用 503 的详情同样会出现中文。现场优先英文键入。[ASR 路由](../../src/web/routes/asr.py#L127) · [输入框回填](../../frontend/js/index.js#L3474)
- **备用任务对英文表达敏感。** 一个新会话将 “subsea cable burial” 拒为不支持；另一次明确使用 “Pipeline Burial” 并给出日期，正确建档并记录了时间和电力电缆。宽泛的 “Christmas tree valve operation” 被具体化为插入，给定的相对时间漏记，回执还把系统自动选的机器人描述成用户所选。明确 “Tree Valve Extraction”、绝对日期和 300 米后，实测正确记录拔出、时间和水深。备用模板此次核查到建档和字段采集。

## 4. 用户能看到的其他问题

| 场景 | 复现表现 |
| --- | --- |
| 英文载荷选择器 | 勾选英文选项后点确认，会把中英混合指令写入聊天气泡并再请求翻译；输入框里未发送的草稿会被覆盖。演示时先发完草稿，再操作选择器。[确认处理](../../frontend/js/index.js#L3018) |
| 已有卡片再切换语言 | 中文校验错误虽有对应英文，切换后仍见 “Validation incomplete” 加中文详情。恢复历史后再切英语，“打开原草稿”仍为中文。直接在英文模式打开该流程表现较好。[校验卡](../../frontend/js/index.js#L1458) · [草稿按钮](../../frontend/js/index.js#L3667) |
| 历史与派发 | 真实任务档案恢复成功，16 条历史发言均为英文，工作单为只读。缺少派发结果时，英文页面仍呈现“历史任务缺少发送结果，请核对发送记录。”；另一次注入历史列表 HTTP 500 时，点击按钮没有可见错误反馈。[派发说明](../../src/session/dialogue_snapshot.py#L421) · [历史列表](../../frontend/js/index.js#L3570) |
| 访问凭据 | 401 会打开凭据框，弹框固定中英并列，后端 401 正文为中文。凭据按标签保存，若现场启用鉴权，应在实际展示的标签内提前完成登录和重试。[凭据弹框](../../frontend/auth_controls.html#L5) |
| 监控台英文内容 | 九项工具说明、部分计算建议、动态 ROS 订阅标题和字段、未初始化的桥接说明仍有中文。两种航线均可计算，直航说明和绕行障碍物名称仍有中文，切换语言后已有规划结果保留原语言。术语纠错演练预填中文谐音样例。[工具目录](../../frontend/ros2_dashboard.html#L2184) · [航线说明](../../frontend/ros2_dashboard.html#L2820) |
| 错误反馈 | 注入清空追踪请求 HTTP 503，界面仍提示已清空。带环 DAG 被正确拒绝，但界面只显示 HTTP 400，未显示原因。[追踪清空](../../frontend/ros2_dashboard.html#L2678) · [DAG 反馈](../../frontend/ros2_dashboard.html#L2401) |
| 投屏尺寸 | 主聊天在 1440、1280、1024、780 和 390 像素无整页横向溢出。监控世界模型页在 780 像素时内容宽 792，多出 12 像素；1280 和 1440 像素正常。390 像素的两张可见任务表能聚焦和左右滚动。 |

## 5. 验证记录和边界

| 检查 | 结果与覆盖 |
| --- | --- |
| 项目默认全量 pytest | 7,005 项通过，598 个子测试通过，22 项跳过，23 条警告。使用工作区的隔离副本，模拟 ROS 工具的固定输出路径重定向至临时目录。跳过项含外部 ROS 库比较、在线海流数据和浏览器依赖。 |
| 另行运行的 Chrome 回归 | 83 项中 81 通过、2 失败。一项在切到英文后仍断言页签标题应为中文；另一项遍历移动看板表格时滚动失败。独立浏览器复查确认两张可见表能键盘横移，第三张表位于隐藏页签。 |
| 真实模型、浏览器和持久化 | 英文问答、两次完整巡检计划、真实 ASR、Chrome 的修改与风险确认和发布、历史读回均实测。只读历史限制生效。手机实际话筒、投影显示设备、会场网络、真实水下硬件与 ROS 执行反馈仍须在现场验证。 |
| 监控台正常样例 | 六个页签均打开。两种航线预设各返回 2、3 个航点；标准 DAG 可校验，模拟驱动可拆解、单步及自动完成 4/4；遥测过期和断联可区分，保留的读数标为陈旧。上海时钟设置、回读和非法值拒绝均通过。 |
| 客户端异常复验 | 本地 Werkzeug 的流式响应同时带 keep-alive 和 close。Python requests 在 SSE 后复用连接的两次后续读请求均超时，重建连接的两次均成功；Chrome 实际任务可发布。另一次旧确认凭据被 409 正确拒绝，换取当前凭据后即成功。 |
| 版本与复现 | 本次测试的是工作区内容。共享语言脚本、部分必要代码及回归用例尚未纳入 Git 跟踪，仅复制已提交的 main 无法重现本次状态。原始测量中包含模拟传感器、隔离历史和故障注入样本。 |

**主要证据入口。** 工作区源码见各项链接。机器上的本次核查记录包括 [全量测试输出](/tmp/seagent-rehearsal-W6Egd5eV/suite.log)、[浏览器按钮状态](/tmp/seagent-rehearsal-W6Egd5eV/buttons.json)、[真实语音编辑框](/tmp/seagent-rehearsal-W6Egd5eV/mic.json)、[真实模型混语回执](/tmp/seagent-en-demo-eEWpFT3w/extra_payload.json)、[归档恢复画面记录](/tmp/seagent-rehearsal-W6Egd5eV/real-restore.json)、[监控正常与异常场景](/tmp/seagent-dashboard-audit.Z7jQEn/extended.log)及[故障注入请求](/tmp/seagent-dashboard-audit.Z7jQEn/fault.log)。原始日志位于本机临时目录，核心观察值已写入以上表格。
