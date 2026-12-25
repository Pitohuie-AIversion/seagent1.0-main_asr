# 本地引导填写验收

## 第 0 批

基线为 4345183，计划提交为 ea587d6。在独立工作树中关闭 MCP 和热重载，使用临时目录、临时数据库和脚本模型。采油树和管缆巡检案例均记录水深 300 米、暂不选机、开始时间待填。前者唯一候选为 WROV-250-001，后者包含多台单机。查询后版本不变，也没有发布或执行请求。

验收运行了 test_guided_intake、test_robot_candidate_grounding、test_turn_flow、test_issue_31_ui_state_contract。56 项和 2 个子测试通过；覆盖原样选回、失效重选、恢复、版本冲突和只读状态。

旧文案断言中，draft_fact_boundaries、normal_draft_intake 和 operation_time_evidence 的普通收集场景应保留“有后续引导、缺项和已写值正确”的语义。紧急模式的完整清单、明确查询全部缺项、英文回复、重复摘要和历史文本解析需分别保留覆盖。

## 第 1 批

原问句回归先失败，基线答复为“仍需补充：任务开始时间、任务结束时间、油田名称。”同一合成草稿改后询问“准备什么时候开始，预计做多久？”。时间暂缓后询问油田，查看时间释义及完整缺项均不写业务字段。遇到已保留持续时长的诊断，本轮只问开始时间，水深继续留在清单里。旧测试中同时询问水深的文案断言按此判据更新。

350 项和 6 个子测试通过，覆盖 guided_intake、draft_fact_boundaries、parameter_intent、time_decision、normal_draft_intake、operation_time_evidence、q1_q4、intake_fixes、robot_candidate_grounding、llm_semantic_authority。

## 第 2 批

先用缺少右栏 guidance 的失败用例固定目标。面板复用后端校验、草稿版本及已有发送流程。时间、时长、水深、油田／井口和坐标有专用输入，其他缺项可回到对话填写。已暂缓是草稿提示偏好，字段仍为必填；解释和打开编辑器都是本地展示。发布后、只读历史及禁改状态不提供写入控件。

393 项和 75 个子测试通过，覆盖草稿、Bug 01、时间、指令组合、历史恢复、右栏契约及旧版本回放。第 4 批历史基线文件原样保留；四个案例只替换预期回复中已获批准修改的提示句，其他回执、版本、状态及可用动作仍逐项精确比较。

**实际浏览器验收**：独立回环端口、临时 SQLite 和结果目录，脚本模型、真实 Flask 和 Chrome。桌面用键盘展开时间表单，查看解释，输入北京时间 2027-01-12 09:00 和 2 小时，右栏及回执分别写入 09:00 和 11:00。暂缓水深后版本不变，刷新仍可恢复填写。在 390 像素宽页面按回车写入 315 米。第二客户端将水深改为 320 米后，旧表单被 HTTP 409 拒绝；刷新状态后填写流花 11-1 油田，水深保持 320 米，连续提交两次只发出一个聊天请求。未产生归档文件或控制回执。

这里修复了两处由浏览器回放发现的问题：恢复草稿时控件需绑定响应对应的会话；冲突刷新进入可修改的警告状态时应继续允许填写空项。工作单的只读及改写权限仍取自服务端。

[桌面实测截图](guided-intake-preview.png) · [窄屏实测截图](guided-intake-preview-mobile.png)。可在本地用带 Playwright 的 Python 运行下列复测；测试服务器随脚本退出，业务解释器用安装了项目依赖的本地环境。

```bash
python regression/seagent1/guided_intake_browser.py --server-python /tmp/seagent-stage3-gate-clean.wh3seRPp/bin/python --screenshot docs/development/guided-intake-preview.png
```

本轮是第 0 至第 2 批专项验收，未执行全量发布验收或真实模型评测。后续批次等待体验评审。
