# 本地引导填写验收

## 第 0 批

基线为 4345183，计划提交为 ea587d6。在独立工作树中关闭 MCP 和热重载，使用临时目录、临时数据库和脚本模型。采油树和管缆巡检案例均记录水深 300 米、暂不选机、开始时间待填。前者唯一候选为 WROV-250-001，后者包含多台单机。查询后版本不变，也没有发布或执行请求。

验收运行了 test_guided_intake、test_robot_candidate_grounding、test_turn_flow、test_issue_31_ui_state_contract。56 项和 2 个子测试通过；覆盖原样选回、失效重选、恢复、版本冲突和只读状态。

旧文案断言中，draft_fact_boundaries、normal_draft_intake 和 operation_time_evidence 的普通收集场景应保留“有后续引导、缺项和已写值正确”的语义。紧急模式的完整清单、明确查询全部缺项、英文回复、重复摘要和历史文本解析需分别保留覆盖。

## 第 1 批

原问句回归先失败，基线答复为“仍需补充：任务开始时间、任务结束时间、油田名称。”同一合成草稿改后询问“准备什么时候开始，预计做多久？”。时间暂缓后询问油田，查看时间释义及完整缺项均不写业务字段。遇到已保留持续时长的诊断，本轮只问开始时间，水深继续留在清单里。旧测试中同时询问水深的文案断言按此判据更新。

350 项和 6 个子测试通过，覆盖 guided_intake、draft_fact_boundaries、parameter_intent、time_decision、normal_draft_intake、operation_time_evidence、q1_q4、intake_fixes、robot_candidate_grounding、llm_semantic_authority。
