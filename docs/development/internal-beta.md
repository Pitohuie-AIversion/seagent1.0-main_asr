# SEAgent 1.0 内测环境

## 独立运行

内测入口仅绑定本机回环地址。给它一个新建的私有目录和独立 Web 端口。运行目录包含结果、历史、任务与下发数据库、ROS 编号、模拟状态、网关配置和日志。进程全程锁住该目录。保留同一个目录可重启，部署回退时也保留目录和数据库。

```bash
python internal_beta.py --data-root /path/to/private-seagent-beta --port 18890
```

该入口复用已经健康的 Qwen、ASR 服务，用 `SEAGENT_MODEL_URL` 和 `SEAGENT_ASR_URL` 指定接口。它不会启动或重启模型服务。应用同时只接受一个推理请求，忙时返回 429。网关锁定到进程新建的回环模拟器，HTTP 入口禁止修改网关、模拟时钟、全局遥测和设备控制。内测遥测是版本化的合成场景，由本地模拟器的回传健康状态驱动，最多每分钟采样一次，使用原有的观测过期与准入规则。

## 单人轮换试用

为场次管理入口准备一个独立的私有目录，并通过环境变量 `SEAGENT_TRIAL_ADMIN_TOKEN` 提供管理凭据。
用 `admin` 和该凭据访问 `/manage`。试用者通过页面生成的链接领取场次。

```bash
python single_trial.py --data-root /path/to/private-single-trial --port 18892
```

管理入口默认绑定回环，可通过独立 HTTPS 代理访问。在目标机直接开放内网 HTTPS 时，传入目标机内网 IP、证书和私钥，例如：

```bash
python single_trial.py --data-root /path/to/private-single-trial \
  --bind 192.168.30.12 --port 18892 --tls-cert /path/to/server.crt --tls-key /path/to/server.key
```

默认领取时限为 30 分钟，试用时长为 120 分钟，均可在页面配置。领取时限从链接生成开始，试用时长从首次领取开始。
待领取链接可以重发，重发使旧链接失效。试用中可以延长时长或结束场次。
截止由服务端计算，与浏览器时钟和作业模拟时间无关。过期之后可开启下一场。

每次开启场次时，管理入口启动一个绑定回环的试用进程，并在管理目录下生成独立场次目录。
同一时刻只有一个可领取或试用的场次。领取后，资格限定在该浏览器和该场次路径内。
结束场次会撤销访问并关闭进程。管理进程重启时，之前的链接和试用资格失效，历史运行目录保留。
场次目录的 `trial.json` 保存场次编号、时限及结束原因，`runtime` 保存该场的历史、任务、模拟状态和运行日志。

计划工单复检通过专用试用入口使用本场模拟器，管理凭据和网关凭据由服务端保管。
阶段 0 的独立启动命令仍可用于内部基线验证。

## 试用反馈与自动诊断

启用截图上传前，请在单人试用运行环境安装图片解码依赖：

```bash
python -m pip install -r requirements/trial-feedback.txt
```

试用者从对话标题栏或运行监控顶栏的「反馈」打开表单，可填写文字并附最多 3 张 PNG、JPEG 或 WebP 截图，每张最多 5 MB。
打开时关联当前页面最近 15 分钟内的至多 8 条相关请求，保存请求编号、结果、必要的脱敏运行日志以及代码、模型和配置版本。
Git 工作树自动读取提交号。用 Git 归档部署时请设置 `SEAGENT_RELEASE_COMMIT`，用于标记归档版本。
诊断缺失时仍可提交。截图仅接收试用者选择的文件，服务端解码后重新保存以清除原文件元数据。

反馈保存在当前场次的 `feedback` 目录。成功后页面返回编号，网络失败时原表单仍可重试。
在 `/manage` 选择「查看试用反馈」即可按编号检索、查看诊断、下载截图和修改处理状态。
场次结束后试用入口不再读取或写入该场的反馈，负责人仍可从管理入口核查。

## 验证

```bash
python scripts/smoke_internal_beta.py --data-root /tmp/new-seagent-beta-smoke
python -m pytest -q tests/test_internal_beta_runtime.py tests/test_single_trial.py tests/test_trial_feedback.py
python scripts/test_pipeline.py --suite gate --timeout 1800
```

真实模型冒烟只用独立运行目录。覆盖普通文本对话、英文录音识别及后续对话、即时工单模拟下发与确认回执、计划工单的到期发现、执行复检及模拟下发与确认回执。脚本在验证进程中推进时钟，等待真实后台到期扫描，最后核对本地模拟器收到的任务帧数。
