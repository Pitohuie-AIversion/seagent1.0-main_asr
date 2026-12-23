# 第 0 批复现记录

2026-12-23 在源机隔离副本运行。父提交为 `ab4f9fb92dbd810be1435185cfb353170973659d`，包含工作区已完成的 0T 翻译修复。第 0 批只固定输入、预期、对照和测试范围。代码副本不含运行数据。模型为 `tests.interaction_plan_support.ScriptedLLM`，使用预设计划和候选，无模型服务请求。对话和调度时钟固定为北京时间 2026-12-23 14:00:00。

## 复现结果

[定向用例](batch0_baseline.py) 共 42 项，24 项通过、18 项失败。10 个编号均有独立失败与成功对照。每项断言的是应有的业务结果。后续每批都要检查具体失败编号，不能用失败总数持平判断没有回归。

| 编号 | 修复批次 | 失败 / 总数 | 观察与对照 |
|---|---|---:|---|
| W01 | 1 | 2 / 4 | “设备待定，水深不要改”随片段截断丢失，260 米被改成 350 米。相同候选配完整输入保留 260 米。 |
| W02 | 1 | 2 / 8 | 有“或者400米，工具待定”时只选第一句会写 350 米。完整输入或只去掉工具分句均不写水深。 |
| T01 | 2 | 2 / 4 | “5分钟后开始，持续2小时”未生成时间窗口。改用“今天14点05分开始”得到 14:05–16:05。 |
| T02 | 2 | 3 / 6 | 旧窗口 17:00–18:00 被改成 17:00–19:00。改用明确时刻后正确覆盖两个端点。 |
| P01 | 3 | 4 / 10 | 开工前 1 秒、5、59、60 分钟的中文回复及历史均误称立即执行。61 分钟中文和全部英文对照无此断言失败。全部一份归档、刷新前后均为 SCHEDULED、模拟发送零帧。 |
| M01 | 4a | 1 / 2 | 拒绝指定机号和改水深后加“其他不变”漏写水深，去掉末句可写 350 米。 |
| M02 | 4a | 1 / 2 | 同样操作加“不要发布”漏写水深，去掉末句可写。两者都不得发布。 |
| M03 | 4b | 1 / 2 | 推荐在前只给菜单，改水深在前可同时写入并给出菜单。 |
| M06 | 4c | 1 / 2 | 加“机号待定”导致两个坐标均未提交，去掉该句后按标签一次写入。 |
| M07 | 4c | 1 / 2 | 加“起点待定”后水深未更新，去掉该句可写 350 米。 |

W 组交叉空候选和 350 米候选。T 组有空候选和正确窗口，T02 另有旧值候选。M 组检查其他字段未变。所有草稿样例从独立草稿快照起步，处理后再次序列化并恢复，比较实际字段差异、版本和回执。未决事项可能使版本变化，不能据此断定水深已写入。

P01 通过 Flask 测试客户端走确认发布、历史读取和会话刷新。使用独立归档目录及模拟 WebSocket，调度判断和归档走业务代码。61 分钟触发 C032 时按已有流程确认软告警。英文通过只表示没有误报立即发送，不证明所有前端展示正确。草稿用例不进入下发路径，帧数字段记为空。浏览器通用回放是独立检查，尚待各业务批次在隔离双入口连接实际模型验收。

## 复验

在独立工程副本根目录运行，使用项目测试环境。先执行既有门禁和[关联模块清单](batch0_related.txt)。若清单已包含整个文件，就不再将同一文件中的单项重复交给 pytest。第 0 批实测范围为 39 个文件、1,655 个唯一节点。下列三步分开执行，避免资源争用。

```bash
export TZ=Asia/Shanghai ENABLE_MCP=0 DISABLE_HOT_RELOAD=1 PYTHONDONTWRITEBYTECODE=1
out=$(mktemp -d)
suite=regression/seagent1
awk -F'::' 'NR==FNR {whole[$1]=1; next} !($1 in whole)' \
  "$suite/batch0_related.txt" "$suite/field_gate.txt" > "$out/remaining.txt"
python -m pytest -q -p no:cacheprovider --tb=short --junitxml="$out/base.xml" \
  $(cat "$out/remaining.txt" "$suite/batch0_related.txt")
```

```bash
PYTHONPATH=tests:. python tests/run_trial_browser_regression.py
```

```bash
SEAGENT_BASELINE_DIR="$out/cases" python -m pytest -q -p no:cacheprovider --tb=short \
  --junitxml="$out/baseline.xml" "$suite/batch0_baseline.py"
```

定向用例显式运行，未修复时退出码为 1。每次使用新的输出目录，按用例编号关联 JSON 和 JUnit 结果。单独排查可执行下列命令。

```bash
python -m pytest -q 'regression/seagent1/batch0_baseline.py::test_draft[W01-first-empty]'
python -m pytest -q 'regression/seagent1/batch0_baseline.py::test_publication[P01-60min-zh]'
```

按计划修复后将通过的具体节点加入 `field_gate.txt`，继续保留整组独立对照。禁止用跳过、预期失败或把错误结果改成期望值消除红色记录。
