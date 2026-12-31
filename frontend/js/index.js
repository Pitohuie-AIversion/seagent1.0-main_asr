(function () {
  if (window.__seagentFrontendInitialized) return;
  window.__seagentFrontendInitialized = true;

  function initFrontend() {
    // 动态检测 API 基础路径（兼容 Jupyter Proxy 代理访问）
    const adminWorkspace = location.pathname === '/manage/workspace/';
    const adminHeaders = adminWorkspace
      ? { 'X-Trial-CSRF': document.querySelector('meta[name="workspace-csrf"]').content } : {};
    const API_BASE = (() => {
      if (adminWorkspace) return '/manage/workspace';
      const path = window.location.pathname;
      // 匹配 /jupyter/proxy/8890/ 或 /proxy/8890/ 等代理路径
      const proxyMatch = path.match(/^(.*\/proxy\/\d+)\/?/);
      return proxyMatch ? proxyMatch[1] : '';
    })();

    const managedTrial = adminWorkspace || /^\/trial\/[0-9a-f]{16}\/proxy\/\d+$/.test(API_BASE);
    const sessionStorageKey = managedTrial ? `seagent_session_id:${API_BASE}` : 'seagent_session_id';
    const trialSession = managedTrial ? import('./trial-session.js') : null;
    if (managedTrial) {
      document.querySelector(".clock-settings").style.display = "none";
    }
    function reportTrialUsage(event) {
      trialSession?.then(({ reportUsage }) => reportUsage(event)).catch(() => {});
    }

    let sessionId = null;
    let isDone = false;
    // Issue #31: 并发请求防重控制
    let isSending = false;
    let restoringSession = true;
    let voiceEnabled = !managedTrial;
    let trialAsrAvailable = true;
    let currentRequestSeq = 0;
    let currentAbortController = null;
    let asrAbortController = null;
    let composerAsrRequest = null;
    let composerRevision = 0;
    let recordingRevision = 0;
    let trialEnded = false;
    let retryTurn = null;
    let publicationUncertain = false;
    const receiptKey = sessionStorageKey + ':publication';
    let publicationLookup = null;
    try {
      const saved = JSON.parse(sessionStorage.getItem(receiptKey));
      if (typeof saved?.sid === 'string' && /^[a-f0-9]{32}$/.test(saved.turn)) publicationLookup = saved;
    } catch {}
    let pendingReset = null;
    let recoverySessionId = null;
    let trialEpoch = null;
    let sessionGeneration = 0;
    window.sessionGeneration = sessionGeneration;
    let currentActions = { can_send: true };
    let currentReadOnly = false;
    let timeUpdateInterval = null;
    let clockSample = null;
    let clockRequestPending = false;
    let isTimePickerEditing = false;
    let lastReloadEventId = 0;
    let reloadPollTimer = null;
    let isReloadPollInFlight = false;


    const messageContainer = document.getElementById('messages');
    const pendingTranslations = new WeakMap();
    const messageInput = document.getElementById('messageInput');
    const voiceBtn = document.getElementById('voiceBtn');
    const asrPanel = document.getElementById('asrPanel');

    function configureVoice(enabled) {
      voiceEnabled = enabled;
      voiceBtn.hidden = !enabled;
      asrPanel.hidden = !enabled;
      document.getElementById('inputHint').dataset.ui = enabled ? 'inputHint' : 'textHint';
    }
    configureVoice(voiceEnabled);
    const sendBtn = document.getElementById('sendBtn');
    const resetBtn = document.getElementById('resetBtn');

    let mediaStream = null;
    let audioContext = null;
    let recorderSource = null;
    let recorderProcessor = null;
    let recordedChunks = [];
    let recordingSampleRate = 16000;
    let isRecording = false;
    let voiceTimer = null;

    const RESET_ACTIONS = Object.freeze({
      can_send: true,
      can_modify: true,
      can_confirm: false,
      can_ignore_soft_warning: false,
      can_publish: false,
      can_cancel: true,
    });

    // --- i18n configurations ---
    const workspace = window.SEAgentWorkspace;
    const languagePreference = window.SEAgentLanguage;
    let currentLang = languagePreference?.get() || 'zh';
    let lastResponseData = null;
    let replacementVersion = null;

    function displayedVersion() {
      return lastResponseData?.ui_state?.slot_version ?? replacementVersion;
    }

    const I18N = {
      zh: {
        title: "水下多智能体任务决策系统",
        subtitle: "任务准入｜状态解析｜环境理解｜智能应答",
        simtime: "模拟时间",
        setBtn: "设置",
        simtimeHint: "点击设置可自定义基准时间",
        curtask: "当前任务",
        statusTitle: "阶段",
        constraintTitle: "冲突与警告",
        collected: "已收集字段",
        missing: "缺失字段",
        finaljson: "最终任务JSON",
        history: "历史记录",
        historyBtn: "查看历史",
        resetBtn: "重新开始",
        inputPlaceholder: "描述您的水下任务...",
        voiceBtn: "语音",
        trialVoiceUnavailable: "语音服务暂不可用，可以继续文字试用。",
        voiceStop: "停止",
        sendBtn: "发送",
        none: "暂无",
        allCollected: "✅ 所有必填字段已齐全",
        transTranslate: "翻译 (Translate)",
        transOriginal: "显示原文 (Show Original)",
        transTranslating: "正在翻译...",
        transFailed: "翻译失败",
        transNetError: "网络错误",
        transRetrying: "翻译重试中...",
        transFallback: "⚠️ 翻译失败，点击重试",
        historyTitle: "历史记录",
        historyNone: "暂无历史记录",
        historyLoadedReadOnly: "📜 已加载历史任务记录（只读模式）。如需创建新任务，请点击\"重新开始\"。",
        taskCancelMsg: "任务已取消。如需重新规划，请重新开始。",
        taskRejectedMsg: "⚠️ 任务已被拒绝，请修改参数后重新开始。",
        welcomeMsg: `您好，SEAgent 水下多智能体任务决策系统已就绪。

系统提供以下两类核心交互能力，并将根据您的输入自动识别需求并进入相应处理流程：

## 知识与状态查询

用于查询机器人能力与设备参数、载荷与工具信息、任务流程、系统功能及相关状态信息。查询过程为**只读模式**，不会创建、修改或发布任务。

示例：  
“金牛座一号机的最大作业水深是多少？”

---

## 任务创建与准入

根据作业需求收集任务目标、时间、位置、环境条件、执行机器人及载荷配置等关键信息，并进行任务完整性与约束校验。

满足准入条件后，系统将生成**待确认任务**，经您确认后方可发布。

示例：  
“执行海底油气管道巡检，起点115.2°E 20.1°N，水深300米，使用观察级深海机器人。”

---

请直接描述您的作业需求，或提出需要查询的问题。`,
        timeAlert: "请选择要设置的模拟时间",
        timeSuccess: "模拟时间已更新",
        timeError: "设置模拟时间失败",
        timeNetError: "设置模拟时间网络错误，请检查服务是否启动",
        voiceRecording: "正在录音...",
        voiceStopping: "正在停止录音...",
        voiceTranscribing: "正在转写...",
        voiceNoAudio: "没有录到音频，请重试。",
        voiceEmptyText: "未识别到有效文本，请重新录音或手动输入。",
        voiceError: "语音转写失败：",
        voiceNotSupport: "当前浏览器不支持麦克风录音。",
        voiceNeedsHttps: "请通过 HTTPS 打开试用界面后录音。",
        voiceNotAvailable: "录音不可用：",
        rawTranscript: "原始转写：",
        correctedTranscript: "纠错后：",
        replacementList: "替换列表：",
        warningsLabel: "警告：",
        autoSentLabel: "已自动发送至对话。",
        manualConfirmLabel: "请确认或编辑后点击发送。",
        restoreFailed: "还原失败: ",
        restoreNetError: "还原失败，请检查网络",
        networkError: "网络错误，请重试。",
        resetFailed: "未能核对重置结果，请再次点击“重新开始”或刷新页面。",
        emergencyBadge: "紧急任务",
        emergencyInterventionBadge: "紧急干预",

        // Telemetry labels
        labelLink: "通信链强",
        labelLatency: "信道延迟",
        labelBattery: "潜器电量",
        labelSonarRadar: "声呐雷达扫描",
        labelRange: "扫描半径",
        labelFreq: "载波频率",
        labelEnvMonitor: "水下环境监视",
        labelWaterDepth: "水深",
        labelCurDepth: "当前深度",
        labelPressure: "静水压力",
        labelWaterTemp: "环境水温",
        labelSystemDiag: "动力分配与诊断",
        labelTelemetryStream: "系统遥测事件流"
      },
      en: {
        title: "Underwater Multi-Robot Decision System",
        subtitle: "Task Admission | State Parsing | Environmental Recognition | Intelligent Response",
        simtime: "Simulated Time",
        setBtn: "Set",
        simtimeHint: "Click Set to customize baseline time",
        curtask: "Current Task",
        statusTitle: "Phase",
        constraintTitle: "Conflicts & Warnings",
        collected: "Collected Fields",
        missing: "Missing Fields",
        finaljson: "Final Task JSON",
        history: "History",
        historyBtn: "View History",
        resetBtn: "Restart",
        inputPlaceholder: "Describe your underwater task...",
        voiceBtn: "Voice",
        trialVoiceUnavailable: "Voice is unavailable. You can continue by typing.",
        voiceStop: "Stop",
        sendBtn: "Send",
        none: "None",
        allCollected: "✅ All required fields collected",
        transTranslate: "Translate",
        transOriginal: "Original",
        transTranslating: "Translating...",
        transFailed: "Translation failed",
        transNetError: "Network error",
        transRetrying: "Retrying translation...",
        transFallback: "⚠️ Translation failed. Click to retry",
        historyTitle: "History",
        historyNone: "No history records",
        historyLoadedReadOnly: "📜 History task loaded (Read-Only). Click 'Restart' to create a new task.",
        taskCancelMsg: "Task cancelled. Click 'Restart' to plan a new one.",
        taskRejectedMsg: "⚠️ Task rejected. Please modify parameters and restart.",
        welcomeMsg: `Hello, SEAgent Underwater Multi-Agent Task Decision System is ready.

The system provides the following two core interaction capabilities and will automatically identify requirements and enter the corresponding workflow based on your input:

## Knowledge & Status Query

Used to query robot capabilities and equipment parameters, payload and tool information, task workflows, system functions, and related status information. The query process is in **read-only mode** and will not create, modify, or publish tasks.

Example:  
“What is the maximum operating depth of Taurus Unit 1?”

---

## Task Creation & Admission

Collects key information such as task objectives, time, location, environmental conditions, executing robots, and payload configurations according to operational requirements, and performs task integrity and constraint verification.

Once admission conditions are met, the system will generate a **pending confirmation task**, which can only be published after your confirmation.

Example:  
“Inspect the subsea oil & gas pipeline, starting point 115.2°E 20.1°N, depth 300 m, using an observation-class deep-sea robot.”

---

Please describe your operational requirements directly, or ask the question you wish to query.`,
        timeAlert: "Please select a time to set",
        timeSuccess: "Simulated time updated",
        timeError: "Failed to set simulated time",
        timeNetError: "Failed to set simulated time, please check if the server is running",
        voiceRecording: "Recording...",
        voiceStopping: "Stopping recording...",
        voiceTranscribing: "Transcribing...",
        voiceNoAudio: "No audio captured, please try again.",
        voiceEmptyText: "No valid text transcribed. Re-record or type manually.",
        voiceError: "Speech transcription failed: ",
        voiceNotSupport: "This browser does not support microphone recording.",
        voiceNeedsHttps: "Open the trial workspace over HTTPS to use the microphone.",
        voiceNotAvailable: "Recording unavailable: ",
        rawTranscript: "Raw Transcript: ",
        correctedTranscript: "Corrected: ",
        replacementList: "Replacements: ",
        warningsLabel: "Warnings: ",
        autoSentLabel: "Sent to chat automatically.",
        manualConfirmLabel: "Please confirm/edit and click Send.",
        restoreFailed: "Restore failed: ",
        restoreNetError: "Restore failed, please check network",
        networkError: "Network error, please try again.",
        resetFailed: "Restart could not be verified. Retry Restart or reload this page.",
        emergencyBadge: "Urgent task",
        emergencyInterventionBadge: "Emergency intervention",

        // Telemetry labels
        labelLink: "LINK STRENGTH",
        labelLatency: "LATENCY",
        labelBattery: "ROV BATTERY",
        labelSonarRadar: "Sonar Radar Sweep",
        labelRange: "Scan Range",
        labelFreq: "Frequency",
        labelEnvMonitor: "Subsea Environment",
        labelWaterDepth: "Depth",
        labelCurDepth: "Current Depth",
        labelPressure: "Hydro Pressure",
        labelWaterTemp: "Water Temp",
        labelSystemDiag: "Diagnostics",
        labelTelemetryStream: "Telemetry stream logs"
      }
    };

    const FIELDS = {
      task_id: { zh: "任务编号", en: "Task ID" },
      task_type: { zh: "任务类型", en: "Task Type" },
      start_time: { zh: "任务开始时间", en: "Task Start Time" },
      end_time: { zh: "任务结束时间", en: "Task End Time" },
      cable_position: { zh: "管缆位置", en: "Cable Position" },
      cable_type: { zh: "管缆类型", en: "Cable Type" },
      start_point: { zh: "起始点经纬度", en: "Start Coordinates" },
      end_point: { zh: "结束点经纬度", en: "End Coordinates" },
      water_depth: { zh: "水深（米）", en: "Water Depth (m)" },
      equipment_family: { zh: "作业机器人系列", en: "Robot Family" },
      equipment_type: { zh: "作业设备型号", en: "Equipment Model" },
      equipment_unit_id: { zh: "具体机器人编号", en: "Robot Unit ID" },
      equipment_name: { zh: "设备全称", en: "ROV Name" },
      payload: { zh: "载荷", en: "Payload" },
      oilfield_name: { zh: "油田名称", en: "Oilfield Name" },
      oilfield_coordinates: { zh: "油田经纬度坐标", en: "Oilfield Coordinates" },
      wellhead_id: { zh: "井口编号", en: "Wellhead ID" }
    };

    const VALUES = {
      // 任务模板键与规范任务类型（来源：task_schemas.yaml）
      "pipeline_inspection": { zh: "管缆巡检", en: "Pipeline Inspection" },
      "pipeline_burial": { zh: "管缆埋设", en: "Pipeline Burial" },
      "tree_valve_operation": { zh: "采油树控制面板阀门插拔", en: "Tree Valve Operation" },
      "管缆巡检": { zh: "管缆巡检", en: "Pipeline Inspection" },
      "管缆埋设": { zh: "管缆埋设", en: "Pipeline Burial" },
      "采油树控制面板插入": { zh: "采油树控制面板插入", en: "Tree Valve Insertion" },
      "采油树控制面板拔出": { zh: "采油树控制面板拔出", en: "Tree Valve Extraction" },
      "采油树控制面板插拔": { zh: "采油树控制面板插拔", en: "Tree Valve Operation" },
      "未识别": { zh: "未识别", en: "Unidentified" },

      // 管缆类型（来源：assets.yaml）
      "海底油气管道": { zh: "海底油气管道", en: "Subsea Oil/Gas Pipeline" },
      "电力电缆": { zh: "电力电缆", en: "Power Cable" },
      "光纤通信缆": { zh: "光纤通信缆", en: "Fiber Optic Cable" },

      // 机器人大类、机器人族与标准型号（来源：robot_fleet.yaml）
      "管缆埋设机器人": { zh: "管缆埋设机器人", en: "Cable Burial Robot" },
      "工作级ROV": { zh: "工作级 ROV", en: "Work-Class ROV" },
      "观察级ROV": { zh: "观察级 ROV", en: "Observation-Class ROV" },
      "AUV": { zh: "AUV", en: "Autonomous Underwater Vehicle (AUV)" },
      "履带式海底重载作业机器人": { zh: "履带式海底重载作业机器人", en: "Crawler-Type Heavy-Duty Seabed Robot" },
      "拖曳式海底重载作业机器人": { zh: "拖曳式海底重载作业机器人", en: "Towed Heavy-Duty Seabed Robot" },
      "特种工作级深海机器人": { zh: "特种工作级深海机器人", en: "Special Work-Class Deep-Sea Robot" },
      "通用工作级深海机器人": { zh: "通用工作级深海机器人", en: "General Work-Class Deep-Sea ROV" },
      "轻型工作级深海机器人": { zh: "轻型工作级深海机器人", en: "Light Work-Class Deep-Sea ROV" },
      "观察级深海机器人": { zh: "观察级深海机器人", en: "Observation-Class Deep-Sea ROV" },
      "水下无人自主航行器": { zh: "水下无人自主航行器", en: "Autonomous Underwater Vehicle" },
      "履带式海底重载作业机器人 1600HP": { zh: "履带式海底重载作业机器人 1600HP", en: "Crawler-Type Heavy-Duty Seabed Robot 1600HP" },
      "拖曳式海底重载作业机器人 1500HP": { zh: "拖曳式海底重载作业机器人 1500HP", en: "Towed Heavy-Duty Seabed Robot 1500HP" },
      "特种工作级深海机器人 600HP": { zh: "特种工作级深海机器人 600HP", en: "Special Work-Class Deep-Sea Robot 600HP" },
      "通用工作级深海机器人 250HP": { zh: "通用工作级深海机器人 250HP", en: "General Work-Class Deep-Sea ROV 250HP" },
      "轻型工作级深海机器人 150HP": { zh: "轻型工作级深海机器人 150HP", en: "Light Work-Class Deep-Sea ROV 150HP" },
      "观察级深海机器人 75HP": { zh: "观察级深海机器人 75HP", en: "Observation-Class Deep-Sea ROV 75HP" },
      "水下无人自主航行器 324CC": { zh: "水下无人自主航行器 324CC", en: "Autonomous Underwater Vehicle 324CC" },

      // 实体机器人编号与展示名称（来源：robot_fleet.yaml）
      "CRAWLER-1600-001": { zh: "CRAWLER-1600-001", en: "CRAWLER-1600-001" },
      "TOWED-1500-001": { zh: "TOWED-1500-001", en: "TOWED-1500-001" },
      "SPECIAL-600-001": { zh: "SPECIAL-600-001", en: "SPECIAL-600-001" },
      "WROV-250-001": { zh: "WROV-250-001", en: "WROV-250-001" },
      "LROV-150-001": { zh: "LROV-150-001", en: "LROV-150-001" },
      "LROV-150-002": { zh: "LROV-150-002", en: "LROV-150-002" },
      "OBSROV-75-001": { zh: "OBSROV-75-001", en: "OBSROV-75-001" },
      "AUV-324cc-001": { zh: "AUV-324cc-001", en: "AUV-324cc-001" },
      "履带式海底重载作业机器人1600HP-001": { zh: "履带式海底重载作业机器人1600HP-001", en: "Crawler-Type Heavy-Duty Seabed Robot 1600HP-001" },
      "拖曳式海底重载作业机器人1500HP-001": { zh: "拖曳式海底重载作业机器人1500HP-001", en: "Towed Heavy-Duty Seabed Robot 1500HP-001" },
      "特种工作级深海机器人600HP-001": { zh: "特种工作级深海机器人600HP-001", en: "Special Work-Class Deep-Sea Robot 600HP-001" },
      "通用工作级深海机器人250HP-001": { zh: "通用工作级深海机器人250HP-001", en: "General Work-Class Deep-Sea ROV 250HP-001" },
      "轻型工作级深海机器人150HP-001": { zh: "轻型工作级深海机器人150HP-001", en: "Light Work-Class Deep-Sea ROV 150HP-001" },
      "轻型工作级深海机器人150HP-002": { zh: "轻型工作级深海机器人150HP-002", en: "Light Work-Class Deep-Sea ROV 150HP-002" },
      "观察级深海机器人75HP-001": { zh: "观察级深海机器人75HP-001", en: "Observation-Class Deep-Sea ROV 75HP-001" },
      "水下无人自主航行器-324cc-001": { zh: "水下无人自主航行器-324cc-001", en: "Autonomous Underwater Vehicle 324CC-001" },

      // 支持船（来源：assets.yaml）
      "海洋石油681": { zh: "海洋石油681", en: "Haiyang Shiyou 681" },
      "海洋石油286": { zh: "海洋石油286", en: "Haiyang Shiyou 286" },
      "海洋石油708": { zh: "海洋石油708", en: "Haiyang Shiyou 708" },
      "DSV-Oceanic": { zh: "DSV-Oceanic", en: "DSV-Oceanic" },

      // 合法任务载荷（来源：assets.yaml）
      "高清水下摄像机": { zh: "高清水下摄像机", en: "HD Underwater Camera" },
      "LED水下照明灯": { zh: "LED水下照明灯", en: "LED Underwater Light" },
      "激光标尺": { zh: "激光标尺", en: "Laser Scale" },
      "前视声呐": { zh: "前视声呐", en: "Forward-Looking Sonar" },
      "INS惯性导航系统": { zh: "INS惯性导航系统", en: "INS Inertial Navigation System" },
      "DVL多普勒测速仪": { zh: "DVL多普勒测速仪", en: "DVL Doppler Velocity Log" },
      "USBL定位设备": { zh: "USBL定位设备", en: "USBL Positioning Equipment" },
      "深度传感器": { zh: "深度传感器", en: "Depth Sensor" },
      "高压水射流喷冲埋设模块": { zh: "高压水射流喷冲埋设模块", en: "High-Pressure Water-Jet Burial Module" },
      "机械切割开沟模块（可选）": { zh: "机械切割开沟模块（可选）", en: "Mechanical Cutting and Trenching Module (Optional)" },
      "海缆压埋/保持装置": { zh: "海缆压埋/保持装置", en: "Subsea Cable Burial/Hold-Down Device" },
      "埋深控制装置": { zh: "埋深控制装置", en: "Burial Depth Control Device" },
      "TSS管缆跟踪传感器": { zh: "TSS管缆跟踪传感器", en: "TSS Cable/Pipeline Tracking Sensor" },
      "激光标尺（可选）": { zh: "激光标尺（可选）", en: "Laser Scale (Optional)" },
      "成像声呐": { zh: "成像声呐", en: "Imaging Sonar" },
      "多波束声呐（可选）": { zh: "多波束声呐（可选）", en: "Multibeam Sonar (Optional)" },
      "水下定位信标（可选）": { zh: "水下定位信标（可选）", en: "Underwater Positioning Beacon (Optional)" },
      "声学应答器（可选）": { zh: "声学应答器（可选）", en: "Acoustic Transponder (Optional)" },
      "海床地质探测设备（可选）": { zh: "海床地质探测设备（可选）", en: "Seabed Geological Survey Equipment (Optional)" },
      "腐蚀检测设备（可选）": { zh: "腐蚀检测设备（可选）", en: "Corrosion Inspection Equipment (Optional)" },
      "温度/压力传感器模块（可选）": { zh: "温度/压力传感器模块（可选）", en: "Temperature/Pressure Sensor Module (Optional)" },
      "多功能液压机械臂": { zh: "多功能液压机械臂", en: "Multifunctional Hydraulic Manipulator" },
      "电液机械臂": { zh: "电液机械臂", en: "Electro-Hydraulic Manipulator" },
      "双目视觉模块（可选）": { zh: "双目视觉模块（可选）", en: "Stereo Vision Module (Optional)" },
      "LED照明系统": { zh: "LED照明系统", en: "LED Lighting System" },
      "三维视觉系统（可选）": { zh: "三维视觉系统（可选）", en: "3D Vision System (Optional)" },
      "成像声呐（可选）": { zh: "成像声呐（可选）", en: "Imaging Sonar (Optional)" },
      "USBL超短基线定位系统": { zh: "USBL超短基线定位系统", en: "USBL Positioning System" },
      "高度计": { zh: "高度计", en: "Altimeter" },
      "泄漏检测传感器（可选）": { zh: "泄漏检测传感器（可选）", en: "Leak Detection Sensor (Optional)" },

      // 标准油田名称（来源：oilfield.yaml）
      "流花11-1油田": { zh: "流花11-1油田", en: "Liuhua 11-1 Oilfield" },
      "陵水17-2油田": { zh: "陵水17-2油田", en: "Lingshui 17-2 Oilfield" },
      "蓬莱19-3油田": { zh: "蓬莱19-3油田", en: "Penglai 19-3 Oilfield" },
      "春晓26-1油田": { zh: "春晓26-1油田", en: "Chunxiao 26-1 Oilfield" }
    };

    const languageSelect = document.getElementById('langSelect');
    languageSelect.value = currentLang;
    languageSelect.addEventListener('change', (event) => languagePreference.set(event.target.value));
    languagePreference.subscribe(lang => {
      currentLang = lang;
      languageSelect.value = lang;
      updateLanguage();
    });

    function updateLanguage() {
      workspace.setLanguage(currentLang);
      document.getElementById('ui-title').innerText = I18N[currentLang].title;
      document.getElementById('ui-subtitle').innerText = I18N[currentLang].subtitle;
      document.getElementById('title-simtime').innerText = I18N[currentLang].simtime;
      document.getElementById('setTimeBtn').innerText = I18N[currentLang].setBtn;
      document.getElementById('hint-simtime').innerText = I18N[currentLang].simtimeHint;
      document.getElementById('title-curtask').innerText = I18N[currentLang].curtask;
      const statusTitleEl = document.getElementById('title-status');
      if (statusTitleEl) statusTitleEl.innerText = I18N[currentLang].statusTitle;
      const constraintTitleEl = document.getElementById('title-constraints');
      if (constraintTitleEl) constraintTitleEl.innerText = I18N[currentLang].constraintTitle;
      document.getElementById('title-collected').innerText = I18N[currentLang].collected;
      document.getElementById('title-missing').innerText = I18N[currentLang].missing;
      document.getElementById('title-finaljson').innerText = I18N[currentLang].finaljson;
      document.getElementById('title-history').innerText = I18N[currentLang].history;
      document.getElementById('historyReturn').textContent = currentLang === 'zh' ? '返回原会话' : 'Return to previous session';
      document.getElementById('historyBtn').innerText = I18N[currentLang].historyBtn;
      document.getElementById('resetBtn').innerText = I18N[currentLang].resetBtn;
      document.getElementById('historyBtn').setAttribute('aria-label', I18N[currentLang].historyBtn);
      document.getElementById('resetBtn').setAttribute('aria-label', I18N[currentLang].resetBtn);

      document.getElementById('messageInput').placeholder = I18N[currentLang].inputPlaceholder;
      voiceBtn.textContent = I18N[currentLang][isRecording ? 'voiceStop' : 'voiceBtn'];
      voiceBtn.setAttribute('aria-label', voiceBtn.textContent);
      document.getElementById('sendBtn').innerText = I18N[currentLang].sendBtn;
      document.getElementById('sendBtn').setAttribute('aria-label', I18N[currentLang].sendBtn);



      if (lastResponseData) {
        updateSidebar(lastResponseData, 'render');
      } else {
        document.getElementById('collectedFields').innerHTML = I18N[currentLang].none;
      }

      // 1. 优先实时跟进更新欢迎消息 (直接加载 I18N[currentLang].welcomeMsg，不调用 /api/translate 翻译)
      const welcomeMsgDiv = document.querySelector('.message[data-message-kind="welcome"]');
      if (welcomeMsgDiv) {
        const welcomeContent = I18N[currentLang].welcomeMsg;
        welcomeMsgDiv.setAttribute('data-original', welcomeContent);
        workspace.renderWelcome(currentLang, renderMessageContent(welcomeContent, 'bot'));
      }

      // 2. 普通对话消息翻译循环（跳过 welcome 类型的消息）
      document.querySelectorAll('.message').forEach(msgDiv => {
        if (msgDiv.dataset.messageKind === 'archive') {
          renderArchive(msgDiv);
          return;
        }
        if (msgDiv.dataset.messageKind === 'welcome') {
          return;
        }
        const originalText = msgDiv.getAttribute('data-original');
        const btn = msgDiv.querySelector('.msg-translate-bar');
        const bubble = msgDiv.querySelector('.bubble');
        if (originalText && btn && bubble) {
          const hasZh = hasChinese(originalText);
          if (currentLang === 'en' && hasZh) {
            autoTranslateMessage(msgDiv);
          } else {
            pendingTranslations.delete(msgDiv);
            bubble.innerHTML = renderMessageContent(originalText, msgDiv.getAttribute('data-role'));
            btn.innerText = I18N[currentLang].transTranslate;
            btn.setAttribute('data-translated', 'false');
          }
        }
      });
    }

    function hasChinese(text) {
      return /[\u3400-\u4dbf\u4e00-\u9fff]/.test(text);
    }

    /**
     * 校验翻译结果是否为脏数据，与后端 _is_dirty_translation 逻辑保持一致。
     */
    function isDirtyTranslation(targetLang, translated) {
      if (typeof translated !== 'string') return true;
      const t = translated.trim();
      if (!t || t.startsWith('{') || t.startsWith('[') || /\{\s*"[^"\n]+"\s*:/.test(t)) return true;
      if (targetLang === 'English' && hasChinese(t)) return true;
      return false;
    }

    /**
     * 公共翻译函数：带超时、重试、脏数据校验。
     * @param {string} text - 原文
     * @param {string} targetLang - 目标语言
     * @param {number} [retries=1] - 剩余重试次数
     * @returns {Promise<{translated: string, warning: string|null}>}
     */
    async function fetchTranslation(text, targetLang, retries = 1) {
      const TIMEOUT_MS = 30000; // 30s 超时
      const controller = new AbortController();
      const timerId = setTimeout(() => controller.abort(), TIMEOUT_MS);

      try {
        const res = await fetch(API_BASE + '/api/translate', {
          method: 'POST',
          headers: { ...adminHeaders, 'Content-Type': 'application/json' },
          body: JSON.stringify({ text, target_lang: targetLang }),
          signal: controller.signal
        });
        clearTimeout(timerId);

        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();

        if (data.code === 200 && data.translated_text) {
          // 后端 quality_warning 或前端脏数据校验
          if (data.quality_warning || isDirtyTranslation(targetLang, data.translated_text)) {
            return { translated: text, warning: 'low_quality' };
          }
          return { translated: data.translated_text, warning: null };
        }
        throw new Error(data.msg || 'empty translated_text');
      } catch (err) {
        clearTimeout(timerId);
        if (retries > 0) {
          // 自动重试一次
          await new Promise(r => setTimeout(r, 1500));
          return fetchTranslation(text, targetLang, retries - 1);
        }
        throw err;
      }
    }

    function showTranslation(msgDiv, btn, bubble, translated, warning) {
      bubble.innerHTML = renderMessageContent(translated, msgDiv.getAttribute('data-role'));
      if (warning) {
        msgDiv.removeAttribute('data-translation-cache');
        btn.innerText = I18N[currentLang].transFallback;
        btn.setAttribute('data-translated', 'warn');
      } else {
        msgDiv.setAttribute('data-translation-cache', translated);
        btn.innerText = I18N[currentLang].transOriginal;
        btn.setAttribute('data-translated', 'true');
      }
    }

    async function requestTranslation(msgDiv, btn, targetLang) {
      // 手动点击和语言切换共用一次请求。恢复原文后，旧请求无权再更新该消息。
      if (pendingTranslations.has(msgDiv)) return null;
      const pending = fetchTranslation(msgDiv.getAttribute('data-original'), targetLang);
      pendingTranslations.set(msgDiv, pending);
      btn.innerText = I18N[currentLang].transTranslating;
      try {
        const result = await pending;
        return pendingTranslations.get(msgDiv) === pending ? result : null;
      } catch (err) {
        if (pendingTranslations.get(msgDiv) === pending) {
          btn.innerText = err.name === 'AbortError'
            ? I18N[currentLang].transNetError
            : I18N[currentLang].transFailed;
        }
        return null;
      } finally {
        if (pendingTranslations.get(msgDiv) === pending) pendingTranslations.delete(msgDiv);
      }
    }

    async function autoTranslateMessage(msgDiv) {
      const originalText = msgDiv.getAttribute('data-original');
      const btn = msgDiv.querySelector('.msg-translate-bar');
      const bubble = msgDiv.querySelector('.bubble');
      if (!originalText || !btn || !bubble) return;

      const result = await requestTranslation(msgDiv, btn, 'English');
      if (!result || currentLang !== 'en') return;
      const { translated, warning } = result;
      showTranslation(msgDiv, btn, bubble, translated, warning);
    }

    async function toggleMessageTranslation(btn) {
      const wrapper = btn.closest('.bubble-wrapper');
      const bubble = wrapper.querySelector('.bubble');
      const messageDiv = btn.closest('.message');
      const originalText = messageDiv.getAttribute('data-original');
      const isTranslated = btn.getAttribute('data-translated');

      if (isTranslated === 'true') {
        // 显示原文
        pendingTranslations.delete(messageDiv);
        bubble.innerHTML = renderMessageContent(originalText, messageDiv.getAttribute('data-role'));
        btn.innerText = I18N[currentLang].transTranslate;
        btn.setAttribute('data-translated', 'false');
      } else {
        const targetLang = hasChinese(originalText) ? 'English' : 'Chinese';
        const result = await requestTranslation(messageDiv, btn, targetLang);
        if (!result) return;
        const { translated, warning } = result;
        showTranslation(messageDiv, btn, bubble, translated, warning);
      }
    }

    function escapeHtml(str) {
      if (window.SEAgentMarkdown && typeof window.SEAgentMarkdown.escapeHtml === 'function') {
        return window.SEAgentMarkdown.escapeHtml(str);
      }
      if (typeof str !== 'string') str = String(str);
      return str.replace(/[&<>"']/g, function (m) {
        if (m === '&') return '&amp;';
        if (m === '<') return '&lt;';
        if (m === '>') return '&gt;';
        if (m === '"') return '&quot;';
        if (m === "'") return '&#39;';
        return m;
      });
    }

    function renderMessageContent(content, role) {
      if (window.SEAgentMarkdown && typeof window.SEAgentMarkdown.render === 'function') {
        return window.SEAgentMarkdown.render(content, role);
      }
      return escapeHtml(content).replace(/\r\n?|\n/g, '<br>');
    }

    function getFieldLabel(key) {
      if (FIELDS[key]) {
        return FIELDS[key][currentLang];
      }
      return key;
    }

    function translateValue(key, val) {
      if (val === null || val === undefined) return currentLang === 'zh' ? '暂无' : 'None';

      if (Array.isArray(val)) {
        return val.map(item => translateValue(key, item)).join(currentLang === 'zh' ? ' / ' : ' / ');
      }

      if (typeof val === 'object') {
        const coordFmt = parseAndFormatCoord(val);
        if (coordFmt) return coordFmt;
        return JSON.stringify(val);
      }

      const valStr = String(val);
      if (VALUES[valStr]) {
        return VALUES[valStr][currentLang];
      }
      return valStr;
    }

    // Sleek vector bot/user visors
    const botAvatarSvg = `
  <svg class="bot-avatar-svg" viewBox="0 0 24 24" width="22" height="22">
    <rect x="4" y="6" width="16" height="12" rx="3" stroke="currentColor" stroke-width="1.8" fill="none" />
    <path d="M2 10h2M20 10h2M9 16l3 2 3-2" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" />
    <rect x="7" y="9" width="10" height="2" rx="1" fill="currentColor" class="visor-glow" />
  </svg>`;
    const userAvatarSvg = `
  <svg class="user-avatar-svg" viewBox="0 0 24 24" width="22" height="22">
    <circle cx="12" cy="8" r="4" stroke="currentColor" stroke-width="1.8" fill="none" />
    <path d="M4 20c0-4 4-5 8-5s8 1 8 5" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" />
  </svg>`;

    // Keep structured archive receipts out of model translation. The timestamp
    // is already in Beijing time. Preserve the original JSON, including on replay.
    function renderArchive(div) {
      const original = div.dataset.original;
      const split = original.indexOf('\n');
      const json = original.slice(split + 1);
      const zh = currentLang === 'zh';
      const bubble = div.querySelector('.bubble');
      bubble.textContent = zh ? div.dataset.archiveZh : div.dataset.archiveEn;
      const details = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = zh ? '查看归档内容' : 'View archived data';
      const pre = document.createElement('pre');
      pre.textContent = json;
      details.append(summary, pre);
      bubble.append(details);
      div.dataset.messageKind = 'archive';
    }

    function addMessage(role, content, options = {}) {
      const follow = role === 'user' || workspace.isNearBottom();
      if (role === 'user') {
        window.renderWorksheetChoices(messageContainer, null, currentLang);
        workspace.onUserMessage();
      }
      const div = document.createElement('div');
      const displayRole = role === 'assistant' ? 'bot' : role;
      div.className = `message ${displayRole}`;
      if (options.kind) {
        div.dataset.messageKind = options.kind;
      }
      const isBot = (role === 'bot' || role === 'assistant');
      const avatarHtml = isBot ? `<div class="avatar">${botAvatarSvg}</div>` : `<div class="avatar">${userAvatarSvg}</div>`;

      div.setAttribute('data-original', content);
      div.setAttribute('data-role', role);

      const titles = isBot && options.archiveTitles;
      const renderedContent = titles ? '' : renderMessageContent(content, role);

      let translateBtn = '';
      if (!titles && content.trim() && options.kind !== 'welcome' && options.kind !== 'system') {
        translateBtn = `<div class="msg-translate-bar" data-action="translate-message">${I18N[currentLang].transTranslate}</div>`;
      }

      div.innerHTML = avatarHtml + `<div class="bubble-wrapper" style="display:flex; flex-direction:column; align-items: ${role === 'user' ? 'flex-end' : 'flex-start'};"><div class="bubble">${renderedContent}</div>${translateBtn}</div>`;
      if (titles) {
        div.dataset.archiveZh = titles.zh;
        div.dataset.archiveEn = titles.en;
        renderArchive(div);
      }
      messageContainer.appendChild(div);
      workspace.followLatest(follow);
      if (titles) return;

      if (options.kind !== 'welcome' && options.kind !== 'system' && currentLang === 'en' && hasChinese(content)) {
        autoTranslateMessage(div);
      }

      return div;
    }

    function addWelcomeMessage() {
      addMessage('bot', I18N[currentLang].welcomeMsg, { kind: 'welcome' });
      workspace.renderWelcome(currentLang);
    }

    function isReloadNotificationText(text) {
      const content = String(text || '');
      return content.includes('检测到文件更新') ||
             content.includes('热重载成功') ||
             content.includes('热重载失败') ||
             content.includes('File update detected') ||
             content.includes('hot reload succeeded') ||
             content.includes('hot reload failed');
    }

    function removeReloadNotificationBubbles() {
      if (!messageContainer) return;
      const messages = Array.from(messageContainer.querySelectorAll('.message'));
      messages.forEach(msgDiv => {
        const original = msgDiv.getAttribute('data-original') || msgDiv.textContent || '';
        if (isReloadNotificationText(original)) {
          msgDiv.remove();
        }
      });
    }

    async function refreshSessionStateAfterReload() {
      if (!sessionId) return;
      const sid = sessionId, generation = sessionGeneration, sequence = currentRequestSeq;
      try {
        const res = await fetch(API_BASE + '/api/session/state?session_id=' + encodeURIComponent(sid) + '&refresh_constraints=1',
          { cache: 'no-store', signal: AbortSignal.timeout(5000) });
        const data = await res.json();
        if (generation !== sessionGeneration || sequence !== currentRequestSeq || sid !== sessionId) return;
        if (data.ok && data.exists && data.session_id === sid && data.ui_state) {
          updateSidebar(data);
        }
      } catch (err) {
        console.warn('Reload session state refresh failed', err);
      }
    }

    async function pollReloadEvents() {
      if (isReloadPollInFlight) return;
      isReloadPollInFlight = true;
      try {
        removeReloadNotificationBubbles();
        const res = await fetch(API_BASE + '/api/dev/reload-events?after=' + encodeURIComponent(lastReloadEventId));
        const data = await res.json();
        if (!res.ok || !data.ok || !Array.isArray(data.events)) return;

        const events = data.events
          .slice()
          .sort((a, b) => Number(a.event_id || 0) - Number(b.event_id || 0));
        for (const event of events) {
          const eventId = Number(event.event_id || 0);
          if (eventId <= lastReloadEventId) continue;
          lastReloadEventId = eventId;
          if (event.ok) {
            await refreshSessionStateAfterReload();
          }
        }
        removeReloadNotificationBubbles();
      } catch (err) {
        console.warn('Reload event polling failed', err);
      } finally {
        isReloadPollInFlight = false;
      }
    }

    function startReloadEventPolling() {
      if (reloadPollTimer) clearInterval(reloadPollTimer);
      pollReloadEvents();
      reloadPollTimer = setInterval(pollReloadEvents, 2000);
    }



    // inline warning SVG for missing fields
    const svgWarning = `
  <svg class="tech-icon warning" aria-hidden="true" viewBox="0 0 24 24">
    <path d="M12 2l8.66 5v10L12 22l-8.66-5V7z" />
    <path d="M12 8v5M12 16h.01" stroke-width="2" />
  </svg>`;

    /**
     * applyInteractionState - 集中控制所有可交互元素的状态。
     * Issue #31: 前端不再自行从 missing.length 或本地变量推断按钮状态。
     * @param {Object} actions  - ui_state.actions
     * @param {boolean} readOnly - ui_state.read_only
     */
    function applyInteractionState(actions, readOnly) {
      currentActions = actions || { can_send: true };
      window.currentActions = currentActions;
      window.applyInteractionState = applyInteractionState;
      currentReadOnly = !!readOnly;
      // read_only 约束任务编辑，不等于关闭整个对话。终态仍可继续查询和讨论。
      // Archive reconciliation locks all task actions. The server can still
      // answer a standalone catalogue question without touching the order.
      const catalogueOnly = currentReadOnly && lastResponseData?.ui_state?.workflow_phase === 'archive_review';
      const canSend = (!!currentActions.can_send || catalogueOnly) && !isSending && !restoringSession && !trialEnded;
      messageInput.disabled = !canSend && !restoringSession;
      sendBtn.disabled = !canSend;
      voiceBtn.disabled = !voiceEnabled || !canSend || !trialAsrAvailable || Boolean(asrAbortController);
      voiceBtn.title = !voiceEnabled || trialAsrAvailable ? '' : I18N[currentLang].trialVoiceUnavailable;
      isDone = !currentActions.can_send && !catalogueOnly;
      const actionsForDisplay = publicationUncertain ? { ...currentActions, can_publish: false } : currentActions;
      workspace.setInteractionState({ isSending, canSend, actions: actionsForDisplay, readOnly: currentReadOnly });
    }

    function cancelActiveRequest() {
      currentRequestSeq += 1;
      if (currentAbortController) {
        try { currentAbortController.abort(); } catch (e) {}
      }
      currentAbortController = null;
      isSending = false;
      applyInteractionState(currentActions, currentReadOnly);
    }


    /**
     * formatCoordDisplay - 将 {lat, lon} 数值转为用户友好的中英文经纬度字符串。
     * 例如：北纬 19.8 度，东经 113.5 度
     */
    function formatCoordDisplay(lat, lon) {
      const latNum = parseFloat(lat);
      const lonNum = parseFloat(lon);
      if (isNaN(latNum) || isNaN(lonNum)) return `${lat}, ${lon}`;
      if (currentLang === 'zh') {
        const latDir = latNum >= 0 ? '北纬' : '南纬';
        const lonDir = lonNum >= 0 ? '东经' : '西经';
        return `${latDir} ${Math.abs(latNum)} 度，${lonDir} ${Math.abs(lonNum)} 度`;
      } else {
        const latDir = latNum >= 0 ? 'N' : 'S';
        const lonDir = lonNum >= 0 ? 'E' : 'W';
        return `${Math.abs(latNum)}°${latDir}, ${Math.abs(lonNum)}°${lonDir}`;
      }
    }

    function parseAndFormatCoord(val) {
      if (val === null || val === undefined) return null;
      if (typeof val === 'string') {
        const str = val.trim();
        if ((str.includes('北纬') || str.includes('南纬')) && (str.includes('东经') || str.includes('西经'))) {
          return str;
        }
        if (str.startsWith('{') && str.endsWith('}')) {
          try { val = JSON.parse(str); } catch (e) {}
        }
      }
      if (typeof val === 'object' && val !== null) {
        const lat = val.lat !== undefined ? val.lat : val.latitude;
        const lon = val.lon !== undefined ? val.lon : val.longitude;
        if (lat !== undefined && lon !== undefined) {
          return formatCoordDisplay(lat, lon);
        }
      }
      return null;
    }

    /**
     * updateSidebar - 渲染任务字段面板。
     * Issue #31: 优先使用 data.ui_state（新路径），降级到旧 collected/missing 字段（compat 路径）。
     */
    function updateSidebar(data, origin = 'snapshot') {
      window.updateSidebar = updateSidebar;
      lastResponseData = data;
      replacementVersion = null;
      publicationUncertain = false;
      trialSession?.then(module => module.showPlannedStart(data.planned_start_at, currentLang));

      const uiState = data.ui_state;
      if (origin !== 'render' && (data.archive_review_id || data.history_pending)) {
        showStorageNotice(data);
      }

      // ── 任务类型和 ID ──────────────────────────────────────────────
      let taskTypeDisplay = '未识别';
      let displayedTaskId = '';
      let isEmergency = false;
      let isEmergencyIntervention = false;
      let taskIdIsPreview = false;

      if (uiState) {
        const ttk = uiState.task_type_key;
        const taskTypeSlot = Array.isArray(uiState.slots) ? uiState.slots.find(slot => slot.key === 'task_type') : null;
        const taskTypeValue = taskTypeSlot && taskTypeSlot.status !== 'missing' ? (taskTypeSlot.candidate_value ?? taskTypeSlot.value) : null;
        if (taskTypeValue) taskTypeDisplay = String(taskTypeValue);
        else if (ttk) taskTypeDisplay = String(ttk);
        if (uiState.task_id) {
          displayedTaskId = uiState.task_id;
        } else if (uiState.task_id_preview) {
          displayedTaskId = uiState.task_id_preview;
          taskIdIsPreview = true;
        }
        isEmergency = uiState.mode === 'emergency';
        isEmergencyIntervention = uiState.dialogue_mode === 'emergency_intervention';
      } else {
        const collected = data.collected || {};
        if (collected.task_type) {
          taskTypeDisplay = collected.task_type;
        } else if (data.task_type === 'tree_valve_operation') {
          taskTypeDisplay = '采油树控制面板插拔';
        } else if (data.task_type === 'pipeline_inspection') {
          taskTypeDisplay = '管缆巡检';
        } else if (data.task_type) {
          taskTypeDisplay = data.task_type;
        }
        const officialTaskId = (data.collected && data.collected.task_id) ? data.collected.task_id : (data.task_id || '');
        const previewTaskId = officialTaskId ? '' : (data.task_id_preview || '');
        const taskIdStr = officialTaskId || previewTaskId;
        displayedTaskId = taskIdStr;
        taskIdIsPreview = !!previewTaskId;
        isEmergency = !!data.emergency;
      }

      const localizedTaskType = uiState ? String(taskTypeDisplay) : translateValue('task_type', taskTypeDisplay);
      const taskIdPrefix = taskIdIsPreview ? (currentLang === 'zh' ? '预计 ' : 'Estimated ') : '';
      const taskInfo = document.getElementById('taskInfo');
      taskInfo.replaceChildren();
      const typeElement = document.createElement('strong');
      typeElement.textContent = localizedTaskType;
      taskInfo.appendChild(typeElement);
      if (displayedTaskId) {
        const taskIdElement = document.createElement('span');
        taskIdElement.className = 'badge task-id';
        taskIdElement.style.cssText = 'background: rgba(0, 240, 255, 0.15); border: 1px solid rgba(0, 240, 255, 0.4); color: var(--accent-color, #00f0ff); margin-left: 6px; font-family: monospace; font-size: 0.85em; padding: 2px 6px; border-radius: 4px;';
        taskIdElement.textContent = `${taskIdPrefix}${displayedTaskId}`;
        taskInfo.appendChild(taskIdElement);
      }
      if (isEmergency || isEmergencyIntervention) {
        const emergencyElement = document.createElement('span');
        emergencyElement.className = 'badge emergency';
        emergencyElement.textContent = isEmergencyIntervention
          ? I18N[currentLang].emergencyInterventionBadge : I18N[currentLang].emergencyBadge;
        taskInfo.appendChild(emergencyElement);
      }

      const statusDiv = document.getElementById('phaseWarnings');
      const constraintDiv = document.getElementById('constraintWarnings');
      const collectedDiv = document.getElementById('collectedFields');
      const missingDiv = document.getElementById('missingFields');

      function formatUiStateValue(slot, customVal = undefined) {
        const val = customVal !== undefined ? customVal : slot.value;
        const key = slot ? (slot.key || '') : '';

        const coordFmt = parseAndFormatCoord(val);
        if (coordFmt) return coordFmt;

        if (slot && slot.display_value !== undefined && slot.display_value !== null && customVal === undefined) {
          const dispStr = String(slot.display_value);
          const dispCoordFmt = parseAndFormatCoord(dispStr);
          if (dispCoordFmt) return dispCoordFmt;
          return dispStr;
        }

        if (val === null || val === undefined) {
          return currentLang === 'zh' ? '暂无' : 'None';
        }
        if (typeof val === 'boolean') {
          return val ? (currentLang === 'zh' ? '是' : 'True') : (currentLang === 'zh' ? '否' : 'False');
        }
        if (typeof val === 'number') {
          if (key === 'water_depth' || key.includes('depth')) {
            return `${val} ${currentLang === 'zh' ? '米' : 'm'}`;
          }
          return String(val);
        }
        if (typeof val === 'string') {
          const str = val.trim();
          const strCoord = parseAndFormatCoord(str);
          if (strCoord) return strCoord;
          if ((key === 'water_depth' || key.includes('depth')) && !isNaN(parseFloat(str)) && !str.includes('米') && !str.includes('m')) {
            return `${parseFloat(str)} ${currentLang === 'zh' ? '米' : 'm'}`;
          }
          return str;
        }
        if (Array.isArray(val)) {
          return val.map(v => {
            const c = parseAndFormatCoord(v);
            if (c) return c;
            return (v !== null && typeof v === 'object') ? JSON.stringify(v) : String(v);
          }).join(currentLang === 'zh' ? '、' : ' / ');
        }
        if (typeof val === 'object') {
          try {
            return JSON.stringify(val);
          } catch (e) {
            return String(val);
          }
        }
        return String(val);
      }

      function getSlotLabel(slot) {
        const labelObj = slot.label || {};
        return (typeof labelObj === 'string') ? labelObj : (labelObj[currentLang] || labelObj.zh || slot.key);
      }

      function renderStandardSlot(slot) {
        const statusClass = slot.status === 'valid' ? 'valid' : (slot.status === 'invalid' ? 'invalid' : 'candidate');
        const statusIcon = slot.status === 'valid' ? '✅' : (slot.status === 'invalid' ? '❌' : '⏳');
        const label = getSlotLabel(slot);

        const row = document.createElement('div');
        row.className = `field-row ${statusClass}`;
        row.dataset.slotKey = slot.key;

        const labelSpan = document.createElement('span');
        labelSpan.className = 'field-label';
        labelSpan.textContent = `${statusIcon} ${label}`;
        row.appendChild(labelSpan);

        const valueSpan = document.createElement('span');
        valueSpan.className = 'field-value';

        const displayVal = slot.status === 'candidate'
          ? (slot.candidate_value !== null && slot.candidate_value !== undefined ? slot.candidate_value : slot.value)
          : (slot.status === 'invalid' ? (slot.raw_value ?? slot.candidate_value ?? slot.value) : slot.value);

        if (Array.isArray(displayVal)) {
          const ul = document.createElement('ul');
          for (const item of displayVal) {
            const li = document.createElement('li');
            li.textContent = formatUiStateValue(slot, item);
            ul.appendChild(li);
          }
          valueSpan.appendChild(ul);
        } else {
          // A verified legacy selector can store a registry ID while displaying its catalog name.
          const verifiedDevice = slot.status === 'valid' &&
            (slot.key === 'equipment_class' || slot.key === 'equipment_family' || slot.key === 'equipment_type' || slot.key === 'equipment_name');
          valueSpan.textContent = verifiedDevice ? formatUiStateValue(slot) : formatUiStateValue(slot, displayVal);
        }
        row.appendChild(valueSpan);
        if (slot.basis) {
          const note = document.createElement('p');
          note.id = 'worksheet-basis-' + slot.key;
          note.className = 'field-basis';
          note.textContent = slot.basis[currentLang];
          note.hidden = true;

          const toggle = document.createElement('button');
          toggle.type = 'button';
          toggle.className = 'field-basis-toggle';
          toggle.textContent = currentLang === 'en' ? 'Why this value?' : '填写依据';
          toggle.setAttribute('aria-controls', note.id);
          toggle.setAttribute('aria-expanded', 'false');
          toggle.addEventListener('click', () => {
            note.hidden = !note.hidden;
            toggle.setAttribute('aria-expanded', String(!note.hidden));
          });
          row.append(toggle, note);
        }

        if (slot.validation_error) {
          const errEl = document.createElement('div');
          errEl.className = 'field-error';
          errEl.style.cssText = 'color: var(--error-color, #ff4d4d); font-size: 0.8em; margin-top: 2px;';
          errEl.textContent = slot.validation_error;
          row.appendChild(errEl);
        }
        return row;
      }

      function renderConflictSlot(slot) {
        const label = getSlotLabel(slot);
        const row = document.createElement('div');
        row.className = 'field-row conflict';
        row.dataset.slotKey = slot.key;

        const labelSpan = document.createElement('span');
        labelSpan.className = 'field-label';
        labelSpan.textContent = `⚔️ ${label}`;
        row.appendChild(labelSpan);

        const detailDiv = document.createElement('div');
        detailDiv.className = 'field-conflict-detail';
        detailDiv.style.cssText = 'font-size: 0.85em; margin-top: 4px;';

        const currValP = document.createElement('div');
        currValP.style.cssText = 'color: var(--text-color, #e0e0e0);';
        currValP.textContent = `${currentLang === 'zh' ? '当前有效值: ' : 'Current Value: '}${formatUiStateValue(slot, slot.value)}`;
        detailDiv.appendChild(currValP);

        const candValP = document.createElement('div');
        candValP.style.cssText = 'color: var(--warning-color, #ffaa00); font-weight: 500;';
        candValP.textContent = `${currentLang === 'zh' ? '冲突候选值: ' : 'Conflict Candidate: '}${formatUiStateValue(slot, slot.candidate_value)}`;
        detailDiv.appendChild(candValP);

        if (slot.validation_error) {
          const errEl = document.createElement('div');
          errEl.className = 'field-error';
          errEl.style.cssText = 'color: var(--error-color, #ff4d4d); margin-top: 2px;';
          errEl.textContent = slot.validation_error;
          detailDiv.appendChild(errEl);
        }

        row.appendChild(detailDiv);
        return row;
      }

      function renderUnresolvedSlot(slot) {
        const label = getSlotLabel(slot);
        const row = document.createElement('div');
        row.className = 'field-row unresolved';
        row.dataset.slotKey = slot.key;

        const labelSpan = document.createElement('span');
        labelSpan.className = 'field-label';
        labelSpan.textContent = `❓ ${label}`;
        row.appendChild(labelSpan);

        const detailDiv = document.createElement('div');
        detailDiv.className = 'field-unresolved-detail';
        detailDiv.style.cssText = 'font-size: 0.85em; margin-top: 4px;';

        const rawP = document.createElement('div');
        rawP.textContent = `${currentLang === 'zh' ? '原始输入: ' : 'Raw Input: '}${slot.raw_value ?? (currentLang === 'zh' ? '暂无' : 'None')}`;
        detailDiv.appendChild(rawP);

        if (slot.candidate_value !== null && slot.candidate_value !== undefined) {
          const candP = document.createElement('div');
          candP.textContent = `${currentLang === 'zh' ? '候选解析: ' : 'Candidate: '}${formatUiStateValue(slot, slot.candidate_value)}`;
          detailDiv.appendChild(candP);
        }

        if (slot.allowed_values && slot.allowed_values.length > 0) {
          const allowedP = document.createElement('div');
          allowedP.style.cssText = 'opacity: 0.8;';
          const allowedStr = Array.isArray(slot.allowed_values) ? slot.allowed_values.join(', ') : String(slot.allowed_values);
          allowedP.textContent = `${currentLang === 'zh' ? '可选范围: ' : 'Allowed: '}${allowedStr}`;
          detailDiv.appendChild(allowedP);
        }

        const hintP = document.createElement('div');
        hintP.style.cssText = 'color: var(--warning-color, #ffaa00); margin-top: 2px;';
        hintP.textContent = currentLang === 'zh' ? '⚠️ 存在歧义，请做出明确选择' : '⚠️ Ambiguity detected, please specify choice';
        detailDiv.appendChild(hintP);

        row.appendChild(detailDiv);
        return row;
      }

      if (uiState) {
        // ── 新路径：按 6 个互斥集合渲染字段面板 ───────────────────────
        const slots = Array.isArray(uiState.slots) ? uiState.slots : [];
        const validSlots = slots.filter(s => s.status === 'valid');
        const candidateSlots = slots.filter(s => s.status === 'candidate');
        const invalidSlots = slots.filter(s => s.status === 'invalid');
        const conflictSlots = slots.filter(s => s.status === 'conflict');
        const unresolvedSlots = slots.filter(s => s.status === 'unresolved');
        const missingSlots = slots.filter(s => s.status === 'missing');

        collectedDiv.innerHTML = '';
        if (validSlots.length === 0 && candidateSlots.length === 0 && invalidSlots.length === 0 && conflictSlots.length === 0 && unresolvedSlots.length === 0) {
          collectedDiv.innerHTML = I18N[currentLang].none;
        } else {
          for (const slot of validSlots) {
            collectedDiv.appendChild(renderStandardSlot(slot));
          }
          for (const slot of candidateSlots) {
            collectedDiv.appendChild(renderStandardSlot(slot));
          }
          for (const slot of invalidSlots) {
            collectedDiv.appendChild(renderStandardSlot(slot));
          }
          for (const slot of conflictSlots) {
            collectedDiv.appendChild(renderConflictSlot(slot));
          }
          for (const slot of unresolvedSlots) {
            collectedDiv.appendChild(renderUnresolvedSlot(slot));
          }
        }

        const payloadSlot = slots.find(s => s.key === 'payload');
        const onboard = Object.values(payloadSlot?.onboard_payload_groups || {}).flat().filter(Boolean);
        if (onboard.length) {
          const row = document.createElement('div');
          row.className = 'field-row payload-onboard';
          row.dataset.slotKey = 'onboard_payload';
          const details = document.createElement('details');
          const heading = document.createElement('summary');
          heading.textContent = currentLang === 'zh' ? `固有载荷（${onboard.length} 项）` : `Default onboard payloads (${onboard.length})`;
          details.append(heading, document.createTextNode(onboard.join(currentLang === 'zh' ? '、' : ', ')));
          const repItems = Array.isArray(payloadSlot?.payload_replacements) ? payloadSlot.payload_replacements : [];
          const heldItems = Array.isArray(payloadSlot?.payload_gripper_held) ? payloadSlot.payload_gripper_held : [];
          if (repItems.length > 0 || heldItems.length > 0) {
            const repNote = document.createElement('div');
            repNote.className = 'payload-replacement-note';
            repNote.style.cssText = 'font-size:0.82em; opacity:0.85; margin-top:4px;';
            const sep = currentLang === 'zh' ? '、' : ', ';
            const parts = repItems.map(r => {
              const oldList = Array.isArray(r.replaced) ? r.replaced.join(sep) : '';
              return currentLang === 'zh'
                ? `已用 ${r.replacement || ''} 替换原装 ${oldList}`
                : `Replaced ${oldList} with ${r.replacement || ''}`;
            });
            if (heldItems.length > 0) {
              const heldTools = heldItems.map(h => h.tool).filter(Boolean).join(sep);
              const gripper = heldItems[0]?.gripper || (currentLang === 'zh' ? '机械臂末端夹爪 / 夹具' : 'wrist gripper');
              if (heldTools) {
                parts.push(
                  currentLang === 'zh'
                    ? `夹爪持握：${heldTools}（原装 ${gripper} 保留）`
                    : `Gripper-held: ${heldTools} (${gripper} retained)`
                );
              }
            }
            repNote.textContent = parts.join(currentLang === 'zh' ? '；' : '; ');
            details.appendChild(repNote);
          }
          row.append(details);
          collectedDiv.appendChild(row);
        }

        // 阶段 badge + 约束状态（阶段只展示流程，警告只来自 constraint_state）
        const phase = uiState.phase === 'confirming'
          ? window.SEAgentWorkspace?.displayPhase?.(uiState) || uiState.workflow_phase || uiState.phase
          : uiState.workflow_phase || uiState.phase;
        const taskPhaseLabels = currentLang === 'zh'
          ? { collecting: '任务收集', validating: '约束校验', confirming: '待确认', done: '已归档', rejected: '已拒绝' }
          : { collecting: 'Task collection', validating: 'Constraint check', confirming: 'Confirming', done: 'Archived', rejected: 'Rejected' };
        let phaseLabel = taskPhaseLabels[phase] || phase || (currentLang === 'zh' ? '暂无' : 'None');
        if (uiState.dialogue_mode === 'knowledge_qa') phaseLabel = currentLang === 'zh' ? '知识问答' : 'Knowledge Q&A';
        if (uiState.dialogue_mode === 'emergency_intervention') phaseLabel = I18N[currentLang].emergencyInterventionBadge;
        else if (uiState.mode === 'emergency') phaseLabel = currentLang === 'zh' ? '紧急模式' : 'Emergency';
        if (uiState.archive_review_id) phaseLabel = currentLang === 'zh' ? '归档待核查' : 'Archive review required';
        const phasePrefix = currentLang === 'zh' ? '阶段：' : 'Phase: ';
        const statusHtml = `<div class="phase-badge" style="margin-bottom:6px; font-size:0.85em;"><span style="opacity:0.75;">${phasePrefix}</span><span style="color:var(--accent-cyan); font-weight:600;">${phaseLabel}</span></div>`;
        let constraintHtml = '';

        const cs = uiState.constraint_state || {};
        if (cs.field_anomaly_report) {
          const anomalyBlock = document.createElement('div');
          anomalyBlock.className = 'constraint-block anomaly';
          anomalyBlock.style.cssText = 'background: rgba(255,140,0,0.12); border: 1px solid rgba(255,140,0,0.5); border-radius:6px; padding:8px; margin-bottom:6px;';
          const anomalyTitle = document.createElement('div');
          anomalyTitle.style.cssText = 'color:#ff9f1a; font-weight:600; margin-bottom:4px;';
          anomalyTitle.textContent = currentLang === 'zh'
            ? '⚠️ 现场异常反馈待核实（已暂挂发布）'
            : '⚠️ Field Anomaly Reported (Publish Paused)';
          anomalyBlock.appendChild(anomalyTitle);

          const findings = Array.isArray(cs.field_anomaly_report.findings) ? cs.field_anomaly_report.findings : [];
          if (findings.length > 0) {
            const findingsEl = document.createElement('div');
            findingsEl.style.cssText = 'font-size:0.85em; margin-bottom:2px;';
            findingsEl.textContent = findings.join(currentLang === 'zh' ? '、' : ', ');
            anomalyBlock.appendChild(findingsEl);
          }
          const reportSummary = cs.field_anomaly_report.summary || cs.field_anomaly_report.message;
          if (reportSummary) {
            const msgEl = document.createElement('div');
            msgEl.style.cssText = 'font-size:0.82em; opacity:0.85; margin-bottom:2px;';
            msgEl.textContent = (currentLang === 'zh' ? '反馈原文：' : 'Report: ') + String(reportSummary);
            anomalyBlock.appendChild(msgEl);
          }
          const hintEl = document.createElement('div');
          hintEl.style.cssText = 'font-size:0.8em; opacity:0.8;';
          hintEl.textContent = currentLang === 'zh'
            ? '如已确认现场正常，请回复“已核实以实时遥测为准”解除暂挂。'
            : 'Verify live sensor telemetry before confirming publication.';
          anomalyBlock.appendChild(hintEl);
          constraintHtml += anomalyBlock.outerHTML;
        }
        if (cs.hard_violations && cs.hard_violations.length > 0) {
          constraintHtml += `<div class="constraint-block hard" style="background: rgba(255,77,77,0.1); border: 1px solid rgba(255,77,77,0.4); border-radius:6px; padding:8px; margin-bottom:6px;"><div style="color:#ff4d4d; font-weight:600; margin-bottom:4px;">${currentLang === 'zh' ? '⛔ 硬约束' : '⛔ Hard constraint'}</div>`;
          for (const v of cs.hard_violations) {
            const nameEl = document.createElement('div');
            nameEl.style.cssText = 'font-size:0.85em; margin-bottom:2px;';
            nameEl.textContent = `[${v.code || ''}] ${(currentLang === 'en' && v.message_en) || v.message || ''}`;
            constraintHtml += nameEl.outerHTML;
          }
          constraintHtml += '</div>';
        }

        // 前端防御性过滤：排除已在 ignored_soft_warnings 中的 constraint_id，
        // 避免后端偶尔漏过滤时前端依然持续展示已忽略的软警告。
        const ignoredCids = new Set(
          (cs.ignored_soft_warnings || []).map(a => a.constraint_id).filter(Boolean)
        );
        const visibleSoftWarnings = (cs.soft_warnings || []).filter(
          v => !ignoredCids.has(v.constraint_id)
        );
        if (visibleSoftWarnings.length > 0) {
          constraintHtml += `<div class="constraint-block soft" style="background: rgba(255,190,0,0.1); border: 1px solid rgba(255,190,0,0.4); border-radius:6px; padding:8px; margin-bottom:6px;"><div style="color:#ffbe00; font-weight:600; margin-bottom:4px;">${currentLang === 'zh' ? '⚠️ 软警告' : '⚠️ Soft warning'}</div>`;
          for (const v of visibleSoftWarnings) {
            const nameEl = document.createElement('div');
            nameEl.style.cssText = 'font-size:0.85em; margin-bottom:2px;';
            nameEl.textContent = `[${v.code || ''}] ${(currentLang === 'en' && v.message_en) || v.message || ''}`;
            constraintHtml += nameEl.outerHTML;
          }
          if (uiState.actions && uiState.actions.can_ignore_soft_warning) {
            const warningCommand = currentLang === 'zh' ? '忽略警告' : 'Acknowledge risk and continue checks';
            const ignoreBtnText = currentLang === 'zh' ? '⚠️ 忽略软警告' : '⚠️ Acknowledge risk';
            const warningHint = currentLang === 'zh' ? '输入"忽略警告"或点击：' : 'Review the warning before acknowledging it.';
            constraintHtml += `<div style="margin-top:8px; display:flex; align-items:center; justify-content:space-between; gap:6px;">
              <span style="font-size:0.8em; opacity:0.7;">${warningHint}</span>
              <button type="button" class="btn-ignore-warning-action" onclick="window.sendMessage('${warningCommand}')" style="background: rgba(255,190,0,0.18); border: 1px solid #ffbe00; color: #ffbe00; border-radius: 4px; padding: 4px 10px; font-size: 0.8em; font-weight: 500; cursor: pointer; transition: all 0.2s ease;">${ignoreBtnText}</button>
            </div>`;
          }
          constraintHtml += '</div>';
        }
        if (ignoredCids.size > 0) {
          constraintHtml += `<div class="constraint-block ignored-soft" style="background: rgba(0,200,100,0.05); border: 1px solid rgba(0,200,100,0.2); border-radius:6px; padding:6px 8px; margin-bottom:6px; opacity:0.75;">`;
          constraintHtml += `<div style="color:#00cc66; font-size:0.8em; font-weight:600; margin-bottom:2px;">✅ 已忽略软警告</div>`;
          for (const a of (cs.ignored_soft_warnings || [])) {
            const cid = a.constraint_id || '';
            const msgText = `[${a.code || cid}] ${a.message || ''}`.trim();
            const el = document.createElement('div');
            el.style.cssText = 'font-size:0.8em; margin-bottom:1px; color:#a0d8b6;';
            el.textContent = msgText;
            constraintHtml += el.outerHTML;
          }
          constraintHtml += '</div>';
        }
        if (statusDiv) {
          statusDiv.innerHTML = statusHtml;
        }
        if (constraintDiv) {
          constraintDiv.innerHTML = constraintHtml || (currentLang === 'zh' ? '暂无' : 'None');
        }

        // 缺失字段（仅展示缺失字段，不再混杂阶段与警告）
        missingDiv.replaceChildren();
        if (missingSlots.length === 0 && validSlots.length > 0 && candidateSlots.length === 0 && invalidSlots.length === 0) {
          missingDiv.textContent = I18N[currentLang].allCollected;
        } else if (missingSlots.length === 0) {
          missingDiv.textContent = '-';
        } else {
          for (const slot of missingSlots) {
            const labelObj = slot.label || {};
            const label = slot.key === 'payload'
              ? (currentLang === 'zh' ? '载荷' : 'Payload')
              : ((typeof labelObj === 'string') ? labelObj : (labelObj[currentLang] || labelObj.zh || slot.key));
            const row = document.createElement('div');
            row.className = 'field-row missing';
            row.dataset.slotKey = slot.key;
            row.innerHTML = svgWarning;
            const labelEl = document.createElement('span');
            labelEl.textContent = label;
            row.appendChild(labelEl);
            if (slot.guidance && uiState.actions?.can_modify && !uiState.read_only) {
              const generation = sessionGeneration, sid = data.session_id || sessionId;
              const current = () => row.isConnected && !trialEnded && !isSending && !restoringSession &&
                !currentReadOnly && currentActions.can_modify && generation === sessionGeneration &&
                sid === sessionId && uiState.slot_version === displayedVersion();
              window.SEAgentIntakeFields.render(row, slot, currentLang,
                message => { if (current()) sendMessage(message, { selection: true }); },
                () => {
                  if (!current()) return;
                  if (!messageInput.value.trim()) messageInput.value = label + (currentLang === 'zh' ? '：' : ': ');
                  messageInput.focus();
                });
            }
            missingDiv.appendChild(row);
          }
        }


      } else {
        // ── compat 路径：旧 collected/missing 字段 ────────────────────────
        if (statusDiv) {
          if (data.emergency) {
            statusDiv.innerHTML = `<div class="phase-badge" style="margin-bottom:6px; font-size:0.85em;"><span style="color:#ff4d4d; font-weight:600;">${I18N[currentLang].emergencyBadge}</span></div>`;
          } else {
            statusDiv.innerHTML = '-';
          }
        }
        const collected = data.collected || {};
        if (Object.keys(collected).length === 0) {
          collectedDiv.innerHTML = I18N[currentLang].none;
        } else {
          let html = '';
          for (const [k, v] of Object.entries(collected)) {
            const label = getFieldLabel(k);
            const translatedVal = translateValue(k, v);
            html += `
          <div class="field-row">
            <span class="field-label">${label}</span>
            <span class="field-value">${escapeHtml(translatedVal)}</span>
          </div>
        `;
          }
          collectedDiv.innerHTML = html;
        }
        const missing = data.missing || [];
        if (missing.length === 0 && Object.keys(collected).length > 0) {
          missingDiv.innerHTML = I18N[currentLang].allCollected;
        } else if (missing.length === 0) {
          missingDiv.innerHTML = '-';
        } else {
          let html = '';
          for (const m of missing) {
            const label = m === 'payload' ? (currentLang === 'zh' ? '载荷' : 'Payload') : getFieldLabel(m);
            html += `<div class="field-row missing">${svgWarning}${label}</div>`;
          }
          missingDiv.innerHTML = html;
        }
      }

      const finalJson = data.final_json || (uiState && uiState.phase === 'done' ? data.built_json : null);
      if (finalJson) {
        document.getElementById('resultCard').style.display = 'block';
        document.getElementById('finalJson').innerText = JSON.stringify(finalJson, null, 2);
      } else {
        document.getElementById('resultCard').style.display = 'none';
      }

      // Issue #31: 集中应用交互状态
      if (uiState && uiState.actions) {
        applyInteractionState(uiState.actions, uiState.read_only);
      }

      const candidates = uiState?.robot_candidates;
      const cardGeneration = sessionGeneration;
      const cardSession = data.session_id || sessionId;
      const currentCard = () => cardGeneration === sessionGeneration && cardSession === sessionId &&
        uiState.slot_version === displayedVersion() && currentActions.can_modify && !currentReadOnly &&
        !isSending && !restoringSession && !trialEnded;
      const repairs = document.getElementById('fieldRepairs');
      repairs.replaceChildren();
      repairs.hidden = true;
      for (const slot of uiState?.slots || []) {
        if (!slot.repair) continue;
        repairs.hidden = false;
        const row = document.createElement('div');
        row.dataset.slotKey = slot.key;
        const heading = document.createElement('h3');
        heading.className = 'info-title';
        heading.textContent = currentLang === 'zh' ? '一起核对' + slot.repair.term : 'Review ' + getSlotLabel(slot);
        row.append(heading);
        repairs.append(row);
        window.SEAgentIntakeFields.render(row, { ...slot, guidance: slot.repair }, currentLang,
          message => { if (row.isConnected && currentCard()) sendMessage(message, { selection: true }); },
          () => messageInput.focus());
        row.querySelector('details.intake-field').open = true;
      }
      const cardHost = document.getElementById('robotCandidates');
      window.renderRobotCards(cardHost, candidates, currentLang,
        () => { if (currentCard()) sendMessage('有哪些匹配且可以选择的机器人编号？', { selection: true }); },
        unit => {
          if (currentCard()) sendMessage(unit, { selection: true, source: 'unit_card', draftId: candidates.draft_id });
        });
      const menu = uiState?.option_menu;
      window.renderWorksheetChoices(messageContainer, menu, currentLang, value => {
        if (currentCard() && lastResponseData?.ui_state?.option_menu?.id === menu.id) {
          sendMessage(value, { selection: true, source: 'option_card', menuId: menu.id });
        }
      });
      renderOptionChips(uiState);
      workspace.updateState(data, currentLang, { origin, formatSlotValue: formatUiStateValue, slotLabel: getSlotLabel });
    }

    function getSlotUiLabel(slot) {
      if (slot && slot.key === 'payload') {
        return currentLang === 'zh' ? '载荷' : 'Payload';
      }
      if (typeof slot.label === 'string') return slot.label;
      return slot.label?.[currentLang] || slot.label?.zh || slot.key;
    }

    function buildPayloadSections(slot) {
      const supportedGroups = slot.payload_groups || {};
      const onboardGroups = slot.base_onboard_payload_groups || slot.onboard_payload_groups || {};
      const allowedSet = new Set(Array.isArray(slot.allowed_values) ? slot.allowed_values : []);
      const sectionDefs = [
        {
          key: 'Mechanical_arm',
          title: currentLang === 'zh' ? '机械臂（替换）' : 'Mechanical Arm (Replacement)',
          mode: 'single',
        },
        {
          key: 'End_effector',
          title: currentLang === 'zh' ? '末端执行器（替换）' : 'End Effector (Replacement)',
          mode: 'single',
        },
        {
          key: 'Visual_sensor',
          title: currentLang === 'zh' ? '视觉传感器（替换）' : 'Visual Sensors (Replacement)',
          mode: 'single',
        },
        {
          key: 'Propulsion_module',
          title: currentLang === 'zh' ? '动力模块' : 'Propulsion Modules',
          mode: 'multiple',
        },
        {
          key: 'Acoustic_sensor',
          title: currentLang === 'zh' ? '声学传感器' : 'Acoustic Sensors',
          mode: 'multiple',
        },
        {
          key: 'Navigation_sensor',
          title: currentLang === 'zh' ? '导航传感器' : 'Navigation Sensors',
          mode: 'multiple',
        },
        {
          key: 'Other_sensor',
          title: currentLang === 'zh' ? '其他传感器' : 'Other Sensors',
          mode: 'multiple',
        },
        {
          key: 'Operation_tool',
          title: currentLang === 'zh' ? '作业工具' : 'Operation Tools',
          mode: 'multiple',
        },
      ];

      return sectionDefs.map(def => {
        const onboard = Array.isArray(onboardGroups[def.key]) ? onboardGroups[def.key] : [];
        const rawOptions = Array.isArray(supportedGroups[def.key]) ? supportedGroups[def.key] : [];
        const options = rawOptions.filter(item => allowedSet.size === 0 || allowedSet.has(item));
        return { ...def, onboard, options };
      }).filter(section => section.onboard.length > 0 || section.options.length > 0);
    }

    function renderPayloadSelector(slot, bar) {
      const sections = buildPayloadSections(slot);
      if (sections.length === 0) return false;

      const labelText = getSlotUiLabel(slot);
      // 状态反显 (State Hydration)
      const existingValues = new Set();
      const rawSlotVal = slot.candidate_value ?? slot.value;
      if (Array.isArray(rawSlotVal)) {
        rawSlotVal.forEach(v => { if (typeof v === 'string') existingValues.add(v); });
      } else if (typeof rawSlotVal === 'string' && rawSlotVal) {
        existingValues.add(rawSlotVal);
      }

      const payloadMeta = (slot && typeof slot.payload_metadata === 'object' && slot.payload_metadata)
        ? slot.payload_metadata
        : {};
      const hasBackendMeta = Object.keys(payloadMeta).length > 0;
      const getMeta = (name) => (name && payloadMeta[name] && typeof payloadMeta[name] === 'object') ? payloadMeta[name] : {};

      const isSlotReplacementItem = (name, sectionKey) => {
        const meta = getMeta(name);
        if (hasBackendMeta && Object.keys(meta).length > 0) {
          return meta.mount_mode === 'slot_replacement' || meta.deployment_method === 'replaceable_slot';
        }
        if (sectionKey === 'Mechanical_arm') return true;
        if (sectionKey === 'Visual_sensor') return name.includes('成像系统');
        return false;
      };

      const isGripperHeldItem = (name, sectionKey) => {
        const meta = getMeta(name);
        if (hasBackendMeta && Object.keys(meta).length > 0) {
          return Boolean(
            meta.held_by_gripper
            || meta.deployment_method === 'manipulator_t_handle'
            || (sectionKey === 'End_effector' && meta.arm_assisted_contact_mode)
          );
        }
        return sectionKey === 'End_effector' && (
          name.includes('探头') || name.includes('采样') || name.includes('扭矩')
          || name.includes('热插拔') || name.includes('清洗刷') || name.includes('剪切') || name.includes('飞线')
        );
      };

      const isPermanentOnboardItem = (name, sectionKey) => {
        const meta = getMeta(name);
        if (sectionKey === 'End_effector' && (meta.sub_category === 'inherent_wrist_gripper' || name.includes('夹爪'))) {
          // Keep the inherent wrist gripper in the primary slot so [夹爪持握] renders right beside it.
          return false;
        }
        if (hasBackendMeta && typeof meta.is_permanent_auxiliary === 'boolean') {
          return meta.is_permanent_auxiliary;
        }
        return name.includes('云台') || (name.includes('摄像机') && !name.includes('成像系统')) || name.includes('抓持机械臂');
      };

      const selected = {
        Mechanical_arm: new Set(),
        End_effector: new Set(),
        Visual_sensor: new Set(),
        Propulsion_module: new Set(),
        Acoustic_sensor: new Set(),
        Navigation_sensor: new Set(),
        Other_sensor: new Set(),
        Operation_tool: new Set(),
      };

      // 预塞入已有选定状态
      sections.forEach(sec => {
        sec.options.forEach(opt => {
          if (existingValues.has(opt)) {
            selected[sec.key].add(opt);
          }
        });
      });

      const buttonsBySection = new Map();
      const exchangeRefsBySection = new Map();

      const panel = document.createElement('div');
      panel.className = 'payload-selector-panel';

      const header = document.createElement('div');
      header.className = 'payload-selector-header';
      const title = document.createElement('div');
      title.className = 'payload-selector-title';
      title.textContent = labelText;
      const summary = document.createElement('div');
      summary.className = 'payload-selector-summary';
      header.appendChild(title);
      header.appendChild(summary);
      panel.appendChild(header);

      const grid = document.createElement('div');
      grid.className = 'payload-selector-grid';
      panel.appendChild(grid);

      const confirmBtn = document.createElement('button');
      confirmBtn.type = 'button';
      confirmBtn.className = 'payload-selector-confirm';

      const getSelectedList = () => {
        const result = [];
        result.push(...Array.from(selected.Mechanical_arm));
        result.push(...Array.from(selected.End_effector));
        result.push(...Array.from(selected.Visual_sensor));
        result.push(...Array.from(selected.Propulsion_module));
        result.push(...Array.from(selected.Acoustic_sensor));
        result.push(...Array.from(selected.Navigation_sensor));
        result.push(...Array.from(selected.Other_sensor));
        result.push(...Array.from(selected.Operation_tool));
        return result;
      };

      const updateStyles = () => {
        buttonsBySection.forEach((buttons, sectionKey) => {
          buttons.forEach((btn, val) => {
            const isSelected = selected[sectionKey].has(val);
            btn.classList.toggle('selected', isSelected);
            btn.textContent = isSelected ? `✓ ${val}` : val;
          });
        });

        // 更新方案 A 对调/持握槽位 UI 状态（完全由后端 YAML payload_metadata 驱动）
        exchangeRefsBySection.forEach((refs, sectionKey) => {
          const vals = Array.from(selected[sectionKey]);
          const repVals = vals.filter(v => isSlotReplacementItem(v, sectionKey));
          const heldVals = vals.filter(v => !isSlotReplacementItem(v, sectionKey) && isGripperHeldItem(v, sectionKey));
          const addonVals = vals.filter(v => !isSlotReplacementItem(v, sectionKey) && !isGripperHeldItem(v, sectionKey));
          const sep = currentLang === 'zh' ? '、' : ', ';

          if (repVals.length > 0) {
            refs.onboardSlot.classList.toggle('is-replaced', true);
            if (refs.onboardBadge) {
              refs.onboardBadge.className = 'badge-replaced';
              refs.onboardBadge.textContent = currentLang === 'zh' ? '[将被覆盖]' : '[Will Cover]';
            }
            refs.arrow.classList.add('active');
            refs.targetSlot.classList.add('active');
            const extras = [...heldVals, ...addonVals];
            refs.targetValEl.textContent = extras.length > 0
              ? `${repVals.join(sep)}（+ ${extras.join(sep)}）`
              : repVals.join(sep);
          } else if (heldVals.length > 0) {
            refs.onboardSlot.classList.toggle('is-replaced', false);
            if (refs.onboardBadge) {
              refs.onboardBadge.className = 'badge-holding';
              refs.onboardBadge.textContent = currentLang === 'zh' ? '[夹爪持握]' : '[Jaw Clamping]';
            }
            refs.arrow.classList.add('active');
            refs.targetSlot.classList.add('active');
            const allHeld = [...heldVals, ...addonVals];
            refs.targetValEl.textContent = currentLang === 'zh'
              ? `持握: ${allHeld.join(sep)}`
              : `Clamped: ${allHeld.join(sep)}`;
          } else if (addonVals.length > 0) {
            refs.onboardSlot.classList.toggle('is-replaced', false);
            const isQuickChangeOnly = sectionKey === 'End_effector'
              && addonVals.every(v => getMeta(v).sub_category === 'wrist_quick_change_interface');
            if (refs.onboardBadge) {
              refs.onboardBadge.className = 'badge-holding';
              refs.onboardBadge.textContent = isQuickChangeOnly
                ? (currentLang === 'zh' ? '[腕部快换]' : '[Wrist Adapter]')
                : (currentLang === 'zh' ? '[增量加装]' : '[Add-on]');
            }
            refs.arrow.classList.add('active');
            refs.targetSlot.classList.add('active');
            refs.targetValEl.textContent = currentLang === 'zh'
              ? `增配: ${addonVals.join(sep)}`
              : `Add-on: ${addonVals.join(sep)}`;
          } else {
            refs.onboardSlot.classList.toggle('is-replaced', false);
            if (refs.onboardBadge) {
              refs.onboardBadge.className = 'badge-replaced';
              refs.onboardBadge.textContent = '';
            }
            refs.arrow.classList.remove('active');
            refs.targetSlot.classList.remove('active');
            refs.targetValEl.textContent = currentLang === 'zh' ? '未替换 (维持默认)' : 'Default (No Swap)';
          }
        });

        const selectedList = getSelectedList();
        summary.textContent = selectedList.length > 0
          ? (currentLang === 'zh' ? `已选 ${selectedList.length} 项` : `${selectedList.length} selected`)
          : (currentLang === 'zh' ? '未选择' : 'No selection');
        confirmBtn.style.display = selectedList.length > 0 ? 'inline-flex' : 'none';
        confirmBtn.disabled = selectedList.length === 0;
        confirmBtn.textContent = currentLang === 'zh' ? `确认配置 (${selectedList.length})` : `Confirm Payloads (${selectedList.length})`;
      };

      sections.forEach(section => {
        const card = document.createElement('div');
        card.className = `payload-section-card ${section.mode}`;

        const cardHeader = document.createElement('div');
        cardHeader.className = 'payload-section-header';
        const cardTitle = document.createElement('div');
        cardTitle.className = 'payload-section-title';
        cardTitle.textContent = section.title;
        const cardMode = document.createElement('div');
        cardMode.className = 'payload-section-mode';
        cardMode.textContent = section.key === 'End_effector'
          ? (currentLang === 'zh' ? '夹爪持握 / 腕部扩展' : 'Gripper Held / Wrist')
          : section.mode === 'single'
            ? (currentLang === 'zh' ? '单选替换' : 'Single Swap')
            : (currentLang === 'zh' ? '多选' : 'Multiple');
        cardHeader.appendChild(cardTitle);
        cardHeader.appendChild(cardMode);
        card.appendChild(cardHeader);

        // 方案 A：显式通道插槽体系 (Explicit Channel Slot System)
        if (section.mode === 'single') {
          const channelListContainer = document.createElement('div');
          channelListContainer.className = 'payload-channel-list';

          // 依据后端 payload_metadata 拆分主通道与常驻保留通道 (如 云台摄像机、250HP 五功能重型抓持机械臂)
          const primaryOnboard = [];
          const permanentOnboard = [];

          section.onboard.forEach(item => {
            if (isPermanentOnboardItem(item, section.key)) {
              permanentOnboard.push(item);
            } else {
              primaryOnboard.push(item);
            }
          });

          // 1. 渲染主替换通道
          const exchangeContainer = document.createElement('div');
          exchangeContainer.className = 'payload-exchange-container';

          // 左槽：原装主硬件
          const onboardSlot = document.createElement('div');
          onboardSlot.className = 'payload-exchange-slot onboard';
          const onboardTag = document.createElement('div');
          onboardTag.className = 'payload-slot-tag';
          const tagText = document.createElement('span');
          tagText.textContent = currentLang === 'zh' ? '原装主硬件' : 'Onboard Base';
          const onboardBadge = document.createElement('span');
          onboardBadge.className = 'badge-replaced';
          onboardTag.appendChild(tagText);
          onboardTag.appendChild(onboardBadge);
          onboardSlot.appendChild(onboardTag);

          const onboardValEl = document.createElement('div');
          onboardValEl.className = 'payload-slot-value';
          if (primaryOnboard.length > 0) {
            onboardValEl.textContent = primaryOnboard.join('、');
          } else {
            onboardValEl.textContent = currentLang === 'zh' ? '【未搭载原装 / 空槽】' : '[Empty Slot]';
            onboardValEl.style.opacity = '0.6';
          }
          onboardSlot.appendChild(onboardValEl);

          // 中轴：对调箭头
          const arrow = document.createElement('div');
          arrow.className = 'payload-exchange-arrow';
          arrow.textContent = '➔';

          // 右槽：目标替换
          const targetSlot = document.createElement('div');
          targetSlot.className = 'payload-exchange-slot target';
          const targetTag = document.createElement('div');
          targetTag.className = 'payload-slot-tag';
          targetTag.textContent = currentLang === 'zh' ? '替换目标' : 'Swap Target';
          targetSlot.appendChild(targetTag);

          const targetValEl = document.createElement('div');
          targetValEl.className = 'payload-slot-value';
          targetValEl.textContent = currentLang === 'zh' ? '未替换 (维持默认)' : 'Default (No Swap)';
          targetSlot.appendChild(targetValEl);

          exchangeContainer.appendChild(onboardSlot);
          exchangeContainer.appendChild(arrow);
          exchangeContainer.appendChild(targetSlot);
          channelListContainer.appendChild(exchangeContainer);

          // 2. 渲染常驻保留通道 (如 云台摄像机，不受替换划线影响)
          if (permanentOnboard.length > 0) {
            const permContainer = document.createElement('div');
            permContainer.className = 'payload-exchange-container readonly-channel';
            const permSlot = document.createElement('div');
            permSlot.className = 'payload-exchange-slot onboard';
            const permTag = document.createElement('div');
            permTag.className = 'payload-slot-tag';
            const permTagText = document.createElement('span');
            permTagText.textContent = currentLang === 'zh' ? '常驻搭载硬件' : 'Permanent Onboard';
            const permBadge = document.createElement('span');
            permBadge.className = 'badge-permanent';
            permBadge.textContent = currentLang === 'zh' ? '[常驻保留]' : '[Permanent]';
            permTag.appendChild(permTagText);
            permTag.appendChild(permBadge);
            permSlot.appendChild(permTag);

            const permValEl = document.createElement('div');
            permValEl.className = 'payload-slot-value';
            permValEl.textContent = permanentOnboard.join('、');
            permSlot.appendChild(permValEl);

            permContainer.appendChild(permSlot);
            channelListContainer.appendChild(permContainer);
          }

          card.appendChild(channelListContainer);

          exchangeRefsBySection.set(section.key, {
            onboardSlot,
            onboardBadge,
            arrow,
            targetSlot,
            targetValEl,
          });
        } else if (section.onboard.length > 0) {
          // 多选加装类：原有的只读已搭载区块
          const onboardBlock = document.createElement('div');
          onboardBlock.className = 'payload-readonly-block';
          const onboardLabel = document.createElement('div');
          onboardLabel.className = 'payload-block-label';
          onboardLabel.textContent = currentLang === 'zh' ? '已搭载载荷' : 'Onboard Payloads';
          const onboardList = document.createElement('div');
          onboardList.className = 'payload-option-list readonly';
          section.onboard.forEach(val => {
            const chip = document.createElement('span');
            chip.className = 'payload-readonly-chip';
            chip.textContent = val;
            onboardList.appendChild(chip);
          });
          onboardBlock.appendChild(onboardLabel);
          onboardBlock.appendChild(onboardList);
          card.appendChild(onboardBlock);
        }

        const optionsWrap = document.createElement('div');
        optionsWrap.className = 'payload-option-list';
        if (section.options.length > 0) {
          const supportedLabel = document.createElement('div');
          supportedLabel.className = 'payload-block-label';
          supportedLabel.textContent = section.mode === 'single'
            ? (currentLang === 'zh' ? '可替换设备' : 'Replaceable Hardware')
            : (currentLang === 'zh' ? '可扩展载荷' : 'Supported Payloads');
          card.appendChild(supportedLabel);
        }
        const sectionButtons = new Map();

        section.options.forEach(val => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'payload-option-btn';
          btn.textContent = val;
          btn.addEventListener('click', () => {
            const set = selected[section.key];
            if (set.has(val)) {
              set.delete(val);
            } else {
              if (isSlotReplacementItem(val, section.key)) {
                const targetSlotId = getMeta(val).slot_id || section.key;
                Array.from(set).forEach(existing => {
                  if (isSlotReplacementItem(existing, section.key)) {
                    const existingSlotId = getMeta(existing).slot_id || section.key;
                    if (existingSlotId === targetSlotId) {
                      set.delete(existing);
                    }
                  }
                });
              }
              set.add(val);
            }
            updateStyles();
          });
          sectionButtons.set(val, btn);
          optionsWrap.appendChild(btn);
        });

        buttonsBySection.set(section.key, sectionButtons);
        if (section.options.length > 0) {
          card.appendChild(optionsWrap);
        }
        grid.appendChild(card);
      });

      confirmBtn.addEventListener('click', () => {
        const selectedList = getSelectedList();
        if (!isSending && selectedList.length > 0) {
          const fieldSelectionText = `确认选择${labelText}：${selectedList.join('、')}`;
          sendMessage(fieldSelectionText, { selection: true });
        }
      });
      const actionsRow = document.createElement('div');
      actionsRow.className = 'payload-selector-actions';
      actionsRow.style.cssText = 'display:flex; align-items:center; justify-content:flex-end; gap:8px; margin-top:8px;';
      if (existingValues.size > 0) {
        const clearBtn = document.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'payload-selector-clear';
        clearBtn.textContent = currentLang === 'zh' ? '清空携带工具' : 'Clear Payloads';
        clearBtn.title = currentLang === 'zh'
          ? '清空后载荷字段将变为待填写，阶段回退至收集阶段并暂停发布'
          : 'Clearing payloads marks payload missing, returns to collecting, and pauses publish';
        clearBtn.style.cssText = 'display:inline-flex; align-items:center; justify-content:center; padding:5px 12px; border-radius:7px; border:1px solid #D97706; background:rgba(217,119,6,0.1); color:#D97706; font-size:0.8rem; font-weight:600; cursor:pointer; min-height:30px;';
        clearBtn.addEventListener('click', () => {
          if (!isSending) {
            sendMessage('清空携带工具', { selection: true });
          }
        });
        actionsRow.appendChild(clearBtn);
        confirmBtn.style.marginLeft = '0';
      }
      actionsRow.appendChild(confirmBtn);
      panel.appendChild(actionsRow);
      updateStyles();
      bar.appendChild(panel);
      return true;
    }

    function renderGenericListSelector(slot, bar) {
      const groupDiv = document.createElement('div');
      groupDiv.className = 'chip-group';

      const labelSpan = document.createElement('span');
      labelSpan.className = 'chip-group-label';
      const labelText = getSlotUiLabel(slot);
      labelSpan.textContent = `${labelText} ${currentLang === 'zh' ? '(可多选)' : '(multiple)'}:`;
      groupDiv.appendChild(labelSpan);

      const selectedValues = new Set();
      const chipBtns = new Map();
      const confirmBtn = document.createElement('button');

      const updateChipStyles = () => {
        chipBtns.forEach((btn, val) => {
          const isSelected = selectedValues.has(val);
          btn.classList.toggle('selected', isSelected);
          btn.textContent = isSelected ? `✓ ${val}` : val;
        });
        const count = selectedValues.size;
        confirmBtn.style.display = count > 0 ? 'inline-flex' : 'none';
        confirmBtn.textContent = currentLang === 'zh' ? `确认选择 (${count}项)` : `Confirm (${count})`;
      };

      slot.allowed_values.forEach(val => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'option-chip-btn';
        btn.textContent = val;
        chipBtns.set(val, btn);
        btn.addEventListener('click', () => {
          if (selectedValues.has(val)) selectedValues.delete(val);
          else selectedValues.add(val);
          updateChipStyles();
        });
        groupDiv.appendChild(btn);
      });

      confirmBtn.type = 'button';
      confirmBtn.className = 'option-chip-confirm-btn';
      confirmBtn.addEventListener('click', () => {
        if (!isSending && selectedValues.size > 0) {
          const selectedList = Array.from(selectedValues);
          const fieldSelectionText = `确认选择${labelText}：${selectedList.join('、')}`;
          sendMessage(fieldSelectionText, { selection: true });
        }
      });

      groupDiv.appendChild(confirmBtn);
      updateChipStyles();
      bar.appendChild(groupDiv);
    }

    function renderOptionChips(uiState) {
      const oldBar = document.getElementById('seagent-option-chips-bar');
      if (oldBar) oldBar.remove();

      if (!uiState || !uiState.slots) return;
      if (uiState.read_only || uiState.phase === 'done' || uiState.phase === 'rejected') return;

      const slots = Array.isArray(uiState.slots) ? uiState.slots : [];
      const requested = slots.find(s => s.key === 'payload' && s.selection_requested && s.status !== 'conflict');
      if (uiState.phase === 'confirming' && !requested) return;
      if (uiState.option_menu || uiState.phase === 'blocked_hard') return;
      const currentlyAskedSlots = requested ? [requested] : slots.filter(s => uiState.prompt_fields?.includes(s.key));

      const listSlotsWithAllowed = currentlyAskedSlots.filter(s => {
        const schemaType = s.schema_type || s.type;
        const listSelectionCompleted = (
          s.status === 'valid' &&
          Array.isArray(s.value) &&
          s.value.length > 0
        );
        return schemaType === 'list' &&
               (!listSelectionCompleted || s === requested) &&
               Array.isArray(s.allowed_values) &&
               s.allowed_values.length > 0;
      });

      if (listSlotsWithAllowed.length === 0) return;

      const bar = document.createElement('div');
      bar.id = 'seagent-option-chips-bar';
      bar.className = 'option-chips-bar';

      listSlotsWithAllowed.forEach(slot => {
        if (slot.key === 'payload' && renderPayloadSelector(slot, bar)) {
          return;
        }
        renderGenericListSelector(slot, bar);
      });

      if (bar.childElementCount === 0) return;
      messageContainer.appendChild(bar);
      messageContainer.scrollTop = messageContainer.scrollHeight;
    }

    async function updateSimulatedTime(isInit = false) {
      if (trialEnded || clockRequestPending || (managedTrial && restoringSession)) return;
      clockRequestPending = true;
      try {
        // Keep the display ticking locally while leaving connections free for chat and restore.
        if (!managedTrial || !clockSample || performance.now() - clockSample.at >= 15000) {
          const res = await fetch(API_BASE + '/api/time/current', {
            signal: AbortSignal.timeout(5000), priority: 'low',
          });
          const data = await res.json();
          const time = Date.parse(data.current_time);
          if (!res.ok || data.code !== 200 || !Number.isFinite(time)) return;
          clockSample = { time, at: performance.now() };
        }
        const elapsed = managedTrial ? performance.now() - clockSample.at : 0;
        const dt = new Date(clockSample.time + elapsed);
        const formatter = { hour12: false, ...(managedTrial ? { timeZone: "Asia/Shanghai" } : {}) };
        const formatted = dt.toLocaleString(currentLang === 'zh' ? 'zh-CN' : 'en-US', formatter);
        document.getElementById('simulatedTimeDisplay').innerText = formatted;
        const picker = document.getElementById('timePicker');
        if (picker && (isInit || !isTimePickerEditing)) {
          const year = dt.getFullYear();
          const month = String(dt.getMonth() + 1).padStart(2, '0');
          const day = String(dt.getDate()).padStart(2, '0');
          const hours = String(dt.getHours()).padStart(2, '0');
          const minutes = String(dt.getMinutes()).padStart(2, '0');
          const localValue = `${year}-${month}-${day}T${hours}:${minutes}`;
          if (picker.value !== localValue) {
            picker.value = localValue;
          }
        }
      } catch (err) {
        console.error('获取模拟时间网络错误:', err);
      } finally {
        clockRequestPending = false;
      }
    }

    async function setSimulatedTime() {
      const picker = document.getElementById('timePicker');
      const timeValue = picker.value;
      if (!timeValue) {
        alert(I18N[currentLang].timeAlert);
        return;
      }

      try {
        const res = await fetch(API_BASE + '/api/time/set', {
          method: 'POST',
          headers: { ...adminHeaders, 'Content-Type': 'application/json' },
          body: JSON.stringify({ time: timeValue }),
        });
        const data = await res.json();
        if (data.code === 200) {
          isTimePickerEditing = false;
          await updateSimulatedTime(true);
          alert(I18N[currentLang].timeSuccess);
        } else {
          console.warn('设置模拟时间失败:', data);
          alert(data.msg || I18N[currentLang].timeError);
        }
      } catch (err) {
        console.error('设置模拟时间网络错误:', err);
        alert(I18N[currentLang].timeNetError);
      }
    }

    function setAsrStatus(message, visible = true) {
      asrPanel.classList.toggle('visible', visible);
      asrPanel.innerHTML = message ? message : '';
    }

    function renderAsrNormalization(data, autoSent = false) {
      const rawText = (data.text || data.transcript || '').trim();
      const correctedText = (data.corrected_text || rawText).trim();
      // const replacements = Array.isArray(data.replacements) ? data.replacements : [];
      const warnings = Array.isArray(data.warnings) ? data.warnings : [];
      let html = `<strong>${I18N[currentLang].rawTranscript}</strong>${escapeHtml(rawText)}<br>`;
      html += `<strong>${I18N[currentLang].correctedTranscript}</strong>${escapeHtml(correctedText)}<br>`;
      // if (replacements.length) {
      //   html += `<strong>${I18N[currentLang].replacementList}</strong><br>`;
      //   html += replacements.map(item => {
      //     const evidence = Array.isArray(item.evidence) ? item.evidence.join('；') : '';
      //     return `${escapeHtml(item.source || '')} → ${escapeHtml(item.target || '')}`
      //       + (evidence ? ` <span style="color:#8b93b0;">(${escapeHtml(evidence)})</span>` : '');
      //   }).join('<br>');
      //   html += '<br>';
      // }
      if (warnings.length) {
        html += `<strong>${I18N[currentLang].warningsLabel}</strong>${escapeHtml(warnings.join('；'))}<br>`;
      }
      html += autoSent ? I18N[currentLang].autoSentLabel : I18N[currentLang].manualConfirmLabel;
      return html;
    }

    function writeString(view, offset, string) {
      for (let i = 0; i < string.length; i++) {
        view.setUint8(offset + i, string.charCodeAt(i));
      }
    }

    // Convert float to 16bit PCM
    function floatTo16BitPCM(output, offset, input) {
      for (let i = 0; i < input.length; i++, offset += 2) {
        let s = Math.max(-1, Math.min(1, input[i]));
        output.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      }
    }

    // Merge float32 audio chunks
    function mergeFloat32Chunks(chunks) {
      const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
      const result = new Float32Array(length);
      let offset = 0;
      for (const chunk of chunks) {
        result.set(chunk, offset);
        offset += chunk.length;
      }
      return result;
    }

    // WAV audio encoder
    function encodeWav(samples, sampleRate) {
      const buffer = new ArrayBuffer(44 + samples.length * 2);
      const view = new DataView(buffer);

      writeString(view, 0, 'RIFF');
      view.setUint32(4, 36 + samples.length * 2, true);
      writeString(view, 8, 'WAVE');
      writeString(view, 12, 'fmt ');
      view.setUint32(16, 16, true);
      view.setUint16(20, 1, true);
      view.setUint16(22, 1, true);
      view.setUint32(24, sampleRate, true);
      view.setUint32(28, sampleRate * 2, true);
      view.setUint16(32, 2, true);
      view.setUint16(34, 16, true);
      writeString(view, 36, 'data');
      view.setUint32(40, samples.length * 2, true);
      floatTo16BitPCM(view, 44, samples);

      return new Blob([view], { type: 'audio/wav' });
    }

    async function uploadAudioForAsr(audioBlob, signal) {
      const formData = new FormData();
      formData.append('audio', audioBlob, 'voice_input.wav');
      if (managedTrial && sessionId) formData.append('session_id', sessionId);
      formData.append('language', currentLang === 'zh' ? 'Chinese' : 'English');

      let res;
      try {
        res = await fetch(API_BASE + '/api/asr', {
          method: 'POST',
          headers: adminHeaders,
          body: formData,
          signal: signal,
        });
      } catch (err) {
        if (err.name !== 'AbortError') reportTrialUsage('voice_network_error');
        throw err;
      }
      let data;
      try {
        data = await res.json();
      } catch (err) {
        if (err.name !== 'AbortError') reportTrialUsage('voice_response_error');
        throw err;
      }
      if (!res.ok || data.code !== 200) {
        throw new Error(data.msg || 'ASR 转写失败');
      }
      return { data, requestId: managedTrial ? res.headers.get('X-Request-ID') : null };
    }

    async function releaseVoiceRecordingResources() {
      const processor = recorderProcessor;
      const source = recorderSource;
      const stream = mediaStream;
      const context = audioContext;

      recorderProcessor = null;
      recorderSource = null;
      mediaStream = null;
      audioContext = null;

      if (processor) {
        processor.onaudioprocess = null;
        try { processor.disconnect(); } catch (e) {}
      }
      if (source) {
        try { source.disconnect(); } catch (e) {}
      }
      if (stream) {
        stream.getTracks().forEach(track => track.stop());
      }
      if (context && context.state !== 'closed') {
        try { await context.close(); } catch (e) {}
      }
    }

    function showRecording(active) {
      clearInterval(voiceTimer);
      const indicator = document.getElementById('audioWaveformWrapper');
      const elapsed = document.getElementById('voiceElapsed');
      indicator.style.display = active ? 'flex' : 'none';
      voiceBtn.classList.toggle('recording', active);
      voiceBtn.setAttribute('aria-pressed', String(active));
      voiceBtn.textContent = I18N[currentLang][active ? 'voiceStop' : 'voiceBtn'];
      voiceBtn.setAttribute('aria-label', voiceBtn.textContent);
      elapsed.textContent = '00:00';
      if (!active) return;
      const start = performance.now();
      voiceTimer = setInterval(() => {
        const seconds = Math.floor((performance.now() - start) / 1000);
        elapsed.textContent = [Math.floor(seconds / 60), seconds % 60]
          .map(value => String(value).padStart(2, '0')).join(':');
      }, 1000);
    }

    async function cancelVoiceActivity() {
      if (asrAbortController) {
        try { asrAbortController.abort(); } catch (e) {}
      }
      asrAbortController = null;
      isRecording = false;
      await releaseVoiceRecordingResources();
      recordedChunks = [];

      showRecording(false);
      setAsrStatus('', false);
    }

    async function startVoiceRecording() {
      if (!window.isSecureContext) {
        throw new Error(I18N[currentLang].voiceNeedsHttps);
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error(I18N[currentLang].voiceNotSupport);
      }

      recordingRevision = composerRevision;
      const recordingGeneration = sessionGeneration;
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true
        }
      });
      if (recordingGeneration !== sessionGeneration) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      mediaStream = stream;

      audioContext = new (window.AudioContext || window.webkitAudioContext)();
      recordingSampleRate = audioContext.sampleRate;
      recorderSource = audioContext.createMediaStreamSource(mediaStream);
      recorderProcessor = audioContext.createScriptProcessor(4096, 1, 1);
      recordedChunks = [];

      recorderProcessor.onaudioprocess = (event) => {
        const input = event.inputBuffer.getChannelData(0);
        recordedChunks.push(new Float32Array(input));
      };

      recorderSource.connect(recorderProcessor);
      recorderProcessor.connect(audioContext.destination);

      isRecording = true;
      showRecording(true);
      setAsrStatus(I18N[currentLang].voiceRecording);
    }

    function offerTranscript(data, transcript, requestId) {
      setAsrStatus(renderAsrNormalization(data));
      const actions = document.createElement('div');
      actions.className = 'transcript-actions';
      const labels = currentLang === 'zh' ? ['追加转写', '替换文字', '取消'] : ['Append', 'Replace', 'Cancel'];
      ['append', 'replace', 'cancel'].forEach((action, index) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = labels[index];
        button.dataset.transcript = action;
        button.onclick = () => {
          if (action !== 'cancel') {
            if (messageInput.disabled || trialEnded) return;
            const prefix = action === 'append' && messageInput.value ? messageInput.value + ' ' : '';
            messageInput.value = prefix + transcript;
            composerAsrRequest = requestId;
            composerRevision++;
            workspace.resizeComposer();
            messageInput.focus();
          }
          setAsrStatus('', false);
        };
        actions.append(button);
      });
      asrPanel.append(actions);
    }

    async function stopVoiceRecording() {
      const asrGeneration = sessionGeneration;
      isRecording = false;
      showRecording(false);

      const chunks = recordedChunks;
      recordedChunks = [];
      await releaseVoiceRecordingResources();
      if (asrGeneration !== sessionGeneration) return;

      if (!chunks.length) {
        setAsrStatus(I18N[currentLang].voiceNoAudio);
        return;
      }

      const samples = mergeFloat32Chunks(chunks);
      const audioBlob = encodeWav(samples, recordingSampleRate);

      setAsrStatus(I18N[currentLang].voiceTranscribing);
      voiceBtn.disabled = true;

      const controller = new AbortController();
      asrAbortController = controller;
      try {
        const { data, requestId } = await uploadAudioForAsr(audioBlob, controller.signal);
        if (asrGeneration !== sessionGeneration) return;
        const transcript = (data.corrected_text || data.text || data.transcript || '').trim();
        const directToLlm = data.direct_to_llm !== false;

        if (!transcript) {
          setAsrStatus(I18N[currentLang].voiceEmptyText);
          return;
        }

        const hasRiskOrChanges = (data.warnings && data.warnings.length > 0) ||
                                 (data.replacements && data.replacements.length > 0) ||
                                 !!data.normalization_changed;
        if (messageInput.value || composerRevision !== recordingRevision || isSending || isDone) {
          offerTranscript(data, transcript, requestId);
          return;
        }
        const shouldAutoSend = directToLlm && !hasRiskOrChanges;

        if (shouldAutoSend) {
          setAsrStatus(renderAsrNormalization(data, true), true);
          await sendMessage(transcript, { source: 'voice', asrRequestId: requestId });
        } else {
          composerAsrRequest = requestId;
          messageInput.value = transcript;
          workspace.resizeComposer();
          setAsrStatus(renderAsrNormalization(data, false), true);
          messageInput.focus();
        }
      } catch (err) {
        if (err.name === 'AbortError' || asrGeneration !== sessionGeneration) return;
        setAsrStatus(`${I18N[currentLang].voiceError}${escapeHtml(err.message || err)}`);
      } finally {
        if (asrAbortController === controller) asrAbortController = null;
        if (asrGeneration === sessionGeneration) applyInteractionState(currentActions, currentReadOnly);
      }
    }

    async function toggleVoiceRecording() {
      if (!voiceEnabled || restoringSession || !trialAsrAvailable || trialEnded || asrAbortController) return;
      const wasRecording = isRecording;
      try {
        if (wasRecording) {
          await stopVoiceRecording();
        } else {
          await startVoiceRecording();
        }
      } catch (err) {
        if (!wasRecording) reportTrialUsage("microphone_unavailable");
        isRecording = false;
        showRecording(false);
        voiceBtn.disabled = false;
        setAsrStatus(`${I18N[currentLang].voiceNotAvailable}${escapeHtml(err.message || err)}`);
      }
    }

    // ==================== 历史记录功能 ====================
    async function loadHistoryList() {
      try {
        const res = await fetch(API_BASE + '/api/history/list');
        const data = await res.json();
        if (data.code !== 200) return;
        const listDiv = document.getElementById('historyList');
        if (data.data.length === 0) {
          listDiv.innerHTML = `<div style="padding:8px; color:var(--text-secondary);">${I18N[currentLang].historyNone}</div>`;
        } else {
          let html = '';
          for (const rec of data.data) {
            const localizedType = translateValue('task_type_key', rec.task_type);
            html += `
          <button type="button" class="history-item" data-id="${escapeHtml(rec.id)}">
            <span><strong>${escapeHtml(rec.task_id)}</strong> (${escapeHtml(localizedType)})</span>
            ${rec.last_question ? `<span>${escapeHtml(rec.last_question)}</span>` : ''}
            <span class="history-date">${new Date(rec.saved_at).toLocaleString()}</span>
          </button>
        `;
          }
          listDiv.innerHTML = html;
          listDiv.querySelectorAll('.history-item').forEach(el => {
            el.addEventListener('click', async () => {
              const hid = el.getAttribute('data-id');
              await previewHistory(hid);
              listDiv.style.display = 'none';
            });
          });
        }
        if (listDiv.style.display === 'none') {
          listDiv.style.display = 'block';
        } else {
          listDiv.style.display = 'none';
        }
      } catch (err) {
        console.error('加载历史列表失败', err);
      }
    }

    const historyDialog = document.getElementById('historyPreview');
    const historyReturn = document.getElementById('historyReturn');
    const historyRestore = document.getElementById('historyRestore');
    const historyClose = document.getElementById('historyClose');
    let previewNumber = 0;
    historyClose.onclick = () => historyDialog.close();
    historyReturn.onclick = () => restoreHistory(null);

    async function previewHistory(historyId) {
      if (isSending || restoringSession || trialEnded) return;
      const number = ++previewNumber;
      const content = document.getElementById('historyPreviewContent');
      const zh = currentLang === 'zh';
      const title = document.getElementById('historyPreviewTitle');
      title.textContent = zh ? '历史预览 · 只读' : 'History preview · Read only';
      historyClose.textContent = zh ? '关闭' : 'Close';
      historyRestore.textContent = zh ? '恢复会话' : 'Restore session';
      historyRestore.disabled = true;
      content.textContent = zh ? '正在读取…' : 'Loading…';
      historyDialog.showModal();
      try {
        const query = new URLSearchParams({ history_id: historyId });
        const res = await fetch(API_BASE + '/api/history/preview?' + query, {cache: 'no-store'});
        const data = await res.json();
        if (!historyDialog.open || number !== previewNumber) return;
        if (!res.ok || data.code !== 200) throw new Error(data.msg || res.status);
        const lines = data.conversation_history.map(m => {
          const name = m.role === 'user' ? (zh ? '用户' : 'User') : 'SEAgent';
          return name + '\n' + m.content;
        });
        content.textContent = lines.join('\n\n');
        const details = document.createElement('pre');
        details.textContent = JSON.stringify(data.built_json, null, 2);
        content.append(details);
        content.scrollTop = 0;
        historyRestore.disabled = false;
        historyRestore.onclick = () => {
          historyDialog.close();
          restoreHistory(historyId);
        };
      } catch (error) {
        if (number === previewNumber) content.textContent = I18N[currentLang].restoreFailed + error.message;
      }
    }

    async function restoreHistory(historyId) {
      if (isSending || restoringSession || trialEnded) return;
      if (!historyId && !confirmLeavingReview()) return;
      const leavingDraft = !historyId && hasUnarchivedDraft();
      if (leavingDraft || messageInput.value) {
        const warning = leavingDraft
          ? ['返回后将无法从历史记录找回当前未归档的草稿，未发送的文字也会清空。继续返回？',
             'This unarchived draft cannot be reopened from history. Unsent text will also be cleared. Return?']
          : ['切换会话将清空尚未发送的文字。继续切换？', 'Switch sessions and discard unsent text?'];
        if (!confirm(warning[currentLang === 'zh' ? 0 : 1])) return;
      }
      const generation = ++sessionGeneration;
      window.sessionGeneration = generation;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      await cancelVoiceActivity();
      if (generation !== sessionGeneration) return;
      currentAbortController = new AbortController();
      try {
        const res = await fetch(API_BASE + (historyId ? '/api/history/load' : '/api/session/resume'), {
          method: 'POST', headers: sessionHeaders(),
          body: JSON.stringify({ history_id: historyId, session_id: sessionId, open_separately: true,
            expected_slot_version: historyId ? undefined : displayedVersion() }),
          signal: currentAbortController.signal,
        });
        const data = await res.json();
        if (generation !== sessionGeneration) return;
        if (!res.ok || !data.session_id || !data.ui_state) {
          if (data.error === 'DraftVersionChanged') {
            if (managedTrial) await reconcileSelection();
            else await refreshSessionStateAfterReload();
            if (!trialEnded && !restoringSession) addMessage('bot', currentLang === 'zh'
              ? '草稿已有更新，未返回原会话。请核对最新内容。'
              : 'The draft changed. Review the latest details before returning.');
            return;
          }
          if (data.error === 'HistorySavePending') {
            showStorageNotice(data);
            return;
          }
          if (managedTrial && (data.error === 'SessionChanged' || res.status >= 500)) {
            await reconcileSelection();
            return;
          }
          alert(I18N[currentLang].restoreFailed + (data.msg || res.status));
          return;
        }
        if (Number.isSafeInteger(data.session_epoch)) trialEpoch = data.session_epoch;
        selectSession(data.session_id, data.can_return);
        composerAsrRequest = null;
        messageInput.value = '';
        workspace.reset(currentLang);
        messageContainer.replaceChildren();
        const history = data.conversation_history || data.history || [];
        for (const msg of history) addMessage(msg.role, msg.content, { archiveTitles: msg.archive_titles });
        if (!history.length) addWelcomeMessage();
        updateSidebar(data);
        if (historyId && data.ui_state.read_only) addMessage('bot', I18N[currentLang].historyLoadedReadOnly);
        document.getElementById('historyList').style.display = 'none';
      } catch (error) {
        if (error.name !== 'AbortError' && generation === sessionGeneration) {
          if (managedTrial) await reconcileSelection();
          else alert(I18N[currentLang].restoreNetError);
        }
      } finally {
        if (generation === sessionGeneration) {
          isSending = false;
          currentAbortController = null;
          applyInteractionState(currentActions, currentReadOnly);
        }
      }
    }

    function showStorageNotice(data) {
      const zh = currentLang === 'zh';
      if (data.archive_review_id) {
        addMessage('bot', zh
          ? `工单 ${data.archive_review_id} 已生成文件，归档尚未确认。请联系管理员核查，勿重复发布。`
          : `Order ${data.archive_review_id} was written but archiving is unconfirmed. Ask an administrator to review it. Do not publish again.`);
      } else if (data.history_pending) {
        addMessage('bot', zh
          ? '工单已归档，对话历史尚未保存。请保留当前会话，稍后刷新页面补存，无需重新发布。'
          : 'Order archived. Conversation history was not saved. Keep this session and refresh later to retry saving. Do not publish again.');
      }
    }

    function sessionHeaders() {
      const headers = { ...adminHeaders, 'Content-Type': 'application/json' };
      if (managedTrial && trialEpoch !== null) headers['X-Trial-Session-Epoch'] = String(trialEpoch);
      return headers;
    }

    function newOperationId() {
      return Array.from(crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, '0')).join('');
    }

    async function sendMessage(msg, options = {}) {
      // Issue #31: isSending 防重发送
      if (trialEnded || restoringSession || isSending || !msg.trim() || isDone) return;
      const source = options.source || 'text';
      const payload = { session_id: sessionId, message: msg, source, language: currentLang };
      if (source === 'option_card') payload.option_menu_id = options.menuId;
      if (source === 'unit_card') payload.unit_card_draft_id = options.draftId;
      if (managedTrial && options.asrRequestId) payload.asr_request_id = options.asrRequestId;
      const signature = JSON.stringify(payload);
      if (!publicationUncertain && lastResponseData?.publication_token) {
        payload.publication_token = lastResponseData.publication_token;
      }
      const retry = retryTurn?.signature === signature && retryTurn.generation === sessionGeneration;
      if (retry && retryTurn.token) payload.publication_token = retryTurn.token;
      const sentVersion = retry ? retryTurn.version : displayedVersion();
      if (sessionId && Number.isSafeInteger(sentVersion)) payload.expected_slot_version = sentVersion;
      payload.client_turn_id = retry ? retryTurn.id : newOperationId();
      retryTurn = null;
      composerRevision++;
      const submittedComposer = options.fromComposer && messageInput.value === msg;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      const mySeq = ++currentRequestSeq;
      const myGen = sessionGeneration;
      currentAbortController = new AbortController();
      const submittedBubble = addMessage('user', msg);
      // Typed confirmations and the publish button use the same reviewed draft.
      const confirming = Boolean(payload.publication_token && lastResponseData?.ui_state?.phase === 'confirming');
      if (confirming) {
        resetBtn.disabled = true;
        try {
          sessionStorage.setItem(receiptKey, JSON.stringify({ sid: payload.session_id, turn: payload.client_turn_id }));
        } catch {}
      }
      let checkReceipt = false;
      function keepForRetry() {
        if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;
        publicationUncertain = true;
        if (confirming) {
          checkReceipt = true;
          return;
        }
        retryTurn = { signature, version: sentVersion, generation: myGen, id: payload.client_turn_id, token: payload.publication_token };
        submittedBubble?.remove();
        if (!options.selection && !messageInput.value) {
          messageInput.value = msg;
          composerAsrRequest = options.asrRequestId || null;
          workspace.resizeComposer();
        }
      }

      let data = {};
      try {
        const res = await fetch(API_BASE + '/api/chat', {
          method: 'POST',
          headers: sessionHeaders(),
          body: JSON.stringify(payload),
          signal: currentAbortController.signal,
        });

        if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;

        let rawText = '';
        try {
          rawText = await res.text();
        } catch (e) {
          if (e.name === "AbortError" || myGen !== sessionGeneration) return;
          keepForRetry();
          reportTrialUsage("conversation_response_error");
          addMessage('bot', `响应读取失败 (HTTP ${res.status})`);
          return;
        }

        if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;

        try {
          data = JSON.parse(rawText);
        } catch (e) {
          keepForRetry();
          reportTrialUsage("conversation_response_error");
          addMessage('bot', `服务响应非标准格式 (HTTP ${res.status})`);
          return;
        }

        if (!res.ok || data.ok === false || (data.code && data.code !== 200)) {
          if (managedTrial && data.error === 'SessionChanged') {
            submittedBubble?.remove();
            await reconcileSelection();
            return;
          }
          if (data.error === 'ArchiveReviewRequired') {
            publicationUncertain = true;
            submittedBubble?.remove();
            await refreshSessionStateAfterReload();
            if (myGen === sessionGeneration && !lastResponseData?.archive_review_id) showStorageNotice(data);
            return;
          }
          if (data.error === 'WarningsChanged') {
            publicationUncertain = true;
            submittedBubble?.remove();
            await refreshSessionStateAfterReload();
            if (myGen === sessionGeneration) addMessage('bot', currentLang === 'zh'
              ? '未忽略警告。请核对最新风险后重新确认，如未能更新请刷新页面。'
              : 'No warning was acknowledged. Review the latest risks and try again. Reload if needed.');
            return;
          }
          if (data.error === 'RetryDraftChanged' || data.error === 'DraftVersionChanged') {
            submittedBubble?.remove();
            await refreshSessionStateAfterReload();
            if (myGen !== sessionGeneration) return;
            if (source === 'option_card') {
              addMessage('bot', currentLang === 'zh' ? '候选列表已更新，请重新选择。' : 'The options changed. Please select again.');
              return;
            }
            if (source === 'unit_card') {
              addMessage('bot', currentLang === 'zh' ? '草稿已更新，请查看当前候选并重新选择机号。'
                : 'The draft changed. Review the current candidates and select a unit again.');
              return;
            }
            addMessage('bot', currentLang === 'zh'
              ? '草稿已变化，本次操作未执行。请核对最新参数后再决定是否发送。'
              : 'The draft changed. This operation was skipped. Review the latest details before sending.');
            return;
          }
          if (data.error === 'DraftChanged') {
            publicationUncertain = true;
            submittedBubble?.remove();
            await refreshSessionStateAfterReload();
            if (myGen !== sessionGeneration) return;
            addMessage('bot', currentLang === 'zh'
              ? '未发布。请核对最新任务参数后重新确认，如未能更新请刷新页面。'
              : 'Not published. Check the latest parameters and confirm again. Reload if necessary.');
            return;
          }
          if (res.status === 429 || res.status >= 500 || data.retryable) keepForRetry();
          const errMsg = data.msg || data.message || '请求处理异常';
          const reqId = data.request_id ? ` [request_id: ${data.request_id}]` : '';
          const retryHint = data.retryable ? ' (可尝试重试)' : '';
          addMessage('bot', `⛔ 错误 (${data.error || 'ServerErr'}): ${errMsg}${reqId}${retryHint}`);
          return;
        }

        if (Number.isSafeInteger(data.session_epoch)) trialEpoch = data.session_epoch;
        if (managedTrial && data.selection_changed) {
          submittedBubble?.remove();
          if (submittedComposer && messageInput.value === msg) messageInput.value = '';
          await reconcileSelection();
          if (data.ros2_control) {
            if (!trialEnded && data.reply) addMessage('bot', (currentLang === 'zh'
              ? '原会话控制回执 · ' : 'Previous conversation · ') + data.reply);
            return;
          }
          if (data.draft_updated) {
            if (myGen === sessionGeneration && !trialEnded) addMessage('bot', currentLang === 'zh'
              ? '编辑已在原会话生效。当前会话已切换，请核对最新内容。'
              : 'Your edit took effect in the previous conversation. Check the current conversation.');
            return;
          }
          if (!trialEnded && data.history_pending) showStorageNotice(data);
          // A delayed reply belongs to the original conversation. Its dispatch
          // snapshot may already be obsolete, and a draft task ID proves nothing.
          if (data.archive_review_id) {
            if (!trialEnded) showStorageNotice(data);
            return;
          }
          const order = data.final_json?.intent_id;
          if (myGen === sessionGeneration && !trialEnded) {
            const archived = order && (data.ui_state?.phase === 'done' || data.done === true);
            addMessage('bot', archived
              ? (currentLang === 'zh' ? `原会话工单 ${order} 已归档，请查看该工单的最新下发状态，勿重复发布。`
                : `Order ${order} was archived in the previous conversation. Check its current dispatch status. Do not republish.`)
              : (currentLang === 'zh' ? '会话已切换，请核对原会话处理结果。'
                : 'Conversation changed. Check the original conversation for the result.'));
          }
          return;
        }
        if (submittedComposer && messageInput.value === msg) {
          messageInput.value = '';
          composerAsrRequest = null;
          workspace.resizeComposer();
        }
        if (data.catalogue_only) {
          addMessage('bot', data.reply);
          return;
        }
        if (data.session_id) {
          if (sessionId && sessionId !== data.session_id) {
            workspace.reset(currentLang);
            messageContainer.replaceChildren();
            addMessage('user', msg);
          }
          selectSession(data.session_id, data.can_return);
        }

        if (data.replayed && Array.isArray(data.history) && data.history.length) {
          messageContainer.replaceChildren();
          for (const entry of data.history) addMessage(entry.role, entry.content, { archiveTitles: entry.archive_titles });
          if (data.ros2_control && data.reply && data.history.at(-1)?.content !== data.reply) {
            addMessage('bot', (currentLang === 'zh' ? '原请求回执 · ' : 'Original receipt · ') + data.reply);
          }
        } else if (data.reply) {
          addMessage('bot', data.reply, { archiveTitles: data.archive_titles });
        }

        const phase = data.ui_state ? data.ui_state.phase : (data.done ? 'done' : null);
        if (phase === 'done' && !data.rejected) {
          if (data.final_json && data.newly_archived === true && !data.replayed && !data.archive_review_id) {
            // Older workers may return a short acknowledgement without a
            // structured receipt. Preserve its verified order reference.
            if (!data.archive_titles && data.final_json.intent_id) {
              addMessage('bot', (currentLang === 'zh' ? '工单编号 ' : 'Order ID ') + data.final_json.intent_id, { kind: 'system' });
            }
            if (managedTrial && data.ros2_dispatch?.state === "SCHEDULED" && data.final_json.intent_id) {
              const jump = document.createElement("a");
              const query = new URLSearchParams({ intent_id: data.final_json.intent_id });
              jump.className = "trial-plan-link";
              jump.href = `${API_BASE}/dashboard?${query}#trialPlans`;
              jump.textContent = currentLang === "zh" ? "查看计划工单及到点复检" : "Open the scheduled work order";
              messageContainer.append(jump);
            }
          }
        } else if (data.rejected || phase === 'rejected') {
          addMessage('bot', I18N[currentLang].taskRejectedMsg);
        }

        updateSidebar(data, 'reply');
      } catch (err) {
        if (err.name === 'AbortError' || myGen !== sessionGeneration) return;
        keepForRetry();
        reportTrialUsage("conversation_network_error");
        addMessage('bot', I18N[currentLang].networkError);
      } finally {
        if (mySeq === currentRequestSeq && myGen === sessionGeneration) {
          isSending = false;
          currentAbortController = null;
          if (checkReceipt && !trialEnded) {
            publicationLookup = { sid: payload.session_id, turn: payload.client_turn_id };
            restoringSession = true;
            document.getElementById('historyBtn').disabled = true;
            applyInteractionState(currentActions, currentReadOnly);
            await restoreSessionFromStorage();
          }
          if (confirming) {
            if (!checkReceipt) clearPublicationLookup();
            resetBtn.disabled = trialEnded || restoringSession;
          }
          applyInteractionState(currentActions, currentReadOnly);
          messageInput.focus();
        }
      }
    }

    function selectSession(id, canReturn = false) {
      sessionId = id;
      replacementVersion = null;
      historyReturn.hidden = !canReturn;
      try {
        if (id) localStorage.setItem(sessionStorageKey, id);
        else localStorage.removeItem(sessionStorageKey);
      } catch {}
    }

    function clearPublicationLookup() {
      publicationLookup = null;
      try { sessionStorage.removeItem(receiptKey); } catch {}
    }

    async function checkPublication() {
      const { sid, turn } = publicationLookup;
      const query = new URLSearchParams({ session_id: sid, publication_turn_id: turn, receipt_only: '1' });
      const res = await fetch(API_BASE + '/api/session/state?' + query, {
        cache: 'no-store', priority: 'high', signal: AbortSignal.timeout(5000),
      });
      const data = await res.json();
      if (res.status === 503 && data.error === 'SessionBusy') return false;
      if (!res.ok || !data.ok) throw new Error('Publication lookup failed');
      publicationLookup.order = data.intent_id;
      publicationLookup.review = data.archive_review_id;
      return true;
    }

    function finishStartup() {
      if (publicationLookup) {
        const order = publicationLookup.order;
        if (publicationLookup.review) {
          if (lastResponseData?.archive_review_id !== publicationLookup.review) {
            showStorageNotice({ archive_review_id: publicationLookup.review });
          }
        } else if (order) {
          addMessage('bot', currentLang === 'zh'
            ? `本次发布的工单 ${order} 已归档，请勿重复发布。`
            : `Your submitted order ${order} was archived. Do not publish again.`);
        } else if (publicationLookup.sid !== sessionId || !lastResponseData?.archive_review_id) {
          addMessage('bot', currentLang === 'zh'
            ? '未能核实本次发布结果，请核对历史工单或联系管理员，勿重复发布。'
            : 'This publication could not be verified. Check the order history or contact an administrator before retrying.');
        }
        clearPublicationLookup();
      }
      restoringSession = false;
      resetBtn.disabled = trialEnded;
      document.getElementById('historyBtn').disabled = trialEnded;
      applyInteractionState(currentActions, currentReadOnly);
      if (voiceEnabled && !trialAsrAvailable) setAsrStatus(I18N[currentLang].trialVoiceUnavailable);
    }

    function startEmptySession() {
      if (trialEnded) return;
      selectSession(null);
      publicationUncertain = false;
      applyInteractionState(RESET_ACTIONS, false);
      messageContainer.replaceChildren();
      addWelcomeMessage();
      finishStartup();
    }

    async function requestReset(id, expected = null, version = displayedVersion()) {
      pendingReset ??= newOperationId();
      const res = await fetch(API_BASE + (id ? '/api/reset' : '/_trial/session/new'), {
        method: 'POST', headers: sessionHeaders(), signal: AbortSignal.timeout(15000),
        body: JSON.stringify({ session_id: id, expected_session_id: expected, preserve_return: true,
          expected_slot_version: id && Number.isSafeInteger(version) ? version : undefined, client_reset_id: pendingReset }),
      });
      const data = await res.json();
      if (data.error === 'HistorySavePending') {
        pendingReset = null;
        throw new DOMException(data.msg, 'HistorySavePending');
      }
      if (data.error === 'DraftVersionChanged') {
        pendingReset = null;
        throw new DOMException(data.msg, 'DraftVersionChanged');
      }
      if (managedTrial && res.status === 409 && data.error === 'SessionChanged') {
        pendingReset = null;
        throw new DOMException(data.msg, 'SessionChanged');
      }
      if (!res.ok || data.ok !== true || data.reset !== true) throw new Error(data.msg || String(res.status));
      if (Number.isSafeInteger(data.session_epoch)) trialEpoch = data.session_epoch;
      pendingReset = null;
      return data.can_return && data.session_id ? data : null;
    }

    async function chooseNewSession() {
      if (trialEnded) return;
      messageContainer.replaceChildren();
      try {
        if (managedTrial) {
          pendingReset = null;
          await requestReset(null, recoverySessionId);
        }
        startEmptySession();
      } catch (error) {
        if (error.name === 'SessionChanged') return reconcileSelection();
        if (!trialEnded) offerSessionRecovery(true);
      }
    }

    function offerSessionRecovery(unverified = false) {
      const zh = currentLang === 'zh';
      const panel = document.createElement('section');
      panel.setAttribute('role', 'alert');
      const message = document.createElement('p');
      message.textContent = zh
        ? '暂时无法恢复上次会话。已保留输入内容，请重试或选择新会话后再发送。'
        : 'Unable to restore your session. Your input is preserved. Retry or start a new session before sending.';
      if (unverified) message.textContent = zh
        ? '暂时无法核对原会话，未切换。请先重试恢复，核对草稿后可重新开始。'
        : 'The original session could not be verified. Retry restore and review your draft before restarting.';
      panel.append(message);
      for (const [id, label, action] of [
        ['retryRestore', zh ? '重新恢复' : 'Retry restore', restoreSessionFromStorage],
        ['startEmptySession', zh ? '开始新会话' : 'Start new session', chooseNewSession],
      ]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.id = id;
        button.textContent = label;
        button.onclick = action;
        panel.append(button);
      }
      messageContainer.replaceChildren(panel);
    }

    async function reconcileSelection() {
      restoringSession = true;
      resetBtn.disabled = true;
      document.getElementById('historyBtn').disabled = true;
      selectSession(null);
      lastResponseData = null;
      composerAsrRequest = null;
      retryTurn = null;
      workspace.reset(currentLang);
      await restoreSessionFromStorage();
      if (!trialEnded && !restoringSession) {
        addMessage('bot', currentLang === 'zh'
          ? '会话选择已重新核对，请确认当前内容后再继续。'
          : 'Session selection refreshed. Check the current conversation before continuing.');
      }
    }

    async function readTrialSelection() {
      const response = await fetch(API_BASE + '/_trial/status', { cache: 'no-store', priority: 'high', signal: AbortSignal.timeout(9000) });
      if (!response.ok) throw new Error('Trial status unavailable');
      return response.json();
    }

    async function restoreSessionFromStorage() {
      const generation = sessionGeneration;
      messageContainer.replaceChildren();
      let timeouts = 0;
      // A real model turn can hold the lock for more than ten seconds.
      const maxRestoreAttempts = 12;
      for (let attempt = 0; attempt < maxRestoreAttempts; attempt++) {
        if (trialEnded || generation !== sessionGeneration) return;
        try {
          if (await restoreOnce()) return;
        } catch (error) {
          if (error.name === 'TimeoutError' && ++timeouts < 2) continue;
          if (error.name !== 'SessionChanged') break;
        }
        messageContainer.textContent = currentLang === 'zh' ? '正在等待会话更新…' : 'Waiting for the conversation to update…';
        await new Promise(resolve => setTimeout(resolve, 350));
      }
      if (!trialEnded && generation === sessionGeneration) offerSessionRecovery();
    }

    async function restoreOnce() {
      let savedSid = null;
      if (managedTrial) {
        const trial = await readTrialSelection();
        if (trialEnded) return true;
        trialEpoch = Number.isSafeInteger(trial.session_epoch) ? trial.session_epoch : null;
        pendingReset = trial.pending_reset_id || null;
        savedSid = trial.session_id;
        if (savedSid !== null && (typeof savedSid !== 'string' || !savedSid.trim())) throw new Error('Invalid trial session');
        if (voiceEnabled !== (trial.voice_enabled !== false)) {
          configureVoice(trial.voice_enabled !== false);
          workspace.setLanguage(currentLang);
        }
        if (typeof trial.asr_available === 'boolean') trialAsrAvailable = trial.asr_available;
        recoverySessionId = savedSid;
        if (pendingReset && savedSid) {
          try { savedSid = (await requestReset(savedSid, null, trial.pending_reset_version ?? null))?.session_id ?? null; }
          catch (error) {
            if (error.name !== 'DraftVersionChanged') throw error;
            return false;
          }
        }
      } else {
        try { savedSid = localStorage.getItem(sessionStorageKey); } catch {}
      }
      if (publicationLookup && !await checkPublication()) return false;
      if (trialEnded) return true;
      if (!savedSid) {
        startEmptySession();
        return true;
      }
      const res = await fetch(API_BASE + '/api/session/state?restore=1&session_id=' + encodeURIComponent(savedSid), {
        cache: 'no-store', priority: 'high', signal: AbortSignal.timeout(5000),
      });
      const data = await res.json();
      if (trialEnded) return true;
      if (res.status === 503 && data.error === 'SessionBusy') return false;
      if (!res.ok || data.ok !== true) throw new Error('Invalid session response');
      if (managedTrial) {
        const latest = await readTrialSelection();
        if (trialEnded) return true;
        if (latest.session_id !== savedSid || latest.pending_reset_id ||
            (latest.session_epoch ?? null) !== trialEpoch) return false;
      }
      if (data.exists === false) {
        if (managedTrial) offerSessionRecovery();
        else startEmptySession();
        return true;
      }
      if (data.exists !== true || data.session_id !== savedSid || !data.ui_state || !Array.isArray(data.history)) {
        throw new Error('Incomplete session snapshot');
      }
      for (const m of data.history) addMessage(m.role, m.content, { archiveTitles: m.archive_titles });
      if (!data.history.length) addWelcomeMessage();
      const order = data.final_json?.intent_id;
      if (!publicationLookup && !data.archive_review_id && order && data.ui_state.phase === 'done') {
        addMessage('bot', currentLang === 'zh'
          ? `工单 ${order} 已归档，请勿重复发布。`
          : `Order ${order} was archived. Do not publish again.`);
      }
      removeReloadNotificationBubbles();
      updateSidebar(data);
      selectSession(savedSid, data.can_return);
      finishStartup();
      return true;
    }

    function confirmLeavingReview() {
      const id = lastResponseData?.archive_review_id;
      return !id || confirm(currentLang === 'zh'
        ? `工单 ${id} 仍待核查。请记下工单号并联系管理员，勿重复发布。确认离开？`
        : `Order ${id} needs review. Save its ID and contact an administrator. Leave without republishing?`);
    }

    function hasUnarchivedDraft() {
      const ui = lastResponseData?.ui_state;
      return ui && !ui.read_only && ui.phase !== 'done' &&
        (ui.phase === 'confirming' || ui.task_type_key || ui.task_id ||
         ui.slots?.some(slot => slot.status !== 'missing'));
    }

    function confirmRestart() {
      if (lastResponseData?.archive_review_id) return confirmLeavingReview();
      const draft = hasUnarchivedDraft();
      if (!draft && !messageInput.value) return true;
      const warning = draft
        ? ['重新开始将清除当前未归档的草稿和未发送的文字，无法从历史记录找回。确认重新开始？',
           'Restarting discards this unarchived draft and unsent text. They cannot be recovered from history. Restart?']
        : ['重新开始将清空未发送的文字。确认重新开始？', 'Restart and discard unsent text?'];
      return confirm(warning[currentLang === 'zh' ? 0 : 1]);
    }

    async function reset() {
      if (restoringSession || trialEnded || resetBtn.disabled || !confirmRestart()) return false;
      resetBtn.disabled = true;
      window.reset = reset;
      cancelActiveRequest();
      sessionGeneration++;
      composerAsrRequest = null;
      window.sessionGeneration = sessionGeneration;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      await cancelVoiceActivity();
      const resetSessionId = sessionId;

      let replacement = null;
      if (resetSessionId || managedTrial) {
        try {
          replacement = await requestReset(resetSessionId);
        } catch (err) {
          if (err.name === 'SessionChanged') {
            isSending = false;
            await reconcileSelection();
            return false;
          }
          if (err.name === 'DraftVersionChanged') {
            isSending = false;
            await reconcileSelection();
            if (!trialEnded && !restoringSession) addMessage('bot', currentLang === 'zh'
              ? '草稿已有更新，未清除。请核对最新内容后再决定是否重新开始。'
              : 'The draft changed. Nothing was cleared. Review the changes before restarting.');
            return false;
          }
          if (err.name === 'HistorySavePending') {
            isSending = false;
            resetBtn.disabled = trialEnded;
            applyInteractionState(currentActions, currentReadOnly);
            showStorageNotice({ history_pending: true });
            return false;
          }
          console.error('Reset failed', err);
          // The worker may have rotated the id. Only retry or reload until we know the outcome.
          resetBtn.disabled = trialEnded;
          applyInteractionState(currentActions, currentReadOnly);
          addMessage('bot', I18N[currentLang].resetFailed);
          return false;
        }
      }

      pendingReset = null;
      resetBtn.disabled = trialEnded;
      selectSession(replacement?.session_id ?? null, Boolean(replacement));
      replacementVersion = replacement?.slot_version ?? null;
      lastResponseData = null;
      publicationUncertain = false;
      trialSession?.then(module => module.showPlannedStart(null, currentLang));
      workspace.reset(currentLang);
      messageContainer.innerHTML = '';
      addWelcomeMessage();
      document.getElementById('taskInfo').innerHTML = '-';
      const phaseWarningsEl = document.getElementById('phaseWarnings');
      if (phaseWarningsEl) phaseWarningsEl.innerHTML = '-';
      const constraintWarningsEl = document.getElementById('constraintWarnings');
      if (constraintWarningsEl) constraintWarningsEl.innerHTML = '-';
      document.getElementById('collectedFields').innerHTML = I18N[currentLang].none;
      document.getElementById('missingFields').innerHTML = '-';
      document.getElementById('resultCard').style.display = 'none';
      document.getElementById('historyList').style.display = 'none';
      messageInput.value = '';

      isSending = false;
      applyInteractionState(RESET_ACTIONS, false);
      if (voiceEnabled && !trialAsrAvailable) setAsrStatus(I18N[currentLang].trialVoiceUnavailable);
      messageInput.focus();
      return true;
    }

    function sendComposerMessage() {
      const asrRequestId = composerAsrRequest;
      return sendMessage(messageInput.value, {
        fromComposer: true, source: asrRequestId ? 'voice' : 'text', asrRequestId,
      });
    }

    messageInput.addEventListener('seagent:composer-replaced', () => {
      if (composerAsrRequest) setAsrStatus('', false);
      composerAsrRequest = null;
      messageInput.dispatchEvent(new Event('input', { bubbles: true }));
    });

    messageInput.addEventListener('beforeinput', () => {
      if (messageInput.selectionStart === 0 && messageInput.selectionEnd === messageInput.value.length) {
        composerAsrRequest = null;
      }
    });
    messageInput.addEventListener('input', () => {
      // Decide on submit using the final payload and session generation. Re-entry can be identical.
      composerRevision++;
      if (!messageInput.value) composerAsrRequest = null;
    });
    sendBtn.addEventListener('click', sendComposerMessage);
    // Issue #31: 改用 keydown，检查 isComposing 防止中文输入法误提交；Shift+Enter 换行
    messageInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendComposerMessage();
      }
    });
    voiceBtn.addEventListener('click', toggleVoiceRecording);
    resetBtn.addEventListener('click', reset);
    messageContainer.addEventListener('click', (event) => {
      const translateButton = event.target.closest('[data-action="translate-message"]');
      if (translateButton && messageContainer.contains(translateButton)) {
        toggleMessageTranslation(translateButton);
      }
    });
    const timePicker = document.getElementById('timePicker');
    const setTimeBtn = document.getElementById('setTimeBtn');
    timePicker.addEventListener('focus', () => {
      isTimePickerEditing = true;
    });
    timePicker.addEventListener('blur', (event) => {
      if (event.relatedTarget !== setTimeBtn) {
        isTimePickerEditing = false;
      }
    });
    setTimeBtn.addEventListener('click', setSimulatedTime);
    document.getElementById('historyBtn').addEventListener('click', loadHistoryList);



    window.reset = reset;
    document.addEventListener('seagent:trial-ended', () => {
      trialEnded = true;
      sessionGeneration++;
      historyDialog.close();
      cancelActiveRequest();
      cancelVoiceActivity();
    });
    window.restoreHistory = restoreHistory;
    window.sendMessage = sendMessage;
    window.updateSidebar = updateSidebar;
    window.applyInteractionState = applyInteractionState;

    updateLanguage();
    resetBtn.disabled = true;
    applyInteractionState(RESET_ACTIONS, false);
    document.getElementById('historyBtn').disabled = true;
    restoreSessionFromStorage();

    updateSimulatedTime(true);
    if (timeUpdateInterval) clearInterval(timeUpdateInterval);
    timeUpdateInterval = setInterval(() => updateSimulatedTime(false), 1000);
    // internal_beta disables hot reload for the entire trial worker lifetime.
    if (!managedTrial) startReloadEventPolling();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initFrontend);
  } else {
    initFrontend();
  }
})();
