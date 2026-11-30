# 文档索引

整理日期：2026-11-27（最近补充代码与原型边界核对）。当前实现以代码、配置和实际测试结果为依据；历史报告中的用例数量、阈值和缺陷状态只对应记录时的版本。逐文件范围、修订状态和剩余证据缺口见[文档审查清单](documentation-audit.md)。

## 当前使用与维护

| 内容 | 入口 |
| --- | --- |
| 安装与启动 | [项目 README](../README.md) |
| 运行架构、模块状态、遥测门禁 | [架构总览](architecture/overview.md) |
| 前端工作台、HUD 监控与移动端交互 | [前端工作台架构](architecture/frontend-workspace.md) |
| 会话确认、快照恢复与生命周期 | [会话确认与恢复架构](architecture/session-confirmation-recovery.md) |
| 路由、槽位、候选和持久化契约 | [当前设计契约](current_design_contract.md) |
| 归档、发送状态与重试边界 | [执行下发契约](execution_dispatch_contract.md) |
| 海博会演示脚本与多轮演练用例 | [海博会演示脚本](development/haibo-demo-dialogue.md) |
| 自动化测试、CPU/GPU 环境与产物隔离 | [开发测试指南](development/testing.md) |
| 治理场景与对应测试 | [验收矩阵](development/governance-acceptance-matrix.md) |
| ROS 2 配置与集成 | [运行配置设计](architecture/ros2_runtime_configuration.md)、[ROS MCP 说明](../mcp/ros-mcp/README.md) |
| 海流查询与作业窗口 | [海流 MCP 说明](../mcp/operation-time-window/README.md) |
| 贡献流程 | [CONTRIBUTING](../CONTRIBUTING.md) |
| 文档覆盖与本轮验证 | [逐文件审查清单](documentation-audit.md)、[测试运行记录](../test_logs/documentation-review-2026-09-30.md) |

## 决策与历史证据

- [ADR 目录](decisions/) 保存设计决策；后续决策可能替代早期方案，例如 ADR-005 更新 ADR-001 的语义路由方式。
- [治理基线](architecture/governance-baseline.md) 保留 G0.1 的背景与保护边界，并标注后续变化。
- [Phase 1.5 验证记录](progress/phase-1-5-validation.md) 是历史阶段记录。
- [2026-09-26 用户流程验收](progress/2026-09-26-user-journey-audit.md) 和 [2026-09-26 至 27 日真实模型验收](progress/2026-09-26-real-model-dialogue-audit.md) 包含当时的环境、结果与验证限制。
- [2026-10-15 GPU 恢复后的真实对话复测](progress/2026-10-15-real-model-followup.md) 记录时间、载荷与回复事实修复，以及真实模型交互、归档恢复和全量回归的独立证据。
- [2026-10-15 真实用户压力与边界测试](progress/2026-10-15-stress-boundary-followup.md) 保留修复前的组合时长、载荷指令、并发、流式响应和发布边界实测结果。
- [2026-10-15 压力与边界问题修复](progress/2026-10-15-stress-boundary-fixes.md) 记录后续时间/载荷修复、有限请求重放、实时进度，以及定向、全量、真实模型和归档恢复的独立验证证据与保留限制。
- [2026-10-19 整轮限制与状态查询修复](progress/2026-10-19-whole-turn-protection-fixes.md) 记录任务、时间和载荷修改限制的作用范围、状态查询与重置竞态，以及本轮回归和真实模型验证结果。
- [海博会 7 轮真实场景演示对话记录与 5 小时交付用例](development/haibo-demo-dialogue-record-20261021.md) 记录海博会实地演练多轮交互用例及验收。
- [现代工业 UI 设计参考体系与端到端预览](ui-references/README.md) 对标 Palantir Workshop、Foxglove Agent、Kongsberg OceanView 与 Greensea Workspace。
- [海流 MCP 设计与实现状态](../mcp/operation-time-window/DESIGN_SPEC.md) 描述独立模块的现状；[历史海流测试记录](../mcp/operation-time-window/evidence/current_status.json) 文件名中的 `current` 不代表实时结果。该模块尚未成为主 DialogueManager 的默认运行链路。
- ROS MCP 的[当前协议报告](../mcp/ros-mcp/docs/adapter_specification_report.md)及[2026-09-30 协议核对 PDF](../mcp/ros-mcp/docs/SEAgent_ROS2_MCP_Protocol_Review_20260930.pdf)区分生产适配器和 stdio Mock；[原集成 PDF](../mcp/ros-mcp/docs/SEAgent_ROS2_MCP_Integration_Report.pdf)保留为历史材料，不能独立作为现行接口说明。
- 时间调研的[来源核对与实现边界](../artifacts/temporal-research-source-review.md)及[PDF](../artifacts/temporal-research-source-review.pdf)补充本次核实的一手资料、当前代码对照和定向测试；[原草案](../artifacts/deep-research-report.md)仍保留历史方案属性，旧引用的原 URL 映射尚未恢复。
- [2026-11-10 多后端工具调用治理](progress/2026-11-10-multibackend-tool-calling-governance.md) 与 [2026-11-12 水下任务全流程编排验收](progress/2026-11-12-subsea-mission-orchestration-and-autonomy-closeout.md) 保留对应迭代的模块实现与单元测试验收结果；其中编排、4D 世界模型、弱通信、动态重规划与 `RobotGateway` 目前仅挂载于 `/api/dev/*` 与控制台演练，尚未接入 `DialogueManager` 生产主发布链路。
- [CHANGELOG](../CHANGELOG.md)、[历史产物报告](../artifacts/) 和 [测试报告](../test_logs/) 保留演进证据。机器临时目录中的原始日志可能不随仓库克隆提供。

## 文档维护约定

- 仓库内文件使用相对链接，避免 `file://` 和某台机器的工作区绝对路径。
- 当前文档应区分默认启用、开关控制、外部依赖和规划能力。
- 历史报告保留原结论；补充日期和迁移说明，不把过去的测试结果改写成当前验收结果。
- 测试引用必须指向实际文件及函数。无法核实的覆盖项标为待验证，不凭测试名称宣布通过。
- 文档修订检查本地链接、测试引用和补丁格式；涉及行为结论时运行对应已有测试。完整应用验收仍按开发测试指南执行。
