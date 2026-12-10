# SEAgent 1.0 内测环境

## 独立运行

内测入口仅绑定本机回环地址。给它一个新建的私有目录和独立 Web 端口。运行目录包含结果、历史、任务与下发数据库、ROS 编号、模拟状态、网关配置和日志。进程全程锁住该目录。保留同一个目录可重启，部署回退时也保留目录和数据库。

```bash
python internal_beta.py --data-root /path/to/private-seagent-beta --port 18890
```

该入口复用已经健康的 Qwen、ASR 服务，用 `SEAGENT_MODEL_URL` 和 `SEAGENT_ASR_URL` 指定接口。它不会启动或重启模型服务。应用同时只接受一个推理请求，忙时返回 429。网关锁定到进程新建的回环模拟器，HTTP 入口禁止修改网关、模拟时钟、全局遥测和设备控制。内测遥测是版本化的合成场景，由本地模拟器的回传健康状态驱动，最多每分钟采样一次，使用原有的观测过期与准入规则。

## 验证

```bash
python scripts/smoke_internal_beta.py --data-root /tmp/new-seagent-beta-smoke
python -m pytest -q tests/test_internal_beta_runtime.py
python scripts/test_pipeline.py --suite gate --timeout 1800
```

真实模型冒烟只用独立运行目录。覆盖普通文本对话、英文录音识别及后续对话、即时工单模拟下发与确认回执、计划工单的到期发现、执行复检及模拟下发与确认回执。脚本在验证进程中推进时钟，等待真实后台到期扫描，最后核对本地模拟器收到的任务帧数。
