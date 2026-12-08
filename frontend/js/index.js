(function () {
  if (window.__seagentFrontendInitialized) return;
  window.__seagentFrontendInitialized = true;

  function initFrontend() {
    const fetch = (...args) => window.SEAgentAuth.fetch(...args);
    // 动态检测 API 基础路径（兼容 Jupyter Proxy 代理访问）
    const API_BASE = (() => {
      const path = window.location.pathname;
      // 匹配 /jupyter/proxy/8890/ 或 /proxy/8890/ 等代理路径
      const proxyMatch = path.match(/^(.*\/proxy\/\d+)\/?/);
      return proxyMatch ? proxyMatch[1] : '';
    })();

    let sessionId = null;
    let isDone = false;
    // Issue #31: 并发请求防重控制
    let isSending = false;
    let currentRequestSeq = 0;
    let currentAbortController = null;
    let asrAbortController = null;
    let sessionGeneration = 0;
    window.sessionGeneration = sessionGeneration;
    let currentActions = { can_send: true };
    let currentReadOnly = false;
    let currentDecisionCard = null;
    let currentDecisionState = null;
    let timeUpdateInterval = null;
    let isTimePickerEditing = false;
    let lastReloadEventId = 0;
    let reloadPollTimer = null;
    let isReloadPollInFlight = false;
    let reloadStateRequestSeq = 0;


    const messageContainer = document.getElementById('messages');
    const messageInput = document.getElementById('messageInput');
    const voiceBtn = document.getElementById('voiceBtn');
    const asrPanel = document.getElementById('asrPanel');
    const sendBtn = document.getElementById('sendBtn');
    const resetBtn = document.getElementById('resetBtn');

    let mediaStream = null;
    let audioContext = null;
    let recorderSource = null;
    let recorderProcessor = null;
    let recordedChunks = [];
    let recordingSampleRate = 16000;
    let isRecording = false;
    let isStartingVoice = false;

    const RESET_ACTIONS = Object.freeze({
      can_send: true,
      can_modify: true,
      can_confirm: false,
      can_ignore_soft_warning: false,
      can_publish: false,
      can_cancel: true,
    });

    // --- i18n configurations ---
    let currentLang = window.SEAgentLanguage?.get?.() || 'zh';
    let lastResponseData = null;
    let lastHistoryRecords = null;
    let lastAsrPanelState = null;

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
        archivedWorksheetJson: "归档工作单 JSON",
        history: "历史记录",
        historyBtn: "查看历史",
        resetBtn: "重新开始",
        inputPlaceholder: "描述您的水下任务...",
        voiceBtn: "语音",
        voiceStop: "停止",
        sendBtn: "发送",
        none: "暂无",
        allCollected: "✅ 所有必填字段已齐全",
        transTranslate: "翻译",
        transOriginal: "显示原文",
        transTranslating: "翻译中…",
        transFailed: "翻译失败",
        transNetError: "网络错误",
        transRetrying: "翻译重试中...",
        transFallback: "⚠️ 翻译质量不佳，显示原文",
        historyTitle: "历史记录",
        historyNone: "暂无历史记录",
        historyLoadedReadOnly: "📜 已加载历史任务记录（只读模式）。如需创建新任务，请点击\"重新开始\"。",
        taskConfirmMsg: "✅ 信息收集完成，当前为【立即执行任务】，任务已生成并下发。",
        taskPlanMsg: "✅ 信息收集完成，当前为【未来规划任务】，已加入计划池。",
        taskCancelMsg: "任务已取消。如需重新规划，请重新开始。",
        taskRejectedMsg: "⚠️ 任务已被拒绝，请修改参数后重新开始。",
        taskSuccessMsg: "归档工作单字段",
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
        voiceNotSupport: "当前浏览器不支持麦克风录音",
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
        resetFailed: "重新开始失败，当前会话已保留，请重试。",
        emergencyBadge: "紧急",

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
        archivedWorksheetJson: "Archived worksheet JSON",
        history: "History",
        historyBtn: "View History",
        resetBtn: "Restart",
        inputPlaceholder: "Describe your underwater task...",
        voiceBtn: "Voice",
        voiceStop: "Stop",
        sendBtn: "Send",
        none: "None",
        allCollected: "✅ All required fields collected",
        transTranslate: "Translate",
        transOriginal: "Show original",
        transTranslating: "Translating…",
        transFailed: "Translation failed",
        transNetError: "Network error",
        transRetrying: "Retrying translation...",
        transFallback: "⚠️ Low-quality translation, showing original",
        historyTitle: "History",
        historyNone: "No history records",
        historyLoadedReadOnly: "📜 History task loaded (Read-Only). Click 'Restart' to create a new task.",
        taskConfirmMsg: "✅ Information collection complete, executing task immediately, task generated and dispatched.",
        taskPlanMsg: "✅ Information collection complete, task planned for future, added to the planning pool.",
        taskCancelMsg: "Task cancelled. Click 'Restart' to plan a new one.",
        taskRejectedMsg: "⚠️ Task rejected. Please modify parameters and restart.",
        taskSuccessMsg: "Archived worksheet fields",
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
        voiceNotSupport: "Microphone recording not supported by current browser",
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
        resetFailed: "Restart failed. The current session was preserved; please try again.",
        emergencyBadge: "Emergency",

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
      support_vessel: { zh: "支持船编号", en: "Support Vessel ID" },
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
      "单目水下成像系统": { zh: "单目水下成像系统", en: "Monocular Underwater Imaging System" },
      "双目水下成像系统": { zh: "双目水下成像系统", en: "Binocular Underwater Imaging System" },
      "水下成像系统": { zh: "水下成像系统", en: "Underwater Imaging System" },
      "浑水水下成像系统": { zh: "浑水水下成像系统", en: "Turbid-Water Imaging System" },
      "云台摄像机": { zh: "云台摄像机", en: "Pan-Tilt Camera" },
      "履带模块": { zh: "履带模块", en: "Crawler Module" },
      "前视声呐系统": { zh: "前视声呐系统", en: "Forward-Looking Sonar System" },
      "侧扫声呐系统": { zh: "侧扫声呐系统", en: "Side-Scan Sonar System" },
      "侧扫声呐": { zh: "侧扫声呐", en: "Side-Scan Sonar" },
      "多波束声呐系统": { zh: "多波束声呐系统", en: "Multibeam Sonar System" },
      "多波束测深声呐": { zh: "多波束测深声呐", en: "Multibeam Echosounder" },
      "合成孔径声呐": { zh: "合成孔径声呐", en: "Synthetic Aperture Sonar" },
      "浅地层剖面仪": { zh: "浅地层剖面仪", en: "Sub-Bottom Profiler" },
      "DVL测速系统": { zh: "DVL测速系统", en: "DVL Velocity Log System" },
      "USBL定位系统": { zh: "USBL定位系统", en: "USBL Positioning System" },
      "USBL辅助定位模块": { zh: "USBL辅助定位模块", en: "USBL Auxiliary Positioning Module" },
      "深度计": { zh: "深度计", en: "Depth Gauge" },
      "机械扫描声呐": { zh: "机械扫描声呐", en: "Mechanical Scanning Sonar" },
      "腐蚀检测探头": { zh: "腐蚀检测探头", en: "Corrosion Inspection Probe" },
      "厚度检测传感器": { zh: "厚度检测传感器", en: "Thickness Measurement Sensor" },
      "泄漏检测传感器": { zh: "泄漏检测传感器", en: "Leak Detection Sensor" },
      "水质传感器": { zh: "水质传感器", en: "Water Quality Sensor" },
      "溶解氧传感器": { zh: "溶解氧传感器", en: "Dissolved Oxygen Sensor" },
      "浊度传感器": { zh: "浊度传感器", en: "Turbidity Sensor" },
      "CTD": { zh: "CTD", en: "CTD Sensor" },
      "TSS管缆跟踪系统": { zh: "TSS管缆跟踪系统", en: "TSS Cable/Pipeline Tracking System" },
      "压缆器": { zh: "压缆器", en: "Cable Depressor" },
      "埋深感应装置": { zh: "埋深感应装置", en: "Burial Depth Sensor" },
      "机械切割开沟模块": { zh: "机械切割开沟模块", en: "Mechanical Cutting and Trenching Module" },
      "水下定位信标": { zh: "水下定位信标", en: "Underwater Positioning Beacon" },
      "声学应答器": { zh: "声学应答器", en: "Acoustic Transponder" },
      "海床地质探测设备": { zh: "海床地质探测设备", en: "Seabed Geological Survey Equipment" },
      "管缆外观检测设备": { zh: "管缆外观检测设备", en: "Pipeline Visual Inspection Equipment" },
      "海缆保护施工工具": { zh: "海缆保护施工工具", en: "Subsea Cable Protection Tool" },
      "三维视觉系统": { zh: "三维视觉系统", en: "3D Vision System" },
      "轻型多功能液压机械臂": { zh: "轻型多功能液压机械臂", en: "Light Multifunctional Hydraulic Manipulator" },
      "轻型电液机械臂": { zh: "轻型电液机械臂", en: "Light Electro-Hydraulic Manipulator" },
      "五自由度机械臂": { zh: "五自由度机械臂", en: "5-DOF Manipulator" },
      "机械臂末端夹爪 / 夹具": { zh: "机械臂末端夹爪 / 夹具", en: "Manipulator Gripper / Clamp" },
      "阀门扭矩工具": { zh: "阀门扭矩工具", en: "Valve Torque Tool" },
      "液压飞线插拔工具": { zh: "液压飞线插拔工具", en: "Hydraulic Flying Lead Stabbing Tool" },
      "电气飞线插拔工具": { zh: "电气飞线插拔工具", en: "Electrical Flying Lead Stabbing Tool" },
      "六维力 / 力矩传感器": { zh: "六维力 / 力矩传感器", en: "6-Axis Force / Torque Sensor" },
      "旋转清洗刷": { zh: "旋转清洗刷", en: "Rotary Cleaning Brush" },
      "采样工具": { zh: "采样工具", en: "Sampling Tool" },
      "液压剪切 / 水下锯切工具": { zh: "液压剪切 / 水下锯切工具", en: "Hydraulic Cutter / Subsea Saw" },
      "液压剪切器": { zh: "液压剪切器", en: "Hydraulic Cutter" },
      "液压电缆剪切器": { zh: "液压电缆剪切器", en: "Hydraulic Cable Cutter" },
      "ROV液压热插拔接头": { zh: "ROV液压热插拔接头", en: "ROV Hydraulic Hot Stab" },

      // 标准油田名称（来源：oilfield.yaml）
      "流花11-1油田": { zh: "流花11-1油田", en: "Liuhua 11-1 Oilfield" },
      "陆丰14-8油田": { zh: "陆丰14-8油田", en: "Lufeng 14-8 Oilfield" },
      "文昌16-2油田": { zh: "文昌16-2油田", en: "Wenchang 16-2 Oilfield" },
      "陵水17-2油田": { zh: "陵水17-2油田", en: "Lingshui 17-2 Oilfield" },
      "陵水17-2气田": { zh: "陵水17-2气田", en: "Lingshui 17-2 Gasfield" },
      "蓬莱19-3油田": { zh: "蓬莱19-3油田", en: "Penglai 19-3 Oilfield" },
      "春晓26-1油田": { zh: "春晓26-1油田", en: "Chunxiao 26-1 Oilfield" }
    };

    const langSelectEl = document.getElementById('langSelect');
    if (langSelectEl) {
      langSelectEl.value = currentLang;
      langSelectEl.addEventListener('change', (e) => {
        currentLang = window.SEAgentLanguage?.normalize?.(e.target.value) || (e.target.value === 'en' ? 'en' : 'zh');
        window.SEAgentLanguage?.set?.(currentLang);
        updateLanguage();
      });
    }
    window.SEAgentLanguage?.subscribe?.((lang) => {
      if (lang === currentLang) return;
      currentLang = lang;
      if (langSelectEl) langSelectEl.value = currentLang;
      updateLanguage();
    });

    function updateLanguage() {
      globalThis.window?.SEAgentWorkspace?.setLanguage?.(currentLang);
      if (typeof document !== 'undefined') {
        document.title = currentLang === 'zh'
          ? '水下多智能体任务决策系统 - ROV HUD'
          : 'Underwater Multi-Agent Task Decision System - ROV HUD';
        const brandLabel = currentLang === 'zh' ? 'SEALIEN 深海智人' : 'SEALIEN Deep-Sea Intelligence';
        const brandMarkEl = document.querySelector?.('.brand-mark');
        if (brandMarkEl) brandMarkEl.setAttribute('aria-label', brandLabel);
        const brandImgEl = document.querySelector?.('.brand-mark .brand-logo-img');
        if (brandImgEl) brandImgEl.setAttribute('alt', brandLabel);
      }
      document.getElementById('ui-title').innerText = I18N[currentLang].title;
      document.getElementById('ui-subtitle').innerText = I18N[currentLang].subtitle;
      document.getElementById('title-simtime').innerText = I18N[currentLang].simtime;
      document.getElementById('setTimeBtn').innerText = I18N[currentLang].setBtn;
      document.getElementById('hint-simtime').innerText = I18N[currentLang].simtimeHint +
        (currentLang === 'zh' ? ' · 上海时间 (UTC+08:00)' : ' · Shanghai time (UTC+08:00)');
      document.getElementById('title-curtask').innerText = I18N[currentLang].curtask;
      const statusTitleEl = document.getElementById('title-status');
      if (statusTitleEl) statusTitleEl.innerText = I18N[currentLang].statusTitle;
      const constraintTitleEl = document.getElementById('title-constraints');
      if (constraintTitleEl) constraintTitleEl.innerText = I18N[currentLang].constraintTitle;
      document.getElementById('title-collected').innerText = I18N[currentLang].collected;
      document.getElementById('title-missing').innerText = I18N[currentLang].missing;
      document.getElementById('title-finaljson').innerText = I18N[currentLang].finaljson;
      document.getElementById('title-history').innerText = I18N[currentLang].history;
      document.getElementById('historyBtn').innerText = I18N[currentLang].historyBtn;
      document.getElementById('resetBtn').innerText = I18N[currentLang].resetBtn;

      document.getElementById('messageInput').placeholder = I18N[currentLang].inputPlaceholder;
      if (!isRecording) {
        document.getElementById('voiceBtn').innerText = I18N[currentLang].voiceBtn;
      } else {
        document.getElementById('voiceBtn').innerText = I18N[currentLang].voiceStop;
      }
      document.getElementById('sendBtn').innerText = I18N[currentLang].sendBtn;
      updateVoiceControls();



      if (lastResponseData) {
        updateSidebar(lastResponseData, { origin: 'render' });
      } else {
        document.getElementById('collectedFields').innerHTML = I18N[currentLang].none;
      }

      // 1. 优先实时跟进更新欢迎消息 (直接加载 I18N[currentLang].welcomeMsg，不调用 /api/translate 翻译)
      const welcomeMsgDiv = document.querySelector('.message[data-message-kind="welcome"]');
      if (welcomeMsgDiv) {
        const welcomeContent = I18N[currentLang].welcomeMsg;
        welcomeMsgDiv.setAttribute('data-original', welcomeContent);
        const bubble = welcomeMsgDiv.querySelector('.bubble');
        if (bubble) {
          bubble.innerHTML = renderMessageContent(welcomeContent, 'bot');
        }
        globalThis.window?.SEAgentWorkspace?.renderWelcome?.(welcomeContent, currentLang);
      }

      // 2. 普通对话消息翻译循环（跳过 welcome 类型的消息）
      document.querySelectorAll('.message').forEach(msgDiv => {
        if (msgDiv.dataset.messageKind === 'welcome') {
          return;
        }
        if (msgDiv.classList.contains('preserved-draft-notice')) return;
        if (['streaming', 'streaming-status'].includes(msgDiv.dataset.messageKind)) return;
        const originalText = msgDiv.getAttribute('data-original');
        const btn = msgDiv.querySelector('.msg-translate-bar');
        const bubble = msgDiv.querySelector('.bubble');
        if (originalText && btn && bubble) {
          const hasZh = hasChinese(originalText);
          if (currentLang === 'en' && hasZh) {
            autoTranslateMessage(msgDiv);
          } else {
            msgDiv.translationVersion = (msgDiv.translationVersion || 0) + 1;
            bubble.innerHTML = renderMessageContent(originalText, msgDiv.getAttribute('data-role'));
            btn.innerText = I18N[currentLang].transTranslate;
            btn.setAttribute('data-translation-state', 'idle');
            btn.setAttribute('data-translated', 'false');
          }
        }
      });

      if (currentDecisionCard?.isConnected && lastResponseData?.ui_state) {
        const decisionHost = currentDecisionCard.closest('.message');
        if (decisionHost) {
          renderDecisionCardInBubble(decisionHost, lastResponseData.ui_state);
        }
      }

      document.querySelectorAll('.historical-validation-note').forEach(note => {
        note.textContent = currentLang === 'zh'
          ? '历史校验结果，以当前状态为准'
          : 'Historical validation result. Refer to the current state.';
      });

      document.querySelectorAll('.message').forEach(msgDiv => {
        if (Array.isArray(msgDiv._toolTraces) && msgDiv._toolTraces.length) {
          renderToolTracesInBubble(msgDiv, msgDiv._toolTraces);
        }
      });

      const historyListEl = document.getElementById('historyList');
      if (historyListEl && historyListEl.style.display !== 'none' && Array.isArray(lastHistoryRecords)) {
        renderHistoryList(lastHistoryRecords);
      }
      document.querySelectorAll('.preserved-draft-notice').forEach(noticeEl => {
        const localizedNotice = currentLang === 'zh'
          ? '原草稿已保存到历史记录，所选历史已在新会话中打开。'
          : 'Your previous draft was saved to history. The selected history is open in a new session.';
        noticeEl.setAttribute('data-original', localizedNotice);
        const bubble = noticeEl.querySelector('.bubble');
        if (bubble) {
          bubble.textContent = localizedNotice;
        }
        const draftBtn = noticeEl.querySelector('.session-recovery-btn');
        if (draftBtn) {
          draftBtn.textContent = currentLang === 'zh' ? '打开原草稿' : 'Open previous draft';
        }
      });
      if (asrPanel && asrPanel.classList.contains('visible') && lastAsrPanelState) {
        if (lastAsrPanelState.type === 'normalization') {
          setAsrStatus(renderAsrNormalization(lastAsrPanelState.data, lastAsrPanelState.autoSent), true, lastAsrPanelState);
        } else if (lastAsrPanelState.type === 'i18n' && I18N[currentLang]?.[lastAsrPanelState.key]) {
          setAsrStatus(I18N[currentLang][lastAsrPanelState.key] + (lastAsrPanelState.suffix || ''), true, lastAsrPanelState);
        }
      }

      document.querySelector('.workspace-nav')?.setAttribute(
        'aria-label',
        currentLang === 'zh' ? '工作区' : 'Workspace',
      );
      const ariaLabels = {
        sendBtn: currentLang === 'zh' ? '发送消息' : 'Send message',
        resetBtn: currentLang === 'zh' ? '重新开始对话' : 'Restart conversation',
        historyBtn: currentLang === 'zh' ? '查看历史记录' : 'View history',
        dispatchRetryBtn: currentLang === 'zh' ? '重新下发任务' : 'Re-dispatch task',
        dispatchRefreshBtn: currentLang === 'zh' ? '刷新发送状态' : 'Refresh dispatch status',
        jumpToLatestBtn: currentLang === 'zh' ? '回到最新消息' : 'Jump to latest messages',
        messages: currentLang === 'zh' ? '对话记录' : 'Conversation history',
      };
      Object.entries(ariaLabels).forEach(([id, label]) => {
        document.getElementById(id)?.setAttribute('aria-label', label);
      });
    }

    function hasChinese(text) {
      return /[\u3400-\u4dbf\u4e00-\u9fff]/.test(text);
    }

    /**
     * 校验翻译结果是否为脏数据，与后端 _is_dirty_translation 逻辑保持一致。
     */
    function isDirtyTranslation(targetLang, translated) {
      if (!translated) return true;
      const t = translated.trim();
      if (t.startsWith('{') || t.startsWith('[')) return true;
      if (targetLang === 'English' && /[\u3400-\u4dbf\u4e00-\u9fff]/.test(translated)) return true;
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
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text, target_lang: targetLang }),
          signal: controller.signal
        });
        clearTimeout(timerId);

        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();

        if (data.code === 200 && data.translated_text) {
          // 后端 quality_warning 或前端脏数据校验
          if (data.quality_warning || isDirtyTranslation(targetLang, data.translated_text)) {
            return { translated: data.translated_text, warning: 'low_quality' };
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

    async function autoTranslateMessage(msgDiv) {
      const originalText = msgDiv.getAttribute('data-original');
      const btn = msgDiv.querySelector('.msg-translate-bar');
      const bubble = msgDiv.querySelector('.bubble');
      if (!originalText || !btn || !bubble) return;
      const translationVersion = msgDiv.translationVersion = (msgDiv.translationVersion || 0) + 1;
      const isCurrentTranslation = () => msgDiv.translationVersion === translationVersion &&
        msgDiv.getAttribute('data-original') === originalText && msgDiv.isConnected;

      const cachedTranslation = msgDiv.getAttribute('data-translation-cache');
      const cachedSource = msgDiv.getAttribute('data-translation-source');
      const cachedTarget = msgDiv.getAttribute('data-translation-target');
      if (cachedTranslation && cachedSource === originalText && (!cachedTarget || cachedTarget === 'English')) {
        if (currentLang === 'en') {
          bubble.innerHTML = renderMessageContent(cachedTranslation, msgDiv.getAttribute('data-role'));
          const cachedWarning = msgDiv.getAttribute('data-translation-warning');
          if (cachedWarning === 'low_quality' || isDirtyTranslation('English', cachedTranslation)) {
            btn.innerText = I18N[currentLang].transFallback;
            btn.setAttribute('data-translation-state', 'notice');
            btn.setAttribute('data-translated', 'warn');
          } else {
            btn.innerText = I18N[currentLang].transOriginal;
            btn.setAttribute('data-translation-state', 'idle');
            btn.setAttribute('data-translated', 'true');
          }
        }
        return;
      }

      btn.innerText = I18N[currentLang].transTranslating;
      btn.setAttribute('data-translation-state', 'loading');
      try {
        const { translated, warning } = await fetchTranslation(originalText, 'English');
        // A streaming reply may have replaced the text while translation was in flight.
        if (!isCurrentTranslation()) return;
        msgDiv.setAttribute('data-translation-cache', translated);
        msgDiv.setAttribute('data-translation-source', originalText);
        msgDiv.setAttribute('data-translation-target', 'English');
        msgDiv.setAttribute('data-translation-warning', warning || '');
        if (currentLang === 'en') {
          bubble.innerHTML = renderMessageContent(translated, msgDiv.getAttribute('data-role'));
          if (warning === 'low_quality') {
            btn.innerText = I18N[currentLang].transFallback;
            btn.setAttribute('data-translation-state', 'notice');
            btn.setAttribute('data-translated', 'warn');
          } else {
            btn.innerText = I18N[currentLang].transOriginal;
            btn.setAttribute('data-translation-state', 'idle');
            btn.setAttribute('data-translated', 'true');
          }
        }
      } catch (err) {
        if (!isCurrentTranslation()) return;
        btn.innerText = err.name === 'AbortError'
          ? I18N[currentLang].transNetError
          : I18N[currentLang].transFailed;
        btn.setAttribute('data-translation-state', 'notice');
      }
    }

    async function toggleMessageTranslation(btn) {
      const wrapper = btn.closest('.bubble-wrapper');
      const bubble = wrapper.querySelector('.bubble');
      const messageDiv = btn.closest('.message');
      if (['streaming', 'streaming-status'].includes(messageDiv.dataset.messageKind)) return;
      const originalText = messageDiv.getAttribute('data-original');
      const isTranslated = btn.getAttribute('data-translated');
      const requestedLanguage = currentLang;
      const translationVersion = messageDiv.translationVersion = (messageDiv.translationVersion || 0) + 1;
      const isCurrentTranslation = () => messageDiv.translationVersion === translationVersion &&
        messageDiv.getAttribute('data-original') === originalText && messageDiv.isConnected &&
        currentLang === requestedLanguage;

      if (isTranslated === 'true' || isTranslated === 'warn') {
        // 显示原文
        bubble.innerHTML = renderMessageContent(originalText, messageDiv.getAttribute('data-role'));
        btn.innerText = I18N[currentLang].transTranslate;
        btn.setAttribute('data-translation-state', 'idle');
        btn.setAttribute('data-translated', 'false');
      } else {
        const targetLang = hasChinese(originalText) ? 'English' : 'Chinese';
        btn.innerText = I18N[currentLang].transTranslating;
        btn.setAttribute('data-translation-state', 'loading');
        try {
          const { translated, warning } = await fetchTranslation(originalText, targetLang);
          if (!isCurrentTranslation()) return;
          messageDiv.setAttribute('data-translation-cache', translated);
          messageDiv.setAttribute('data-translation-source', originalText);
          messageDiv.setAttribute('data-translation-target', targetLang);
          messageDiv.setAttribute('data-translation-warning', warning || '');
          bubble.innerHTML = renderMessageContent(translated, messageDiv.getAttribute('data-role'));
          if (warning === 'low_quality') {
            btn.innerText = I18N[currentLang].transFallback;
            btn.setAttribute('data-translation-state', 'notice');
            btn.setAttribute('data-translated', 'warn');
          } else {
            btn.innerText = I18N[currentLang].transOriginal;
            btn.setAttribute('data-translation-state', 'idle');
            btn.setAttribute('data-translated', 'true');
          }
        } catch (err) {
          if (!isCurrentTranslation()) return;
          btn.innerText = err.name === 'AbortError'
            ? I18N[currentLang].transNetError
            : I18N[currentLang].transFailed;
          btn.setAttribute('data-translation-state', 'notice');
        }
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
      if (currentLang === 'en') {
        const meterMatch = valStr.match(/^(-?\d+(?:\.\d+)?)\s*米$/);
        if (meterMatch) return `${meterMatch[1]} m`;
        if (/[北南]纬|[东西]经/.test(valStr) && typeof parseAndFormatCoord === 'function') {
          const coordFmt = parseAndFormatCoord(valStr);
          if (coordFmt) return coordFmt;
        }
      }
      return valStr;
    }

    // Reuse the existing SEALIEN mark for the assistant's decorative avatar.
    const botAvatarHtml = '<img class="bot-avatar-mark" src="static/icons/sealien-mark-white.png" width="18" height="18" alt="" aria-hidden="true">';
    const userAvatarSvg = `
  <svg class="user-avatar-svg" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
    <circle cx="12" cy="8" r="4" />
    <path d="M4 20c0-4 4-5 8-5s8 1 8 5" />
  </svg>`;

    function addMessage(role, content, options = {}) {
      const shouldFollow = !options.restored && (role === 'user' || (globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true));
      if (role === 'user') globalThis.window?.SEAgentWorkspace?.onUserMessage?.();
      const div = document.createElement('div');
      const displayRole = role === 'assistant' ? 'bot' : role;
      div.className = `message ${displayRole}`;
      if (options.kind) {
        div.dataset.messageKind = options.kind;
      }
      const isBot = (role === 'bot' || role === 'assistant');
      const avatarHtml = isBot ? `<div class="avatar">${botAvatarHtml}</div>` : `<div class="avatar">${userAvatarSvg}</div>`;

      div.setAttribute('data-original', content);
      div.setAttribute('data-role', role);

      const renderedContent = renderMessageContent(content, role);

      let translateBtn = '';
      const streamingMessage = ['streaming', 'streaming-status'].includes(options.kind);
      if ((content.trim() || streamingMessage) && options.kind !== 'welcome' && options.kind !== 'system') {
        translateBtn = `<button type="button" class="msg-translate-bar" data-action="translate-message" data-icon="language" data-translation-state="idle"${streamingMessage ? ' hidden disabled' : ''}>${I18N[currentLang].transTranslate}</button>`;
      }

      div.innerHTML = avatarHtml + `<div class="bubble-wrapper" style="display:flex; flex-direction:column; align-items: ${role === 'user' ? 'flex-end' : 'flex-start'};"><div class="bubble">${renderedContent}</div>${translateBtn}</div>`;
      messageContainer.appendChild(div);
      if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
      if (!options.restored) globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);

      if (options.kind !== 'welcome' && currentLang === 'en' && hasChinese(content)) {
        if (!options.preTranslated && options.kind !== 'system' && !streamingMessage) {
          autoTranslateMessage(div);
        }
      }

      return div;
    }

    function addWelcomeMessage() {
      addMessage('bot', I18N[currentLang].welcomeMsg, { kind: 'welcome' });
      globalThis.window?.SEAgentWorkspace?.renderWelcome?.(I18N[currentLang].welcomeMsg, currentLang);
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
      if (!sessionId || isSending) return false;
      const refreshSid = sessionId;
      const refreshGen = sessionGeneration;
      const requestSeq = currentRequestSeq;
      const refreshSeq = ++reloadStateRequestSeq;
      try {
        const res = await fetch(API_BASE + '/api/session/state?session_id=' + encodeURIComponent(refreshSid) + '&refresh_constraints=1' + (currentLang === 'en' ? '&lang=en' : ''));
        const data = await res.json();
        if (refreshSid !== sessionId || refreshGen !== sessionGeneration ||
            requestSeq !== currentRequestSeq || refreshSeq !== reloadStateRequestSeq) return;
        if (res.ok && data.ok && data.exists && data.ui_state) {
          updateSidebar(data, { origin: 'refresh' });
          return true;
        }
      } catch (err) {
        console.warn('Reload session state refresh failed', err);
      }
      return false;
    }

    function appendRecoveryAction(message) {
      const wrapper = message?.querySelector('.bubble-wrapper');
      if (!wrapper || typeof wrapper.appendChild !== 'function' || !sessionId) return;
      const recoverySession = sessionId;
      const recoveryGeneration = sessionGeneration;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'session-recovery-btn';
      button.textContent = currentLang === 'zh' ? '核对当前状态' : 'Check current state';
      button.addEventListener('click', async () => {
        if (isSending || button.disabled || recoverySession !== sessionId || recoveryGeneration !== sessionGeneration) return;
        button.disabled = true;
        button.textContent = currentLang === 'zh' ? '正在核对…' : 'Checking…';
        const refreshed = await refreshSessionStateAfterReload();
        if (recoverySession !== sessionId || recoveryGeneration !== sessionGeneration) return;
        button.disabled = false;
        button.textContent = refreshed
          ? (currentLang === 'zh' ? '状态已更新 · 再次核对' : 'State updated · Check again')
          : (currentLang === 'zh' ? '核对未完成 · 点击重试' : 'Check incomplete · Try again');
      });
      wrapper.appendChild(button);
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

    let reloadEventSource = null;

    function startReloadEventPolling() {
      if (reloadEventSource) {
        try { reloadEventSource.close(); } catch (e) {}
        reloadEventSource = null;
      }
      if (window.EventSource && !window.SEAgentAuth.hasToken()) {
        try {
          reloadEventSource = new EventSource(API_BASE + '/api/dev/reload-events/stream?after=' + encodeURIComponent(lastReloadEventId));
          reloadEventSource.addEventListener('reload', async (e) => {
            try {
              const event = JSON.parse(e.data);
              const eventId = Number(event.event_id || 0);
              if (eventId > lastReloadEventId) {
                lastReloadEventId = eventId;
                if (event.ok) {
                  await refreshSessionStateAfterReload();
                }
              }
              removeReloadNotificationBubbles();
            } catch (err) {
              console.warn('Process reload event failed', err);
            }
          });
          const activeSource = reloadEventSource;
          reloadEventSource.onerror = () => {
            // Native EventSource cannot attach authorization headers. Fall
            // back to authenticated polling on an unavailable stream.
            if (reloadEventSource !== activeSource) return;
            activeSource.close();
            reloadEventSource = null;
            if (!reloadPollTimer) {
              pollReloadEvents();
              reloadPollTimer = setInterval(pollReloadEvents, 2000);
            }
          };
          return;
        } catch (err) {
          console.warn('SSE reload stream failed, fallback to polling', err);
        }
      }

      if (reloadPollTimer) clearInterval(reloadPollTimer);
      pollReloadEvents();
      reloadPollTimer = setInterval(pollReloadEvents, 2000);
    }



    // inline warning SVG for missing fields
    const svgWarning = `
  <svg class="tech-icon warning" style="width:12px; height:12px; margin-right:4px;" viewBox="0 0 24 24">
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
      const canSend = !!currentActions.can_send && !isSending;
      messageInput.disabled = !canSend;
      sendBtn.disabled = !canSend;
      voiceBtn.disabled = !canSend || isStartingVoice || !!asrAbortController;
      isDone = !currentActions.can_send;
      for (const id of ['dispatchRetryBtn', 'dispatchRefreshBtn', 'acknowledgeRuntimeWarningBtn']) {
        const button = document.getElementById(id);
        if (button) button.disabled = isSending ||
          (id === 'acknowledgeRuntimeWarningBtn' && (!canSend || !currentActions.can_acknowledge_runtime_warning));
      }
      refreshConstraintActions();
      globalThis.window?.SEAgentWorkspace?.setInteractionState?.({ isSending, canSend, actions: currentActions, readOnly: currentReadOnly });
    }

    let activeTypewriter = null;

    function cancelActiveRequest() {
      currentRequestSeq += 1;
      if (typeof activeTypewriter !== 'undefined' && activeTypewriter) {
        try { activeTypewriter.cancel(); } catch (e) {}
        activeTypewriter = null;
      }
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
        const zhMatch = str.match(/^([北南])纬\s*(-?\d+(?:\.\d+)?)\s*度[，,\s]+([东西])经\s*(-?\d+(?:\.\d+)?)\s*度$/);
        if (zhMatch) {
          const lat = parseFloat(zhMatch[2]) * (zhMatch[1] === '南' ? -1 : 1);
          const lon = parseFloat(zhMatch[4]) * (zhMatch[3] === '西' ? -1 : 1);
          return formatCoordDisplay(lat, lon);
        }
        const enMatch = str.match(/^(-?\d+(?:\.\d+)?)\s*°\s*([NS])[，,\s]+(-?\d+(?:\.\d+)?)\s*°\s*([EW])$/i);
        if (enMatch) {
          const lat = parseFloat(enMatch[1]) * (enMatch[2].toUpperCase() === 'S' ? -1 : 1);
          const lon = parseFloat(enMatch[3]) * (enMatch[4].toUpperCase() === 'W' ? -1 : 1);
          return formatCoordDisplay(lat, lon);
        }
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

    function renderDispatchStatus(data) {
      const card = document.getElementById('dispatchCard');
      if (!card) return;
      const phase = data.ui_state?.phase || (data.done ? 'done' : data.phase);
      card.hidden = phase !== 'done';
      if (card.hidden) return;
      const dispatch = data.ros2_dispatch || {state: 'UNKNOWN', retry_allowed: false};
      const zh = currentLang === 'zh';
      const ui = data.ui_state || {};
      const review = ui.runtime_execution_review;
      const control = ui.execution_control?.last_control_request || ui.last_control_request || ui.execution_control;
      const labels = {
        SENT: zh ? '已发送，等待机器人遥测确认。' : 'Sent; awaiting robot telemetry confirmation.',
        FAILED: zh ? '任务已保存，发送失败。' : 'Task saved; dispatch failed.',
        UNKNOWN: zh ? '任务已保存，发送结果待核对。' : 'Task saved; dispatch outcome is unknown.',
        SCHEDULED: zh ? '任务已保存，等待计划时间；到期后需人工检查执行条件并下发。' : 'Task saved; when due, manually check execution conditions and dispatch.',
        BLOCKED: zh ? '任务已保存，执行条件未满足。' : 'Task saved; execution conditions are not met.',
        NOT_SENT: zh ? '任务已保存，尚未发送。' : 'Task saved; not sent.',
      };
      document.getElementById('dispatchTitle').textContent = zh ? '任务发送状态' : 'Task dispatch';
      document.getElementById('dispatchStatus').textContent = labels[dispatch.state] || labels.UNKNOWN;
      const localizedDispatchMsg = zh
        ? (dispatch.error || dispatch.message || '')
        : (dispatch.error_en || dispatch.message_en || (dispatch.reason === 'legacy_history'
            ? 'Dispatch outcome was not recorded for this archived task. Please check dispatch records.'
            : (dispatch.error || dispatch.message || '')));
      document.getElementById('dispatchDetail').textContent = [
        !zh && dispatch.state === 'SCHEDULED' && !dispatch.error && !dispatch.error_en && !dispatch.reason ? '' : localizedDispatchMsg,
        data.persistence_warning || '',
      ].filter(Boolean).join(' ');
      let reviewSection = document.getElementById('runtimeExecutionReview');
      if (review) {
        if (!reviewSection) {
          reviewSection = document.createElement('section');
          reviewSection.id = 'runtimeExecutionReview';
          reviewSection.className = 'constraint-group';
          card.appendChild(reviewSection);
        }
        reviewSection.hidden = false;
        reviewSection.replaceChildren();
        const title = document.createElement('h4');
        title.textContent = review.status === 'pending'
          ? (zh ? '执行前风险需要重新确认' : 'Review new risks before execution')
          : review.status === 'blocked_hard'
            ? (zh ? '执行前校验阻断' : 'Execution is blocked by validation')
            : (zh ? '执行前风险确认记录' : 'Pre-execution risk acknowledgement');
        reviewSection.appendChild(title);
        const list = document.createElement('ul');
        for (const violation of review.violations || []) {
          const item = document.createElement('li');
          const loc = localizeViolation(violation, currentLang);
          item.textContent = typeof violation === 'string' ? violation : (loc.message || loc.name || violation.constraint_id || '');
          list.appendChild(item);
        }
        reviewSection.appendChild(list);
        if (review.status === 'pending' && ui.actions?.can_acknowledge_runtime_warning) {
          const acknowledge = document.createElement('button');
          acknowledge.type = 'button';
          acknowledge.id = 'acknowledgeRuntimeWarningBtn';
          acknowledge.textContent = zh ? '确认执行风险' : 'Acknowledge execution risks';
          acknowledge.disabled = isSending || !ui.actions.can_send;
          const generation = sessionGeneration;
          acknowledge.addEventListener('click', async () => {
            if (isSending || generation !== sessionGeneration || lastResponseData?.ui_state !== ui ||
                !currentActions.can_send || !currentActions.can_acknowledge_runtime_warning) return;
            await window.sendMessage(currentLang === 'zh' ? '确认执行风险' : 'Acknowledge execution risks');
          });
          reviewSection.appendChild(acknowledge);
        }
      } else if (reviewSection) reviewSection.hidden = true;
      let controlStatus = document.getElementById('executionControlStatus');
      if (control?.outcome) {
        if (!controlStatus) {
          controlStatus = document.createElement('p');
          controlStatus.id = 'executionControlStatus';
          controlStatus.role = 'status';
          card.appendChild(controlStatus);
        }
        const outcomeLabels = {
          not_sent_cancelled: zh ? '尚未发送的任务已取消。' : 'The task was cancelled before dispatch.',
          not_sent_paused: zh ? '尚未发送的任务已暂停。' : 'The task was paused before dispatch.',
          resumed: zh ? '任务已解除暂停。' : 'The task is no longer paused.',
          sent: zh ? '控制指令已发送，等待设备反馈。' : 'Control command sent; awaiting device feedback.',
          unknown: zh ? '控制指令发送结果未知，请核对设备反馈。' : 'Control outcome is unknown. Check device feedback.',
          failed: zh ? '控制指令发送失败。' : 'Control command failed to send.',
        };
        controlStatus.textContent = [outcomeLabels[control.outcome] || '', control.message || ''].filter(Boolean).join(' ');
        controlStatus.hidden = false;
      } else if (controlStatus) controlStatus.hidden = true;
      const retry = document.getElementById('dispatchRetryBtn');
      retry.hidden = dispatch.retry_allowed !== true || control?.outcome === 'not_sent_cancelled' || review?.status === 'pending';
      retry.disabled = isSending;
      retry.textContent = dispatch.state === 'UNKNOWN'
        ? (zh ? '核对发送结果' : 'Check dispatch outcome')
        : dispatch.state === 'SCHEDULED'
          ? (zh ? '检查执行条件并下发' : 'Check conditions and dispatch')
          : (zh ? '重新检查并下发' : 'Recheck and dispatch');
      const refresh = document.getElementById('dispatchRefreshBtn');
      refresh.textContent = zh ? '刷新发送状态' : 'Refresh dispatch status';
      refresh.disabled = isSending;
    }

    async function retryDispatch() {
      if (isSending || !sessionId || lastResponseData?.ros2_dispatch?.retry_allowed !== true) return;
      const ui = lastResponseData?.ui_state;
      const control = ui?.execution_control?.last_control_request || ui?.last_control_request || ui?.execution_control;
      if (control?.outcome === 'not_sent_cancelled' ||
          lastResponseData?.ui_state?.runtime_execution_review?.status === 'pending') return;
      const sid = sessionId, generation = sessionGeneration, seq = ++currentRequestSeq;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      const controller = new AbortController();
      currentAbortController = controller;
      try {
        const response = await fetch(API_BASE + '/api/mcp/dispatch', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({session_id: sid,
            expected_confirmation_token: lastResponseData?.ui_state?.confirmation_token,
            ...(currentLang === 'en' ? { lang: 'en' } : {})}), signal: controller.signal,
        });
        const result = await response.json();
        if (sid !== sessionId || generation !== sessionGeneration || seq !== currentRequestSeq) return;
        if (result.ros2_dispatch || result.ui_state) {
          updateSidebar({...lastResponseData, ...result}, { origin: 'refresh' });
          if (result.error === 'ConfirmationStale') {
            addMessage('bot', result.msg || (currentLang === 'zh'
              ? '执行摘要已变化，请重新核对后确认。' : 'The execution summary changed. Review it before confirming again.'));
          }
        } else if (!response.ok) {
          addMessage('bot', result.msg || (currentLang === 'zh' ? '发送检查失败，请刷新发送状态。' : 'Dispatch check failed. Refresh its status.'));
        }
      } catch (error) {
        if (error.name === 'AbortError' || generation !== sessionGeneration || seq !== currentRequestSeq) return;
        // Do not infer that a transport error means the robot did not receive it.
        updateSidebar({...lastResponseData, ros2_dispatch: {
          state: 'UNKNOWN', retry_allowed: false,
          message: currentLang === 'zh' ? '响应中断，请刷新发送状态后核对。' : 'Response interrupted. Refresh the dispatch status to check.',
        }}, { origin: 'refresh' });
      } finally {
        if (generation === sessionGeneration && seq === currentRequestSeq) {
          isSending = false;
          currentAbortController = null;
          applyInteractionState(currentActions, currentReadOnly);
        }
      }
    }

    function appendFieldMetadata(row, slot) {
      const zh = currentLang === 'zh';
      const statuses = zh
        ? { valid: '已确定', candidate: '待核对', missing: '待补充', invalid: '需修正', conflict: '值有冲突', unresolved: '需澄清' }
        : { valid: 'Confirmed', candidate: 'Review needed', missing: 'Missing', invalid: 'Correction needed', conflict: 'Conflicting values', unresolved: 'Clarification needed' };
      const sources = zh
        ? { user: '用户提供', user_input: '用户提供', user_confirmation: '用户确认', user_modification: '用户修改',
            auto: '系统补全', fixed: '固定配置', oilfield_default: '油田默认资料', auto_preview: '系统预览值', auto_reserved: '系统预留值',
            alias_mapping: '别名匹配', llm_semantic_match: '语义匹配', entity_linker: '实体匹配', assistant_recommendation: '助手建议',
            assistant_option_selection: '用户选项选择', system_candidate_resolution: '系统候选解析', snapshot_migration: '历史记录迁移' }
        : { user: 'User provided', user_input: 'User provided', user_confirmation: 'User confirmed', user_modification: 'User edited',
            auto: 'System filled', fixed: 'Fixed configuration', oilfield_default: 'Oilfield defaults', auto_preview: 'System preview', auto_reserved: 'System reserved',
            alias_mapping: 'Alias matching', llm_semantic_match: 'Semantic matching', entity_linker: 'Entity matching', assistant_recommendation: 'Assistant suggestion',
            assistant_option_selection: 'User option selection', system_candidate_resolution: 'System candidate resolution', snapshot_migration: 'History migration' };
      row.dataset.slotKey = slot.key;
      row.dataset.slotStatus = slot.status || 'unknown';
      const metadata = document.createElement('div');
      metadata.className = 'field-metadata';
      const status = document.createElement('span');
      status.className = 'field-status-label';
      status.textContent = statuses[slot.status] || (zh ? '状态未说明' : 'Status unspecified');
      metadata.appendChild(status);
      const source = document.createElement('span');
      source.className = 'field-source-label';
      const rawSource = typeof slot.source === 'string' ? slot.source : '';
      source.dataset.source = rawSource;
      // A default source on an empty slot does not mean a value was supplied.
      const sourceLabel = slot.status === 'missing' ? (zh ? '待补充' : 'Awaiting input')
        : sources[rawSource] || (zh ? '未说明' : 'Unspecified');
      source.textContent = `${zh ? '来源：' : 'Source: '}${sourceLabel}`;
      if (rawSource) source.title = rawSource;
      metadata.appendChild(source);
      row.appendChild(metadata);
    }

    const RULE_NAMES_EN_FALLBACK = {
      C032: 'Deferred Runtime Environment & Telemetry Check for Future Task',
      C031: 'Real-Time Environment & Telemetry Gate',
      C030: 'Start Time Earlier Than Current Time',
      C029: 'End Time Not Later Than Start Time',
      C028: 'Unparseable Task Time Format',
      C020: 'Robot Overall Readiness Gate',
      C019: 'Telemetry Freshness Check',
    };

    function localizeViolation(violation, lang = currentLang) {
      if (!violation) return { name: '', message: '' };
      if (typeof violation === 'string') return { name: '', message: violation };
      const targetLang = lang === 'en' ? 'en' : 'zh';
      const hasCjk = text => /[\u4e00-\u9fff]/.test(String(text || ''));
      let name = violation.constraint_name_localized?.[targetLang] || '';
      let message = violation.message_localized?.[targetLang] || '';

      if (targetLang === 'zh') {
        name = name || violation.constraint_name || '';
        message = message || violation.message || '';
      } else {
        if (!name && violation.constraint_name && !hasCjk(violation.constraint_name)) {
          name = violation.constraint_name;
        }
        if (!message && violation.message && !hasCjk(violation.message)) {
          message = violation.message;
        }
        const ruleId = String(violation.constraint_id || violation.code || '').toUpperCase();
        const checkType = String(violation.check_type || '');
        if (!name) {
          name = RULE_NAMES_EN_FALLBACK[ruleId]
            || (checkType === 'future_task_runtime_notice' ? RULE_NAMES_EN_FALLBACK.C032 : '')
            || violation.constraint_name || '';
        }
        if (!message) {
          if (ruleId === 'C032' || checkType === 'future_task_runtime_notice') {
            const rawObs = String(violation.observed_value || '').replace('T', ' ').replace(/\+08:00$/, '').trim();
            const timePart = rawObs ? ` (${rawObs})` : '';
            message = `Planned start time${timePart} is in the future. During the scheduled window, select “Check conditions and dispatch” to check ocean current, turbidity, and live robot telemetry before dispatch.`;
          } else {
            message = violation.message || '';
          }
        }
      }
      return { name, message };
    }

    function constraintActionAllowed(uiState, generation, action) {
      const permission = action === 'ignore' ? 'can_ignore_soft_warning' : 'can_modify';
      return generation === sessionGeneration && lastResponseData?.ui_state === uiState
        && !isSending && !currentReadOnly && !uiState.read_only
        && currentActions.can_send === true && uiState.actions?.can_send === true
        && currentActions[permission] === true && uiState.actions?.[permission] === true;
    }

    function refreshConstraintActions() {
      document.querySelectorAll('[data-constraint-action]').forEach(button => {
        button.disabled = !button.constraintCanAct?.();
      });
    }

    function renderConstraintCards(container, uiState, slotLabel) {
      if (!container) return;
      container.replaceChildren();
      const zh = currentLang === 'zh';
      const cs = uiState.constraint_state || {};
      const generation = sessionGeneration;
      const slots = Array.isArray(uiState.slots) ? uiState.slots : [];
      const labelFor = key => {
        const slot = slots.find(item => item.key === key);
        return slot ? slotLabel(slot) : getFieldLabel(key);
      };
      const known = value => value !== undefined && value !== null && value !== '';
      const valueText = value => typeof value === 'object' ? JSON.stringify(value) : String(value);
      const sourceLabels = zh
        ? { validation_result: '约束校验结果', fallback: '兼容校验结果', stale_validation_result: '已失效校验结果' }
        : { validation_result: 'Validation result', fallback: 'Compatibility validation result', stale_validation_result: 'Stale validation result' };
      const ignored = Array.isArray(cs.ignored_soft_warnings) ? cs.ignored_soft_warnings : [];
      const ignoredIds = new Set(ignored.map(item => item.constraint_id).filter(Boolean));
      const groups = [
        { kind: 'hard', label: zh ? '必须处理' : 'Correction required', items: cs.hard_violations || [] },
        { kind: 'soft', label: zh ? '待确认风险' : 'Risk to review', items: (cs.soft_warnings || []).filter(item => !ignoredIds.has(item.constraint_id)) },
        { kind: 'ignored-soft', label: zh ? '已确认风险' : 'Acknowledged risk', items: ignored },
      ];
      if (cs.telemetry_freshness?.usable === false && cs.state_snapshot?.unit_id && groups.some(group => group.items.length)) {
        const notice = document.createElement('p');
        notice.className = 'constraint-telemetry-notice';
        notice.textContent = zh
          ? '当前遥测有效性无法确认。下列遥测相关警告基于历史快照，不能代表当前海况或设备健康；仍需按当前校验要求处理。'
          : 'Current telemetry cannot be verified. Telemetry warnings below use historical readings, not current conditions or health; validation requirements still apply.';
        container.appendChild(notice);
      }
      const addAction = (parent, label, action, handler) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = action === 'ignore' ? 'btn-ignore-warning-action constraint-action' : 'constraint-edit-action constraint-action';
        button.dataset.constraintAction = action;
        button.textContent = label;
        button.constraintCanAct = () => constraintActionAllowed(uiState, generation, action);
        button.disabled = !button.constraintCanAct();
        button.addEventListener('click', async () => {
          if (!button.constraintCanAct()) return;
          await handler();
        });
        parent.appendChild(button);
      };
      for (const group of groups) {
        if (!Array.isArray(group.items) || !group.items.length) continue;
        const section = document.createElement('section');
        section.className = `constraint-block ${group.kind}`;
        const heading = document.createElement('h4');
        heading.className = 'constraint-group-title';
        heading.textContent = group.label;
        section.appendChild(heading);
        for (const violation of group.items) {
          const card = document.createElement('article');
          card.className = 'constraint-detail-card';
          card.dataset.constraintId = violation.constraint_id || violation.code || '';
          const localized = localizeViolation(violation, currentLang);
          if (localized.name) {
            const title = document.createElement('div');
            title.className = 'constraint-name';
            title.textContent = localized.name;
            card.appendChild(title);
          }
          const message = document.createElement('p');
          message.className = 'constraint-message';
          message.textContent = localized.message || (zh ? '未提供问题说明' : 'No description provided');
          card.appendChild(message);
          const evidence = document.createElement('dl');
          evidence.className = 'constraint-evidence';
          const addEvidence = (label, value) => {
            if (!known(value)) return;
            const term = document.createElement('dt');
            term.textContent = label;
            const detail = document.createElement('dd');
            detail.textContent = valueText(value);
            evidence.appendChild(term);
            evidence.appendChild(detail);
          };
          addEvidence(zh ? (cs.telemetry_freshness?.usable === false ? '校验所用值' : '当前值') : 'Observed value', violation.observed_value);
          addEvidence(zh ? '限值 / 条件' : 'Limit / condition', violation.threshold);
          if (cs.source && cs.source !== 'none') addEvidence(zh ? '结果来源' : 'Result source', sourceLabels[cs.source] || cs.source);
          addEvidence(zh ? '校验类型' : 'Check type', violation.check_type);
          addEvidence(zh ? '校验时间' : 'Validated at', cs.validated_at);
          const related = [...new Set([
            ...(Array.isArray(violation.related_fields) ? violation.related_fields : []), violation.field,
          ].filter(key => typeof key === 'string' && key))];
          addEvidence(zh ? '关联字段' : 'Related fields', related.length ? related.map(labelFor).join(zh ? '、' : ', ') : null);
          addEvidence(zh ? '规则编号' : 'Rule ID', violation.code || violation.constraint_id);
          if (evidence.childElementCount) card.appendChild(evidence);
          if (group.kind !== 'ignored-soft' && related.length) {
            addAction(card, zh ? '修改相关参数' : 'Edit related parameters', 'modify', () => {
              const prompt = `${zh ? '修改' : 'Modify '}${related.map(labelFor).join(zh ? '、' : ', ')}${zh ? '：' : ': '}`;
              messageInput.value = messageInput.value.trim() ? `${messageInput.value}\n${prompt}` : prompt;
              globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
              messageInput.focus();
            });
          }
          section.appendChild(card);
        }
        if (group.kind === 'soft' && uiState.actions?.can_ignore_soft_warning) {
          const acknowledgeLabel = zh ? '确认风险并继续核验' : 'Acknowledge risk and continue checks';
          addAction(section, acknowledgeLabel, 'ignore', async () => {
            if (typeof window.sendMessage === 'function') await window.sendMessage(acknowledgeLabel);
          });
        }
        container.appendChild(section);
      }
      if (cs.error) {
        const error = document.createElement('p');
        error.className = 'constraint-check-error';
        const errText = cs.error && typeof cs.error === 'object'
          ? (currentLang === 'en'
              ? (cs.error.message_en || cs.error.message || cs.error.message_zh || JSON.stringify(cs.error))
              : (cs.error.message_zh || cs.error.message || cs.error.message_en || JSON.stringify(cs.error)))
          : cs.error;
        error.textContent = `${zh ? '校验未完成：' : 'Validation incomplete: '}${errText}`;
        container.appendChild(error);
      }
      if (!container.childElementCount) container.textContent = zh ? '暂无校验问题记录' : 'No validation issues recorded';
    }

    /**
     * updateSidebar - 渲染任务字段面板。
     * Issue #31: 优先使用 data.ui_state（新路径），降级到旧 collected/missing 字段（compat 路径）。
     */
    function updateSidebar(data, options = {}) {
      window.updateSidebar = updateSidebar;
      lastResponseData = data;
      renderDispatchStatus(data);

      const uiState = data.ui_state;
      if (currentDecisionState !== uiState) retireDecisionCards();
      currentDecisionState = uiState;

      // ── 任务类型和 ID ──────────────────────────────────────────────
      let taskTypeDisplay = '未识别';
      let displayedTaskId = '';
      let isEmergency = false;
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
        isEmergency = uiState.mode === 'emergency' || uiState.dialogue_mode === 'emergency_intervention';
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

      const localizedTaskType = uiState
        ? (currentLang === 'en' ? translateValue('task_type', taskTypeDisplay) : String(taskTypeDisplay))
        : translateValue('task_type', taskTypeDisplay);
      const taskIdPrefix = taskIdIsPreview ? (currentLang === 'zh' ? '预计 ' : 'Estimated ') : '';
      const taskInfo = document.getElementById('taskInfo');
      taskInfo.replaceChildren();
      const typeElement = document.createElement('strong');
      typeElement.textContent = localizedTaskType;
      taskInfo.appendChild(typeElement);
      if (displayedTaskId) {
        const taskIdElement = document.createElement('span');
        taskIdElement.className = 'badge task-id';
        taskIdElement.style.cssText = 'background: #E1E9FF; border: 1px solid #9BB4F2; color: var(--accent-color, #0033CC); margin-left: 6px; font-family: monospace; font-size: 0.85em; padding: 2px 6px; border-radius: 4px;';
        taskIdElement.textContent = `${taskIdPrefix}${displayedTaskId}`;
        taskInfo.appendChild(taskIdElement);
      }
      if (isEmergency) {
        const emergencyElement = document.createElement('span');
        emergencyElement.className = 'badge emergency';
        emergencyElement.textContent = I18N[currentLang].emergencyBadge;
        taskInfo.appendChild(emergencyElement);
      }

      const statusDiv = document.getElementById('phaseWarnings');
      const constraintDiv = document.getElementById('constraintWarnings');
      const collectedDiv = document.getElementById('collectedFields');
      const missingDiv = document.getElementById('missingFields');
      const sidebarGeneration = sessionGeneration;

      function formatUiStateValue(slot, customVal = undefined) {
        const val = customVal !== undefined ? customVal : slot.value;
        const translateDisplayString = (str) => {
          if (currentLang === 'en') {
            if (typeof VALUES !== 'undefined' && VALUES[str]?.en) {
              return VALUES[str].en;
            }
            const meterMatch = str.match(/^(-?\d+(?:\.\d+)?)\s*米$/);
            if (meterMatch) {
              return `${meterMatch[1]} m`;
            }
          }
          return str;
        };

        const coordFmt = parseAndFormatCoord(val);
        if (coordFmt) return coordFmt;

        if (slot && slot.display_value !== undefined && slot.display_value !== null && customVal === undefined) {
          const dispStr = String(slot.display_value);
          const dispCoordFmt = parseAndFormatCoord(dispStr);
          if (dispCoordFmt) return dispCoordFmt;
          return currentLang === 'en' ? translateDisplayString(dispStr.trim()) : dispStr;
        }

        if (val === null || val === undefined) {
          return currentLang === 'zh' ? '暂无' : 'None';
        }
        if (typeof val === 'boolean') {
          return val ? (currentLang === 'zh' ? '是' : 'True') : (currentLang === 'zh' ? '否' : 'False');
        }
        if (typeof val === 'number') return String(val);
        if (typeof val === 'string') {
          const str = val.trim();
          const strCoord = parseAndFormatCoord(str);
          if (strCoord) return strCoord;
          return translateDisplayString(str);
        }
        if (Array.isArray(val)) {
          return val.map(v => {
            const c = parseAndFormatCoord(v);
            if (c) return c;
            if (v !== null && typeof v === 'object') return JSON.stringify(v);
            return currentLang === 'en' ? translateDisplayString(String(v).trim()) : String(v);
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
        if (slot && slot.key === 'payload' && currentLang === 'en') {
          return 'Payload';
        }
        const labelObj = slot?.label || {};
        if (currentLang === 'en') {
          if (typeof FIELDS !== 'undefined' && slot?.key && FIELDS[slot.key]?.en) {
            return FIELDS[slot.key].en;
          }
          if (typeof labelObj === 'string') return labelObj;
          if (labelObj.en && labelObj.en !== labelObj.zh) return labelObj.en;
          return labelObj.zh || slot?.key || '';
        }
        return (typeof labelObj === 'string') ? labelObj : (labelObj[currentLang] || labelObj.zh || slot?.key);
      }

      function renderStandardSlot(slot) {
        const statusClass = slot.status === 'valid' ? 'valid' : (slot.status === 'invalid' ? 'invalid' : 'candidate');
        const label = getSlotLabel(slot);

        const row = document.createElement('div');
        row.className = `field-row ${statusClass}`;
        row.dataset.slotKey = slot.key;

        const labelSpan = document.createElement('span');
        labelSpan.className = 'field-label';
        labelSpan.textContent = label;
        if (slot.key === 'payload' && uiState && !uiState.read_only && uiState.phase !== 'done') {
          const editBtn = document.createElement('button');
          editBtn.type = 'button';
          editBtn.className = 'btn-modify-payload-action';
          editBtn.dataset.constraintAction = 'modify';
          editBtn.constraintCanAct = () => constraintActionAllowed(uiState, sidebarGeneration, 'modify');
          editBtn.disabled = !editBtn.constraintCanAct();
          editBtn.style.cssText = 'margin-left: 8px; background: #E1E9FF; border: 1px solid #9BB4F2; color: #0033CC; border-radius: 4px; padding: 2px 6px; font-size: 0.75em; cursor: pointer; transition: all 0.2s ease;';
          editBtn.textContent = currentLang === 'zh' ? '修改' : 'Modify';
          editBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            if (!constraintActionAllowed(uiState, sidebarGeneration, 'modify')) return;
            if (typeof window.sendMessage === 'function') {
              window.sendMessage(currentLang === 'zh' ? '修改载荷' : 'Modify payload');
            }
          });
          labelSpan.appendChild(editBtn);
        }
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
          valueSpan.textContent = slot.status === 'valid' ? formatUiStateValue(slot) : formatUiStateValue(slot, displayVal);
        }
        row.appendChild(valueSpan);
        appendFieldMetadata(row, slot);

        if (slot.validation_error) {
          const errEl = document.createElement('div');
          errEl.className = 'field-error';
          errEl.style.cssText = 'color: var(--error-color, #C81E3A); font-size: 0.8em; margin-top: 2px;';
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
        labelSpan.textContent = label;
        row.appendChild(labelSpan);

        const detailDiv = document.createElement('div');
        detailDiv.className = 'field-conflict-detail';
        detailDiv.style.cssText = 'font-size: 0.85em; margin-top: 4px;';

        const currValP = document.createElement('div');
        currValP.style.cssText = 'color: var(--text-color, #001760);';
        currValP.textContent = `${currentLang === 'zh' ? '当前有效值: ' : 'Current Value: '}${formatUiStateValue(slot, slot.value)}`;
        detailDiv.appendChild(currValP);

        const candValP = document.createElement('div');
        candValP.style.cssText = 'color: var(--warning-color, #B45309); font-weight: 500;';
        candValP.textContent = `${currentLang === 'zh' ? '冲突候选值: ' : 'Conflict Candidate: '}${formatUiStateValue(slot, slot.candidate_value)}`;
        detailDiv.appendChild(candValP);

        if (slot.validation_error) {
          const errEl = document.createElement('div');
          errEl.className = 'field-error';
          errEl.style.cssText = 'color: var(--error-color, #C81E3A); margin-top: 2px;';
          errEl.textContent = slot.validation_error;
          detailDiv.appendChild(errEl);
        }

        row.appendChild(detailDiv);
        appendFieldMetadata(row, slot);
        return row;
      }

      function renderUnresolvedSlot(slot) {
        const label = getSlotLabel(slot);
        const row = document.createElement('div');
        row.className = 'field-row unresolved';
        row.dataset.slotKey = slot.key;

        const labelSpan = document.createElement('span');
        labelSpan.className = 'field-label';
        labelSpan.textContent = label;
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
          const allowedStr = Array.isArray(slot.allowed_values)
            ? slot.allowed_values.map(v => translateValue(slot.key, v)).join(', ')
            : translateValue(slot.key, slot.allowed_values);
          allowedP.textContent = `${currentLang === 'zh' ? '可选范围: ' : 'Allowed: '}${allowedStr}`;
          detailDiv.appendChild(allowedP);
        }

        const hintP = document.createElement('div');
        hintP.style.cssText = 'color: var(--warning-color, #B45309); margin-top: 2px;';
        hintP.textContent = currentLang === 'zh' ? '⚠️ 存在歧义，请做出明确选择' : '⚠️ Ambiguity detected, please specify choice';
        detailDiv.appendChild(hintP);

        row.appendChild(detailDiv);
        appendFieldMetadata(row, slot);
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

        // 阶段 badge + 约束状态（阶段只展示流程，警告只来自 constraint_state）
        const phase = uiState.workflow_phase || uiState.phase;
        const taskPhaseLabels = currentLang === 'zh'
          ? { collecting: '任务收集', validating: '约束校验', confirming: '待确认', done: '已归档', rejected: '已拒绝' }
          : { collecting: 'Task collection', validating: 'Constraint check', confirming: 'Confirming', done: 'Archived', rejected: 'Rejected' };
        let phaseLabel = taskPhaseLabels[phase] || phase || (currentLang === 'zh' ? '暂无' : 'None');
        if (uiState.dialogue_mode === 'knowledge_qa') phaseLabel = currentLang === 'zh' ? '知识问答' : 'Knowledge Q&A';
        if (uiState.dialogue_mode === 'emergency_intervention' || uiState.mode === 'emergency') phaseLabel = currentLang === 'zh' ? '紧急模式' : 'Emergency';
        const phasePrefix = currentLang === 'zh' ? '阶段：' : 'Phase: ';
        const statusHtml = `<div class="phase-badge" style="margin-bottom:6px; font-size:0.85em;"><span style="opacity:0.75;">${phasePrefix}</span><span style="color:var(--accent-cyan); font-weight:600;">${phaseLabel}</span></div>`;
        if (statusDiv) statusDiv.innerHTML = statusHtml;
        renderConstraintCards(constraintDiv, uiState, getSlotLabel);

        // 缺失字段（仅展示缺失字段，不再混杂阶段与警告）
        let missingHtml = '';
        if (missingSlots.length === 0 && validSlots.length > 0 && candidateSlots.length === 0 && invalidSlots.length === 0 && conflictSlots.length === 0 && unresolvedSlots.length === 0) {
          missingHtml = I18N[currentLang].allCollected;
        } else if (missingSlots.length === 0) {
          missingHtml = '-';
        } else {
          for (const slot of missingSlots) {
            const label = slot.key === 'payload'
              ? (currentLang === 'zh' ? '载荷' : 'Payload')
              : getSlotLabel(slot);
            const row = document.createElement('div');
            row.className = 'field-row missing';
            row.dataset.slotKey = slot.key;
            row.innerHTML = svgWarning;
            const labelEl = document.createElement('span');
            labelEl.className = 'field-label';
            labelEl.textContent = label;
            row.appendChild(labelEl);
            appendFieldMetadata(row, slot);
            missingHtml += row.outerHTML;
          }
        }
        missingDiv.innerHTML = missingHtml;

      } else {
        // ── compat 路径：旧 collected/missing 字段 ────────────────────────
        if (constraintDiv) constraintDiv.textContent = currentLang === 'zh'
          ? '此会话未提供结构化校验结果'
          : 'This session did not provide structured validation results';
        if (statusDiv) {
          if (data.emergency) {
            statusDiv.innerHTML = `<div class="phase-badge" style="margin-bottom:6px; font-size:0.85em;"><span style="color:var(--error-color, #C81E3A); font-weight:600;">${I18N[currentLang].emergencyBadge}</span></div>`;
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
          <div class="field-row" data-slot-key="${escapeHtml(k)}">
            <span class="field-label">${escapeHtml(label)}</span>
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
            html += `<div class="field-row missing" data-slot-key="${escapeHtml(m)}">${svgWarning}${escapeHtml(label)}</div>`;
          }
          missingDiv.innerHTML = html;
        }
      }

      const finalJson = data.published_task_intent || data.final_json || (uiState && uiState.phase === 'done' ? data.built_json : null);
      if (finalJson) {
        document.getElementById('title-finaljson').innerText = data.published_task_intent
          ? I18N[currentLang].finaljson : I18N[currentLang].archivedWorksheetJson;
        document.getElementById('resultCard').style.display = 'block';
        document.getElementById('finalJson').innerText = JSON.stringify(finalJson, null, 2);
      } else {
        document.getElementById('resultCard').style.display = 'none';
      }

      // Issue #31: 集中应用交互状态
      if (uiState && uiState.actions) {
        applyInteractionState(uiState.actions, uiState.read_only);
      }

      renderOptionChips(uiState);
      globalThis.window?.SEAgentWorkspace?.updateState?.(data, currentLang, { ...options, formatSlotValue: formatUiStateValue, slotLabel: getSlotLabel, localizeViolation });
    }

    function createTypewriterEngine(onChunk, onComplete) {
      let buffer = '';
      let displayed = '';
      let isRunning = false;
      let isDone = false;
      let timerId = null;

      const requestFrame = (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function')
        ? window.requestAnimationFrame.bind(window)
        : (cb) => setTimeout(cb, 16);
      const cancelFrame = (typeof window !== 'undefined' && typeof window.cancelAnimationFrame === 'function')
        ? window.cancelAnimationFrame.bind(window)
        : clearTimeout;

      function flushAll() {
        if (timerId) cancelFrame(timerId);
        timerId = null;
        displayed += buffer;
        buffer = '';
        isRunning = false;
        isDone = true;
        if (onChunk) onChunk(displayed, true);
        if (onComplete) onComplete(displayed);
      }

      function tick() {
        if (!isRunning) return;
        const remaining = buffer.length;
        let step = 1;
        if (remaining > 80) step = 8;
        else if (remaining > 40) step = 4;
        else if (remaining > 15) step = 2;
        else step = 1;

        if (isDone && remaining <= step) {
          flushAll();
          return;
        }

        if (remaining > 0) {
          const take = buffer.slice(0, step);
          buffer = buffer.slice(step);
          displayed += take;
          if (onChunk) onChunk(displayed, false);
        }

        if (buffer.length > 0 || !isDone) {
          timerId = requestFrame(tick);
        } else {
          flushAll();
        }
      }

      return {
        enqueue(text) {
          buffer += text;
          if (!isRunning) {
            isRunning = true;
            timerId = requestFrame(tick);
          }
        },
        finish() {
          isDone = true;
          if (!isRunning || buffer.length === 0) {
            flushAll();
          }
        },
        flush() {
          flushAll();
        },
        cancel() {
          isRunning = false;
          if (timerId) cancelFrame(timerId);
          timerId = null;
          buffer = '';
        },
        getDisplayed() {
          return displayed;
        }
      };
    }

    function patchSidebarSlot(slotEvent) {
      if (!slotEvent || !slotEvent.key) return;
      const key = slotEvent.key;
      const val = (slotEvent.value !== null && slotEvent.value !== undefined)
        ? slotEvent.value
        : (slotEvent.raw_value || '');
      const collectedDiv = document.getElementById('collectedFields');
      if (!collectedDiv) return;

      const targetLabel = getFieldLabel(key);
      let foundRow = null;
      for (const row of collectedDiv.querySelectorAll('.field-row')) {
        if (row.dataset.slotKey === key || row.textContent.includes(targetLabel) || row.textContent.includes(key)) {
          foundRow = row;
          break;
        }
      }

      if (foundRow) {
        const valSpan = foundRow.querySelector('.field-value');
        if (valSpan) {
          if (Array.isArray(val)) {
            valSpan.replaceChildren();
            const ul = document.createElement('ul');
            for (const item of val) {
              const li = document.createElement('li');
              li.textContent = translateValue(key, item);
              ul.appendChild(li);
            }
            valSpan.appendChild(ul);
          } else {
            valSpan.textContent = translateValue(key, val);
          }
        }
        foundRow.classList.remove('slot-fill-highlight');
        void foundRow.offsetWidth;
        foundRow.classList.add('slot-fill-highlight');
        setTimeout(() => foundRow.classList.remove('slot-fill-highlight'), 1400);
      } else {
        const currentText = collectedDiv.textContent.trim();
        if (currentText === I18N[currentLang].none || currentText === 'None' || currentText === '暂无') {
          collectedDiv.replaceChildren();
        }
        const newRow = document.createElement('div');
        newRow.className = 'field-row valid slot-fill-highlight';
        newRow.dataset.slotKey = key;

        const labelSpan = document.createElement('span');
        labelSpan.className = 'field-label';
        labelSpan.textContent = `⚡ ${targetLabel}`;
        newRow.appendChild(labelSpan);

        const valSpan = document.createElement('span');
        valSpan.className = 'field-value';
        if (Array.isArray(val)) {
          const ul = document.createElement('ul');
          for (const item of val) {
            const li = document.createElement('li');
            li.textContent = translateValue(key, item);
            ul.appendChild(li);
          }
          valSpan.appendChild(ul);
        } else {
          valSpan.textContent = translateValue(key, val);
        }
        newRow.appendChild(valSpan);

        collectedDiv.appendChild(newRow);
        setTimeout(() => newRow.classList.remove('slot-fill-highlight'), 1400);
      }

      const missingDiv = document.getElementById('missingFields');
      if (missingDiv) {
        for (const missingEl of missingDiv.querySelectorAll('.field-row.missing, .badge')) {
          if (missingEl.dataset.slotKey === key || missingEl.textContent.includes(targetLabel) || missingEl.textContent.includes(key)) {
            missingEl.style.opacity = '0.35';
            missingEl.style.textDecoration = 'line-through';
            missingEl.style.transition = 'all 0.3s ease';
          }
        }
      }
    }

    function renderStreamingWarningNotice(botMsgDiv, warnings) {
      if (!botMsgDiv || !Array.isArray(warnings) || warnings.length === 0) return;
      const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;
      const wrapper = botMsgDiv.querySelector('.bubble-wrapper') || botMsgDiv;
      let noticeContainer = wrapper.querySelector('.bubble-warning-notice-container');
      if (!noticeContainer) {
        noticeContainer = document.createElement('div');
        noticeContainer.className = 'bubble-warning-notice-container';
        wrapper.appendChild(noticeContainer);
      }
      noticeContainer.replaceChildren();
      for (const w of warnings) {
        const noticeEl = document.createElement('div');
        noticeEl.className = 'bubble-warning-notice';
        let msg = typeof w === 'object'
          ? (localizeViolation(w, currentLang).message || w.id || JSON.stringify(w))
          : String(w);
        if (currentLang === 'en' && msg === '检测到环境与作业安全风险限制') {
          msg = 'Safety & environmental risk constraint detected';
        }
        noticeEl.innerHTML = `<span class="bubble-warning-notice-badge">WARN</span><span>${escapeHtml(msg)}</span>`;
        noticeContainer.appendChild(noticeEl);
      }
      if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
      globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
    }

    function highlightSidebarSlot(slotKey) {
      if (!slotKey) return;
      const collectedDiv = document.getElementById('collectedFields');
      if (!collectedDiv) return;
      const rows = collectedDiv.querySelectorAll('.field-row');
      const targetLabel = getFieldLabel(slotKey);
      for (const row of rows) {
        if (row.textContent.includes(targetLabel) || row.textContent.includes(slotKey)) {
          row.classList.remove('slot-fill-highlight');
          void row.offsetWidth;
          row.classList.add('slot-fill-highlight');
          setTimeout(() => row.classList.remove('slot-fill-highlight'), 1400);
          break;
        }
      }
    }

    function retireDecisionCards() {
      currentDecisionCard = null;
      document.querySelectorAll('.warning-decision-card:not(.warning-card-resolved), .hard-blocked-card:not(.warning-card-resolved), .telemetry-decision-card:not(.warning-card-resolved)').forEach(card => {
        card.classList.add('warning-card-resolved');
        card.classList.remove('warning-card-resolving');
        const actions = card.querySelector('.warning-card-actions, .telemetry-card-actions');
        if (!actions) return;
        const note = document.createElement('div');
        note.className = 'historical-validation-note';
        note.textContent = currentLang === 'zh' ? '历史校验结果，以当前状态为准' : 'Historical validation result. Refer to the current state.';
        actions.replaceChildren(note);
      });
    }

    function renderToolTracesInBubble(botMsgDiv, toolTraces) {
      if (!botMsgDiv || !Array.isArray(toolTraces) || !toolTraces.length) return;
      botMsgDiv._toolTraces = toolTraces;
      const wrapper = botMsgDiv.querySelector('.bubble-wrapper');
      if (!wrapper) return;
      const existing = wrapper.querySelector('.tool-trace-card');
      if (existing) existing.remove();

      const details = document.createElement('details');
      details.className = 'tool-trace-card';

      const zh = currentLang === 'zh';
      const summary = document.createElement('summary');
      summary.className = 'tool-trace-summary';
      summary.innerHTML = zh
        ? `<span>🛠️ 模型已调用 ${toolTraces.length} 项水下工程工具 (事实推演)</span><span class="tool-trace-count">${toolTraces.length} 次</span>`
        : `<span>🛠️ Invoked ${toolTraces.length} subsea engineering tool(s) (factual trace)</span><span class="tool-trace-count">${toolTraces.length} call(s)</span>`;
      details.appendChild(summary);

      const body = document.createElement('div');
      body.className = 'tool-trace-body';

      toolTraces.forEach(trace => {
        const item = document.createElement('div');
        item.className = 'tool-trace-item';
        const name = trace.name || 'unknown_tool';
        const round = trace.round || 1;
        const argsStr = JSON.stringify(trace.arguments || {}, null, 2);
        const resStr = JSON.stringify(trace.result || {}, null, 2);

        item.innerHTML = `
          <div class="tool-trace-item-head">
            <span class="tool-trace-name">${zh ? `第 ${round} 轮: ` : `Round ${round}: `}${escapeHtml(name)}</span>
            <span class="status success">EXECUTED</span>
          </div>
          <div class="tool-trace-details"><strong>${zh ? '参数:' : 'Arguments:'}</strong>\n${escapeHtml(argsStr)}\n\n<strong>${zh ? '计算事实:' : 'Computed Facts:'}</strong>\n${escapeHtml(resStr)}</div>
        `;
        body.appendChild(item);
      });

      details.appendChild(body);
      wrapper.appendChild(details);
    }

    function renderDecisionCardInBubble(botMsgDiv, uiState) {
      if (!botMsgDiv || !uiState) return;
      const wrapper = botMsgDiv.querySelector('.bubble-wrapper');
      if (!wrapper) return;

      const phase = ['blocked_soft', 'blocked_hard'].includes(uiState.phase)
        ? uiState.phase : (uiState.workflow_phase || uiState.phase);
      const cs = uiState.constraint_state || {};
      const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;

      // Previous cards remain readable, but their controls belong to an older snapshot.
      retireDecisionCards();
      currentDecisionState = uiState;
      const cardGeneration = sessionGeneration;
      const isCurrentCard = card => card === currentDecisionCard && uiState === currentDecisionState
        && cardGeneration === sessionGeneration && !currentReadOnly && !uiState.read_only;

      const existingCard = wrapper.querySelector('.warning-decision-card, .hard-blocked-card, .telemetry-decision-card');
      if (existingCard) existingCard.remove();

      if (phase === 'blocked_soft' && uiState.actions && uiState.actions.can_ignore_soft_warning) {
        const card = document.createElement('div');
        card.className = 'warning-decision-card';
        currentDecisionCard = card;

        const header = document.createElement('div');
        header.className = 'warning-card-header';
        header.innerHTML = `<span class="warning-card-badge">SOFT WARNING</span><span class="warning-card-title">${currentLang === 'zh' ? '⚠️ 环境与作业安全风险提示 (可人工确认)' : '⚠️ Safety & Environment Warning (Review Required)'}</span>`;
        card.appendChild(header);
        if (cs.telemetry_freshness?.usable === false && cs.state_snapshot?.unit_id) {
          const notice = document.createElement('p');
          notice.className = 'constraint-telemetry-notice';
          notice.textContent = currentLang === 'zh'
            ? '下列遥测相关警告基于历史快照，不能代表当前海况或设备健康；仍需按当前校验要求处理。'
            : 'Telemetry warnings below use historical readings, not current conditions or health; validation requirements still apply.';
          card.appendChild(notice);
        }

        const list = document.createElement('div');
        list.className = 'warning-items-list';
        const warnings = cs.soft_warnings || [];
        for (const w of warnings) {
          const item = document.createElement('div');
          item.className = 'warning-item-row';
          const codeStr = w.code ? `[${escapeHtml(w.code)}] ` : '';
          const locW = localizeViolation(w, currentLang);
          item.innerHTML = `<span class="warning-item-code">${codeStr}</span><span>${escapeHtml(locW.message || '')}</span>`;
          list.appendChild(item);
        }
        card.appendChild(list);

        const actionsDiv = document.createElement('div');
        actionsDiv.className = 'warning-card-actions';

        const ignoreBtn = document.createElement('button');
        ignoreBtn.type = 'button';
        ignoreBtn.className = 'btn-ignore-warning-confirm';
        const acknowledgeLabel = currentLang === 'zh' ? '确认风险并继续核验' : 'Acknowledge risk and continue checks';
        ignoreBtn.innerHTML = `<span>⚡</span><span>${acknowledgeLabel}</span>`;
        ignoreBtn.addEventListener('click', async (e) => {
          e.stopPropagation();
          if (!isCurrentCard(card) || isSending || !currentActions.can_ignore_soft_warning || typeof window.sendMessage !== 'function') return;
          const submitGen = sessionGeneration;
          const buttonLabel = ignoreBtn.innerHTML;
          ignoreBtn.disabled = true;
          card.classList.add('warning-card-resolving');
          ignoreBtn.innerHTML = `<span>⏳</span><span>${currentLang === 'zh' ? '正在提交确认...' : 'Submitting...'}</span>`;
          try {
            await window.sendMessage(acknowledgeLabel);
          } finally {
            if (submitGen === sessionGeneration && isCurrentCard(card)) {
              ignoreBtn.disabled = !currentActions.can_ignore_soft_warning;
              card.classList.remove('warning-card-resolving');
              ignoreBtn.innerHTML = buttonLabel;
            }
          }
        });

        const modifyBtn = document.createElement('button');
        modifyBtn.type = 'button';
        modifyBtn.className = 'btn-modify-warning-task';
        modifyBtn.textContent = currentLang === 'zh' ? '修改任务参数' : 'Modify Parameters';
        modifyBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          if (!isCurrentCard(card) || isSending || !currentActions.can_modify) return;
          const input = document.getElementById('messageInput');
          if (input) {
            if (!input.value.trim()) input.value = currentLang === 'zh' ? '修改任务：' : 'Modify task: ';
            globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
            input.focus();
          }
        });

        actionsDiv.appendChild(ignoreBtn);
        actionsDiv.appendChild(modifyBtn);
        card.appendChild(actionsDiv);

        wrapper.appendChild(card);
        if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
        globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
      } else if (phase === 'blocked_hard') {
        const card = document.createElement('div');
        card.className = 'hard-blocked-card';
        currentDecisionCard = card;

        const header = document.createElement('div');
        header.className = 'warning-card-header';
        header.innerHTML = `<span class="hard-card-badge">HARD BLOCKED</span><span class="hard-card-title">${currentLang === 'zh' ? '⛔ 硬约束严重违规 (必须修改参数)' : '⛔ Hard Constraint Violation (Correction Required)'}</span>`;
        card.appendChild(header);

        const list = document.createElement('div');
        list.className = 'warning-items-list';
        const violations = cs.hard_violations || [];
        for (const v of violations) {
          const item = document.createElement('div');
          item.className = 'hard-item-row';
          const codeStr = v.code ? `[${escapeHtml(v.code)}] ` : '';
          const locV = localizeViolation(v, currentLang);
          item.innerHTML = `<span style="font-weight:700; color:var(--error-color, #C81E3A);">${codeStr}</span><span>${escapeHtml(locV.message || '')}</span>`;
          list.appendChild(item);
        }
        card.appendChild(list);

        const actionsDiv = document.createElement('div');
        actionsDiv.className = 'warning-card-actions';

        const modifyBtn = document.createElement('button');
        modifyBtn.type = 'button';
        modifyBtn.className = 'btn-modify-warning-task';
        modifyBtn.style.cssText = 'background: #C81E3A; border-color: #C81E3A; color: #FFFFFF;';
        modifyBtn.textContent = currentLang === 'zh' ? '立即修改违规参数' : 'Modify Parameters Now';
        modifyBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          if (!isCurrentCard(card) || isSending || !currentActions.can_modify) return;
          const input = document.getElementById('messageInput');
          if (input) {
            if (!input.value.trim()) input.value = currentLang === 'zh' ? '修改参数：' : 'Modify parameter: ';
            globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
            input.focus();
          }
        });

        actionsDiv.appendChild(modifyBtn);
        card.appendChild(actionsDiv);

        wrapper.appendChild(card);
        if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
        globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
      } else if (phase === 'confirming' || (uiState.slots?.length > 0 && uiState.slots.every(s => s.status === 'valid' || s.status === 'confirmed') && uiState.actions?.can_confirm)) {
        renderTelemetryConfirmCard(wrapper, uiState, isCurrentCard, botMsgDiv);
        if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
        globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
      }
    }

    function renderTelemetryConfirmCard(wrapper, uiState, isCurrentCard, botMsgDiv) {
      const cs = uiState.constraint_state || {};
      const snapshot = cs.state_snapshot || {};
      const snapshotState = snapshot.state || {};
      if (!snapshotState.overall_status && !snapshot.unit_id && snapshotState.water_current_velocity === undefined) {
        return null;
      }
      const freshness = cs.telemetry_freshness || {};
      const validationStatus = cs.overall_status || cs.status;
      const runtimePending = cs.runtime_validation_deferred === true || validationStatus === 'pending_runtime_validation';
      const currentTelemetry = freshness.usable === true && !runtimePending;
      // Historical readings remain in the API snapshot, never as live health indicators.
      const state = currentTelemetry ? snapshotState : {};

      const card = document.createElement('div');
      card.className = 'telemetry-decision-card';
      currentDecisionCard = card;

      const unitId = snapshot.unit_id || snapshot.status_ref || (currentLang === 'zh' ? '当前作业机器人' : 'ROV Unit');
      const overall = String(state.overall_status || (currentLang === 'zh' ? '未知' : 'Unknown')).toLowerCase();
      const isAvailable = overall === 'available' || overall === 'normal';

      // 1. Header
      const header = document.createElement('div');
      header.className = 'telemetry-card-header';
      header.innerHTML = `
        <div class="telemetry-card-badge-group">
          <span class="telemetry-card-badge">${currentTelemetry ? 'LIVE TELEMETRY' : 'STATE SNAPSHOT'}</span>
          <span class="telemetry-status-pill ${isAvailable ? 'status-pill-ok' : 'status-pill-warn'}">
            <span class="status-indicator-dot"></span>
            <span>${isAvailable ? (currentLang === 'zh' ? '就绪可用' : 'Available') : escapeHtml(overall)}</span>
          </span>
        </div>
        <div class="telemetry-card-title">🤖 ${escapeHtml(unitId)} · ${currentTelemetry
          ? (currentLang === 'zh' ? '实时遥测与作业环境核验看板' : 'Live Telemetry & Environment Dashboard')
          : (currentLang === 'zh' ? '遥测快照与待核验状态' : 'Telemetry Snapshot & Pending Checks')}</div>
      `;
      card.appendChild(header);
      if (!currentTelemetry) {
        const notice = document.createElement('p');
        notice.className = 'telemetry-freshness-notice';
        notice.textContent = runtimePending
          ? (currentLang === 'zh' ? '等待运行条件校验；历史快照不能证明执行时的设备状态。' : 'Runtime validation pending; historical readings do not establish availability at execution.')
          : freshness.status === 'stale'
            ? (currentLang === 'zh' ? '遥测已过期，无法确认当前状态。请刷新设备数据后重新核验。' : 'Telemetry is expired; current status cannot be confirmed. Refresh device data and revalidate.')
            : (currentLang === 'zh' ? '缺少有效遥测时间，无法确认当前状态。请刷新设备数据后重新核验。' : 'A valid telemetry timestamp is unavailable; current status cannot be confirmed. Refresh device data and revalidate.');
        card.appendChild(notice);
      }

      // 2. Environment metrics grid
      const envGrid = document.createElement('div');
      envGrid.className = 'telemetry-metrics-grid';

      const vel = state.water_current_velocity !== undefined ? state.water_current_velocity : state.current_velocity;
      const turb = state.water_turbidity !== undefined ? state.water_turbidity : state.turbidity;
      const obs = state.obstacle_density;
      const support = state.mothership_support;

      const formatEnvVal = (val, suffix = '') => {
        if (val === undefined || val === null) return `<span style="color:var(--text-muted, #5C6E99);">${currentLang === 'zh' ? '未提供' : 'N/A'}</span>`;
        // Thresholds belong to backend validation rules, not this display.
        return `<span>${escapeHtml(String(val))}${suffix}</span>`;
      };

      const translateEnv = (val) => {
        const map = {
          low: { zh: '低', en: 'Low' },
          medium: { zh: '中', en: 'Medium' },
          high: { zh: '高', en: 'High' },
          strong: { zh: '强', en: 'Strong' },
          weak: { zh: '弱', en: 'Weak' },
          normal: { zh: '正常', en: 'Normal' },
          available: { zh: '可用', en: 'Available' },
          degraded: { zh: '性能受限', en: 'Degraded' },
          fault: { zh: '故障', en: 'Fault' },
          abnormal: { zh: '异常', en: 'Abnormal' },
        };
        const s = String(val || '').toLowerCase();
        if (map[s]) return map[s][currentLang];
        return String(val || (currentLang === 'zh' ? '未知' : 'Unknown'));
      };

      envGrid.innerHTML = `
        <div class="telemetry-metric-box">
          <div class="metric-label">🌊 ${currentLang === 'zh' ? '海流流速' : 'Current Velocity'}</div>
          <div class="metric-value">${formatEnvVal(vel, ' m/s')}</div>
        </div>
        <div class="telemetry-metric-box">
          <div class="metric-label">💧 ${currentLang === 'zh' ? '水体浑浊度' : 'Turbidity'}</div>
          <div class="metric-value">${formatEnvVal(turb, ' NTU')}</div>
        </div>
        <div class="telemetry-metric-box">
          <div class="metric-label">🪨 ${currentLang === 'zh' ? '障碍物密度' : 'Obstacles'}</div>
          <div class="metric-value">${obs ? escapeHtml(translateEnv(obs)) : formatEnvVal(null)}</div>
        </div>
        <div class="telemetry-metric-box">
          <div class="metric-label">🚢 ${currentLang === 'zh' ? '母船支援' : 'Support Ship'}</div>
          <div class="metric-value">${support ? escapeHtml(translateEnv(support)) : formatEnvVal(null)}</div>
        </div>
      `;
      card.appendChild(envGrid);

      // 3. Subsystem Health Matrix
      const subsysSection = document.createElement('div');
      subsysSection.className = 'telemetry-subsystems-section';
      const subsysTitle = document.createElement('div');
      subsysTitle.className = 'telemetry-section-title';
      subsysTitle.textContent = currentLang === 'zh' ? '关键设备子系统健康矩阵' : 'Subsystem Health Matrix';
      subsysSection.appendChild(subsysTitle);

      const subsysGrid = document.createElement('div');
      subsysGrid.className = 'telemetry-subsys-grid';

      const subsystems = [
        { key: 'thruster', label: { zh: '推进系统', en: 'Thruster' }, val: state.thruster_status },
        { key: 'depth_keeping', label: { zh: '定深控制', en: 'Depth Hold' }, val: state.depth_keeping_status },
        { key: 'vision', label: { zh: '水下视觉', en: 'Vision' }, val: state.vision_status },
        { key: 'sonar', label: { zh: '声呐系统', en: 'Sonar' }, val: state.sonar_status },
        { key: 'arm', label: { zh: '机械臂', en: 'Robotic Arm' }, val: state.arm_status },
        { key: 'end_effector', label: { zh: '末端工具', en: 'End Effector' }, val: state.end_effector_status },
        { key: 'acoustic_comms', label: { zh: '水声通信', en: 'Acoustic Comms' }, val: state.acoustic_comms_status },
        { key: 'tether_connection', label: { zh: '脐带缆', en: 'Tether' }, val: state.tether_connection_status },
      ];

      subsystems.forEach(sub => {
        const valStr = String(sub.val || 'unknown').toLowerCase();
        const isOk = valStr === 'normal' || valStr === 'available' || valStr === 'ok';
        const isDegraded = valStr === 'degraded' || valStr === 'warning';
        const isUnknown = valStr === 'unknown';
        const statusClass = isUnknown ? 'subsys-unknown' : isOk ? 'subsys-ok' : (isDegraded ? 'subsys-warn' : 'subsys-err');
        const icon = isUnknown ? '⚪' : isOk ? '🟢' : (isDegraded ? '🟡' : '🔴');

        const item = document.createElement('div');
        item.className = `telemetry-subsys-item ${statusClass}`;
        item.innerHTML = `
          <span class="subsys-indicator">${icon}</span>
          <span class="subsys-name">${escapeHtml(sub.label[currentLang])}</span>
          <span class="subsys-status-text">${escapeHtml(translateEnv(isUnknown ? null : sub.val))}</span>
        `;
        subsysGrid.appendChild(item);
      });
      subsysSection.appendChild(subsysGrid);
      card.appendChild(subsysSection);

      // 4. Metadata footer (Time and version)
      const meta = document.createElement('div');
      meta.className = 'telemetry-card-meta';
      const timeStr = freshness.updated_at || snapshot.updated_at || snapshotState.updated_at || '';
      const verStr = snapshot.state_version !== undefined ? snapshot.state_version : (snapshotState.version !== undefined ? snapshotState.version : '');
      const verified = currentTelemetry && validationStatus === 'valid' && !cs.error && cs.source !== 'stale_validation_result';
      const validationLabel = cs.source === 'stale_validation_result'
        ? (currentLang === 'zh' ? '校验结果已过期' : 'Validation is stale')
        : cs.error ? (currentLang === 'zh' ? '校验未完成' : 'Validation incomplete')
        : runtimePending
          ? (currentLang === 'zh' ? '等待运行条件校验' : 'Runtime validation pending')
          : verified ? (currentLang === 'zh' ? '✓ 即时核验通过' : '✓ Pre-check Verified')
          : (currentLang === 'zh' ? '尚未通过即时核验' : 'Pre-check not passed');
      meta.innerHTML = `
        <span>🕒 ${currentLang === 'zh' ? '遥测更新时间' : 'Updated'}: ${escapeHtml(timeStr || (currentLang === 'zh' ? '未知' : 'Unknown'))}</span>
        ${verStr !== '' ? `<span>·</span><span>${currentLang === 'zh' ? '状态版本' : 'Ver'}: v${escapeHtml(String(verStr))}</span>` : ''}
        <span class="${verified ? 'telemetry-verified-tag' : 'telemetry-validation-status'}">${validationLabel}</span>
      `;
      card.appendChild(meta);

      // 5. Actions
      const actionsDiv = document.createElement('div');
      actionsDiv.className = 'telemetry-card-actions';

      const canConfirm = Boolean(uiState.actions && (uiState.actions.can_confirm || uiState.actions.can_publish));
      if (canConfirm) {
        const confirmBtn = document.createElement('button');
        confirmBtn.type = 'button';
        confirmBtn.className = 'btn-telemetry-confirm-publish';
        confirmBtn.innerHTML = `<span>🚀</span><span>${currentLang === 'zh' ? '确认参数并发布任务' : 'Confirm & Publish Task'}</span>`;
        confirmBtn.addEventListener('click', async (e) => {
          e.stopPropagation();
          if (!isCurrentCard(card) || isSending || typeof window.sendMessage !== 'function') return;
          const submitGen = sessionGeneration;
          const originalLabel = confirmBtn.innerHTML;
          confirmBtn.disabled = true;
          card.classList.add('warning-card-resolving');
          confirmBtn.innerHTML = `<span>⏳</span><span>${currentLang === 'zh' ? '正在发布任务...' : 'Publishing...'}</span>`;
          try {
            await window.sendMessage(currentLang === 'zh' ? '确认发布' : 'Confirm publication');
          } finally {
            if (submitGen === sessionGeneration && isCurrentCard(card)) {
              confirmBtn.disabled = false;
              card.classList.remove('warning-card-resolving');
              confirmBtn.innerHTML = originalLabel;
            }
          }
        });
        actionsDiv.appendChild(confirmBtn);
      }

      const refreshBtn = document.createElement('button');
      const refreshStatus = document.createElement('p');
      refreshStatus.className = 'telemetry-refresh-status';
      refreshStatus.role = 'status';
      refreshStatus.hidden = true;
      card.appendChild(refreshStatus);
      refreshBtn.type = 'button';
      refreshBtn.className = 'btn-telemetry-refresh';
      refreshBtn.innerHTML = `<span>🔄</span><span>${currentLang === 'zh' ? '刷新遥测' : 'Refresh Telemetry'}</span>`;
      refreshBtn.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (!isCurrentCard(card) || isSending) return;
        const origText = refreshBtn.innerHTML;
        refreshBtn.disabled = true;
        refreshBtn.innerHTML = `<span>⏳</span><span>${currentLang === 'zh' ? '正在刷新...' : 'Refreshing...'}</span>`;
        const refreshGeneration = sessionGeneration;
        refreshStatus.hidden = true;
        try {
          const refreshed = await refreshSessionStateAfterReload();
          if (refreshGeneration !== sessionGeneration) return;
          if (refreshed && botMsgDiv && lastResponseData?.ui_state) {
            renderDecisionCardInBubble(botMsgDiv, lastResponseData.ui_state);
          } else if (isCurrentCard(card)) {
            refreshStatus.textContent = currentLang === 'zh'
              ? '刷新失败，请重试；当前仍为上次快照。'
              : 'Refresh failed. Please retry; the previous snapshot is still shown.';
            refreshStatus.hidden = false;
          }
        } catch (err) {
          console.warn('Refresh telemetry failed', err);
        } finally {
          if (isCurrentCard(card)) {
            refreshBtn.disabled = false;
            refreshBtn.innerHTML = origText;
          }
        }
      });
      actionsDiv.appendChild(refreshBtn);

      const modifyBtn = document.createElement('button');
      modifyBtn.type = 'button';
      modifyBtn.className = 'btn-modify-warning-task';
      modifyBtn.textContent = currentLang === 'zh' ? '修改任务参数' : 'Modify Parameters';
      modifyBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (!isCurrentCard(card) || isSending) return;
        const input = document.getElementById('messageInput');
        if (input) {
          if (!input.value.trim()) input.value = currentLang === 'zh' ? '修改任务：' : 'Modify task: ';
          globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
          input.focus();
        }
      });
      actionsDiv.appendChild(modifyBtn);

      card.appendChild(actionsDiv);
      wrapper.appendChild(card);
      return card;
    }

    function getSlotUiLabel(slot) {
      if (slot && slot.key === 'payload') {
        return currentLang === 'zh' ? '载荷' : 'Payload';
      }
      const labelObj = slot?.label || {};
      if (currentLang === 'en') {
        if (typeof FIELDS !== 'undefined' && slot?.key && FIELDS[slot.key]?.en) {
          return FIELDS[slot.key].en;
        }
        if (typeof labelObj === 'string') return labelObj;
        if (labelObj.en && labelObj.en !== labelObj.zh) return labelObj.en;
        return labelObj.zh || slot?.key || '';
      }
      if (typeof slot.label === 'string') return slot.label;
      return slot.label?.[currentLang] || slot.label?.zh || slot.key;
    }

    function buildPayloadSections(slot) {
      const supportedGroups = slot.payload_groups || {};
      const onboardGroups = slot.onboard_payload_groups || {};
      const allowedSet = new Set(Array.isArray(slot.allowed_values) ? slot.allowed_values : []);
      if (!Object.keys(supportedGroups).length && !Object.keys(onboardGroups).length) {
        // Before a model is chosen, the task supplies a flat payload catalog.
        return allowedSet.size ? [{
          key: 'Other_sensor', mode: 'multiple', onboard: [], options: Array.from(allowedSet),
          title: currentLang === 'zh' ? '可选载荷' : 'Available Payloads',
        }] : [];
      }

      const currentTaskType = (
        lastResponseData?.ui_state?.task_type_key ||
        (slot && slot.task_type_key) ||
        ''
      );
      const isPipelineBurial = currentTaskType === 'pipeline_burial';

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
      ];

      // 只有管缆埋设任务才会提供作业工具，其他任务不提供
      if (isPipelineBurial) {
        sectionDefs.push({
          key: 'Operation_tool',
          title: currentLang === 'zh' ? '作业工具' : 'Operation Tools',
          mode: 'multiple',
        });
      }

      return sectionDefs.map(def => {
        const onboard = Array.isArray(onboardGroups[def.key]) ? onboardGroups[def.key] : [];
        const rawOptions = Array.isArray(supportedGroups[def.key]) ? supportedGroups[def.key] : [];
        const options = rawOptions.filter(item => {
          if (!allowedSet.has(item)) return false;
          // 已搭载的硬件本身不作为“可扩展/可替换”选项 Chip 展示，统一显示在“已搭载/原装”区域
          if (onboard.includes(item)) {
            return false;
          }
          return true;
        });
        return { ...def, onboard, options };
      }).filter(section => {
        if (section.key === 'Mechanical_arm' || section.key === 'End_effector') return true;
        // 动力模块：只有含有滑靴/滑橇/履带的机器人才会显示替换，不然不显示
        if (section.key === 'Propulsion_module') {
          const hasSkidOrCrawler = [...section.onboard, ...section.options].some(item =>
            typeof item === 'string' && (item.includes('滑靴') || item.includes('滑橇') || item.includes('履带'))
          );
          if (!hasSkidOrCrawler) return false;
        }
        return section.onboard.length > 0 || section.options.length > 0;
      });
    }

    function renderPayloadSelector(slot, bar) {
      const sections = buildPayloadSections(slot);
      if (sections.length === 0) return false;
      const formatOptionLabel = (val) => (currentLang === 'en' && typeof VALUES !== 'undefined' && VALUES[String(val)]?.en)
        ? VALUES[String(val)].en : String(val);

      const labelText = getSlotUiLabel(slot);
      // 状态反显 (State Hydration)
      const existingValues = new Set();
      const rawSlotVal = slot.value ?? slot.candidate_value;
      if (Array.isArray(rawSlotVal)) {
        rawSlotVal.forEach(v => { if (typeof v === 'string') existingValues.add(v); });
      } else if (typeof rawSlotVal === 'string' && rawSlotVal) {
        existingValues.add(rawSlotVal);
      }

      const selected = {
        Mechanical_arm: null,
        End_effector: null,
        Visual_sensor: null,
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
            if (sec.mode === 'single') {
              selected[sec.key] = opt;
            } else {
              selected[sec.key].add(opt);
            }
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

      const isPermanentCamera = item => item.includes('云台');
      const usesGripper = (key, item) => key === 'End_effector' && /探头|采样/.test(item);
      const getSelectedList = () => {
        const result = new Set();
        sections.forEach(sec => {
          const choice = selected[sec.key];
          if (sec.mode === 'single') {
            if (choice) result.add(choice);
            for (const item of sec.onboard) {
              if (!choice || usesGripper(sec.key, choice) || (sec.key === 'Visual_sensor' && isPermanentCamera(item))) {
                result.add(item);
              }
            }
          } else {
            if (sec.key !== 'Navigation_sensor') {
              for (const item of sec.onboard) result.add(item);
            }
            for (const item of choice) result.add(item);
          }
        });
        return Array.from(result);
      };

      const updateStyles = () => {
        buttonsBySection.forEach((buttons, sectionKey) => {
          buttons.forEach((btn, val) => {
            const isSelected = selected[sectionKey] instanceof Set
              ? selected[sectionKey].has(val)
              : selected[sectionKey] === val;
            const displayVal = formatOptionLabel(val);
            btn.classList.toggle('selected', isSelected);
            btn.textContent = isSelected ? `✓ ${displayVal}` : displayVal;
          });
        });

        // 更新方案 A 对调槽位 UI 状态
        exchangeRefsBySection.forEach((refs, sectionKey) => {
          const activeVal = selected[sectionKey];
          const hasActive = Boolean(activeVal);

          if (sectionKey === 'End_effector' && hasActive) {
            // 智能识别末端设备物理模式：探头/采样类为夹爪持握，剪切/扭矩/工具类为接口替换
            const isHolding = usesGripper(sectionKey, activeVal);
            const isReplaced = !isHolding;

            refs.onboardSlot.classList.toggle('is-replaced', isReplaced);
            if (refs.onboardBadge) {
              refs.onboardBadge.className = isHolding ? 'badge-holding' : 'badge-replaced';
              refs.onboardBadge.textContent = isHolding
                ? (currentLang === 'zh' ? '[夹爪持握]' : '[Jaw Clamping]')
                : (currentLang === 'zh' ? '[将被覆盖]' : '[Will Cover]');
            }
            refs.arrow.classList.add('active');
            refs.targetSlot.classList.add('active');
            const activeLabel = formatOptionLabel(activeVal);
            refs.targetValEl.textContent = isHolding
              ? (currentLang === 'zh' ? `持握: ${activeLabel}` : `Clamped: ${activeLabel}`)
              : activeLabel;
          } else {
            const isReplaced = hasActive;
            refs.onboardSlot.classList.toggle('is-replaced', isReplaced);
            if (refs.onboardBadge) {
              refs.onboardBadge.className = 'badge-replaced';
              refs.onboardBadge.textContent = isReplaced
                ? (currentLang === 'zh' ? '[将被覆盖]' : '[Will Cover]')
                : '';
            }
            refs.arrow.classList.toggle('active', isReplaced);
            refs.targetSlot.classList.toggle('active', isReplaced);
            refs.targetValEl.textContent = isReplaced
              ? formatOptionLabel(activeVal)
              : (currentLang === 'zh' ? '未替换 (维持默认)' : 'Default (No Swap)');
          }
        });

        const selectedList = getSelectedList();
        summary.textContent = selectedList.length > 0
          ? (currentLang === 'zh' ? `已选 ${selectedList.length} 项` : `${selectedList.length} selected`)
          : (currentLang === 'zh' ? '未选择' : 'No selection');
        confirmBtn.style.display = selectedList.length > 0 ? 'inline-flex' : 'none';
        confirmBtn.textContent = currentLang === 'zh' ? `确认配置 (${selectedList.length})` : `Confirm Payloads (${selectedList.length})`;
      };

      const armSection = sections.find(s => s.key === 'Mechanical_arm');
      const hasArmCapability = Boolean(armSection && (armSection.onboard.length > 0 || armSection.options.length > 0));

      sections.forEach(section => {
        const isArmRelated = section.key === 'Mechanical_arm' || section.key === 'End_effector';
        const isDisabledNoArm = isArmRelated && !hasArmCapability;

        const card = document.createElement('div');
        card.className = `payload-section-card ${section.mode} ${isDisabledNoArm ? 'disabled' : ''}`;

        const cardHeader = document.createElement('div');
        cardHeader.className = 'payload-section-header';
        const cardTitle = document.createElement('div');
        cardTitle.className = 'payload-section-title';
        cardTitle.textContent = section.title;
        const cardMode = document.createElement('div');
        cardMode.className = 'payload-section-mode';
        if (isDisabledNoArm) {
          cardMode.textContent = currentLang === 'zh' ? '本型号无机械臂' : 'No Arm Installed';
          cardMode.style.color = 'var(--error-color, #C81E3A)';
        } else {
          cardMode.textContent = section.mode === 'single'
            ? (currentLang === 'zh' ? '单选替换' : 'Single Swap')
            : (currentLang === 'zh' ? '多选' : 'Multiple');
        }
        cardHeader.appendChild(cardTitle);
        cardHeader.appendChild(cardMode);
        card.appendChild(cardHeader);

        // 方案 A：单选替换类卡片 - 显式通道插槽体系 (Explicit Channel Slot System)
        if (section.mode === 'single') {
          const channelListContainer = document.createElement('div');
          channelListContainer.className = 'payload-channel-list';

          // 识别并拆分主替换通道与常驻辅助通道 (如 云台摄像机)
          const primaryOnboard = [];
          const permanentOnboard = [];

          section.onboard.forEach(item => {
            // 云台摄像机等辅助观察设备作为常驻硬件
            if (section.key === 'Visual_sensor' && isPermanentCamera(item)) {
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
            onboardValEl.textContent = primaryOnboard.map(formatOptionLabel).join(currentLang === 'zh' ? '、' : ' / ');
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
            permValEl.textContent = permanentOnboard.map(formatOptionLabel).join(currentLang === 'zh' ? '、' : ' / ');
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
            chip.textContent = formatOptionLabel(val);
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
          btn.textContent = formatOptionLabel(val);
          btn.addEventListener('click', () => {
            if (selected[section.key] instanceof Set) {
              if (selected[section.key].has(val)) selected[section.key].delete(val);
              else selected[section.key].add(val);
            } else {
              selected[section.key] = selected[section.key] === val ? null : val;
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

      confirmBtn.addEventListener('click', async () => {
        const selectedList = getSelectedList();
        if (!isSending && selectedList.length > 0) {
          const fieldSelectionText = currentLang === 'en'
            ? `Confirm Payload: ${selectedList.join(', ')}`
            : `确认选择载荷：${selectedList.join('、')}`;
          messageInput.value = fieldSelectionText;
          globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
          confirmBtn.disabled = true;
          confirmBtn.textContent = currentLang === 'zh' ? '已选择，正在同步...' : 'Selected, syncing...';
          try {
            // The sidebar reflects backend results, never an unsaved selection.
            await sendMessage(fieldSelectionText);
          } finally {
            confirmBtn.disabled = false;
            updateStyles();
          }
        }
      });
      panel.appendChild(confirmBtn);
      if (slot.editing) {
        const cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'payload-selector-cancel';
        cancelBtn.textContent = currentLang === 'zh' ? '取消修改' : 'Cancel Changes';
        cancelBtn.addEventListener('click', () => {
          if (!isSending) sendMessage(currentLang === 'zh' ? '取消载荷修改' : 'Cancel payload modification');
        });
        panel.appendChild(cancelBtn);
      }
      updateStyles();
      bar.appendChild(panel);
      return true;
    }

    function renderGenericListSelector(slot, bar) {
      const formatOptionLabel = (val) => (currentLang === 'en' && typeof VALUES !== 'undefined' && VALUES[String(val)]?.en)
        ? VALUES[String(val)].en : String(val);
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
          const displayVal = formatOptionLabel(val);
          btn.classList.toggle('selected', isSelected);
          btn.textContent = isSelected ? `✓ ${displayVal}` : displayVal;
        });
        const count = selectedValues.size;
        confirmBtn.style.display = count > 0 ? 'inline-flex' : 'none';
        confirmBtn.textContent = currentLang === 'zh' ? `确认选择 (${count}项)` : `Confirm (${count})`;
      };

      slot.allowed_values.forEach(val => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'option-chip-btn';
        btn.textContent = formatOptionLabel(val);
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
          messageInput.value = fieldSelectionText;
          globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
          sendMessage(fieldSelectionText);
        }
      });

      groupDiv.appendChild(confirmBtn);
      updateChipStyles();
      bar.appendChild(groupDiv);
    }

    function renderOptionChips(uiState) {
      const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;
      const oldBar = document.getElementById('seagent-option-chips-bar');
      if (oldBar) oldBar.remove();

      if (!uiState || !uiState.slots) return;
      if (uiState.read_only || uiState.phase === 'confirming' || uiState.phase === 'done' || uiState.phase === 'rejected') return;

      const slots = Array.isArray(uiState.slots) ? uiState.slots : [];
      const missingSlots = slots.filter(s => s.status !== 'valid');
      const editingSlot = slots.find(s => s.key === uiState.editing_slot);
      const currentlyAskedSlots = editingSlot ? [editingSlot] : missingSlots.slice(0, 3);

      const listSlotsWithAllowed = currentlyAskedSlots.filter(s => {
        const schemaType = s.schema_type || s.type;
        const listSelectionCompleted = (
          s.status === 'valid' &&
          Array.isArray(s.value) &&
          s.value.length > 0
        );
        const hasOnboardPayload = s.key === 'payload' && Object.values(s.onboard_payload_groups || {})
          .some(items => Array.isArray(items) && items.length > 0);
        return schemaType === 'list' &&
               (!listSelectionCompleted || s === editingSlot) &&
               Array.isArray(s.allowed_values) &&
               (s.allowed_values.length > 0 || hasOnboardPayload);
      });

      if (listSlotsWithAllowed.length === 0) return;

      const bar = document.createElement('div');
      bar.id = 'seagent-option-chips-bar';
      bar.className = 'option-chips-bar';

      listSlotsWithAllowed.forEach(slot => {
        if (slot.key === 'payload' && renderPayloadSelector({...slot, editing: slot === editingSlot}, bar)) {
          return;
        }
        renderGenericListSelector(slot, bar);
      });

      if (bar.childElementCount === 0) return;
      messageContainer.appendChild(bar);
      if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
      globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
    }

    async function updateSimulatedTime(isInit = false) {
      document.getElementById('hint-simtime').innerText = I18N[currentLang].simtimeHint +
        (currentLang === 'zh' ? ' · 上海时间 (UTC+08:00)' : ' · Shanghai time (UTC+08:00)');
      try {
        const res = await fetch(API_BASE + '/api/time/current');
        const data = await res.json();
        if (data.code === 200) {
          const rawTime = String(data.current_time || '');
          const dt = new Date(/[zZ]$|[+-]\d{2}:\d{2}$/.test(rawTime) ? rawTime : rawTime + '+08:00');
          if (Number.isNaN(dt.getTime())) return;
          const formatted = dt.toLocaleString(currentLang === 'zh' ? 'zh-CN' : undefined,
            { timeZone: 'Asia/Shanghai', hourCycle: 'h23' });
          const display = document.getElementById('simulatedTimeDisplay');
          display.innerText = formatted;
          display.dateTime = dt.toISOString();

          const picker = document.getElementById('timePicker');
          if (picker && (isInit || !isTimePickerEditing)) {
            const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
              timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
              hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
            }).formatToParts(dt).map(part => [part.type, part.value]));
            const localValue = `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}`;
            if (picker.value !== localValue) {
              picker.value = localValue;
            }
          }
        } else {
          console.warn('获取模拟时间失败:', data);
        }
      } catch (err) {
        console.error('获取模拟时间网络错误:', err);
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
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ time: timeValue + '+08:00' }),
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

    function setAsrStatus(message, visible = true, stateMeta = null) {
      lastAsrPanelState = visible ? stateMeta : null;
      asrPanel.classList.toggle('visible', visible);
      asrPanel.innerHTML = message ? message : '';
    }

    function renderAsrNormalization(data, autoSent = false) {
      const rawText = (data.text || data.transcript || '').trim();
      const correctedText = (data.corrected_text || rawText).trim();
      const displayCorrected = (currentLang === 'en' && rawText && !hasChinese(rawText) && hasChinese(correctedText))
        ? rawText
        : correctedText;
      const replacements = Array.isArray(data.replacements) ? data.replacements : [];
      const warnings = Array.isArray(data.warnings) ? data.warnings : [];
      let html = `<strong>${I18N[currentLang].rawTranscript}</strong>${escapeHtml(rawText)}<br>`;
      html += `<strong>${I18N[currentLang].correctedTranscript}</strong>${escapeHtml(displayCorrected)}<br>`;
      const listSep = currentLang === 'zh' ? '；' : '; ';
      if (replacements.length) {
        html += `<strong>${I18N[currentLang].replacementList}</strong><div class="asr-replacements">`;
        html += replacements.map(item => {
          const evidence = Array.isArray(item.evidence) ? item.evidence.join(listSep) : '';
          return `<div class="asr-replacement"><del>${escapeHtml(item.source || '')}</del>`
            + ` <span aria-hidden="true">→</span> <ins>${escapeHtml(item.target || '')}</ins>`
            + (evidence ? ` <span class="asr-evidence">(${escapeHtml(evidence)})</span>` : '') + '</div>';
        }).join('');
        html += '</div>';
      }
      if (warnings.length) {
        html += `<strong>${I18N[currentLang].warningsLabel}</strong>${escapeHtml(warnings.join(listSep))}<br>`;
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

    async function uploadAudioForAsr(audioBlob, signal, transcriptLang) {
      const formData = new FormData();
      formData.append('audio', audioBlob, 'voice_input.wav');
      formData.append('language', transcriptLang === 'en' ? 'English' : 'Chinese');
      if (transcriptLang === 'en') formData.append('translate_to_chinese', 'false');

      const res = await fetch(API_BASE + '/api/asr', {
        method: 'POST',
        body: formData,
        signal: signal,
      });

      const data = await res.json();
      if (!res.ok || data.code !== 200) {
        throw new Error(data.msg || (currentLang === 'zh' ? 'ASR 转写失败' : 'ASR transcription failed'));
      }
      return data;
    }

    function updateVoiceControls() {
      voiceBtn.setAttribute('aria-pressed', String(isRecording));
      voiceBtn.setAttribute('aria-label', currentLang === 'zh'
        ? (isRecording ? '停止录音并转写' : '开始语音输入')
        : (isRecording ? 'Stop recording and transcribe' : 'Start voice input'));
      const cancel = document.getElementById('voiceCancelBtn');
      if (cancel) {
        cancel.hidden = !isRecording && !isStartingVoice && !asrAbortController;
        cancel.textContent = currentLang === 'zh' ? '取消' : 'Cancel';
      }
      const elapsed = document.getElementById('voiceElapsed');
      if (!isRecording) {
        if (updateVoiceControls.timer) clearInterval(updateVoiceControls.timer);
        updateVoiceControls.timer = null;
        if (elapsed) elapsed.hidden = true;
        return;
      }
      if (!elapsed) return;
      elapsed.hidden = false;
      if (updateVoiceControls.timer) return;
      const started = Date.now();
      const tick = () => {
        const seconds = Math.floor((Date.now() - started) / 1000);
        elapsed.textContent = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
      };
      tick();
      updateVoiceControls.timer = setInterval(tick, 1000);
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

    async function cancelVoiceActivity() {
      cancelVoiceActivity.version = (cancelVoiceActivity.version || 0) + 1;
      if (asrAbortController) {
        try { asrAbortController.abort(); } catch (e) {}
      }
      asrAbortController = null;
      isRecording = false;
      if (typeof updateVoiceControls === 'function') updateVoiceControls();
      await releaseVoiceRecordingResources();
      recordedChunks = [];

      const audioWaveformWrapper = document.getElementById('audioWaveformWrapper');
      if (audioWaveformWrapper) audioWaveformWrapper.style.display = 'none';
      voiceBtn.classList.remove('recording');
      voiceBtn.textContent = I18N[currentLang].voiceBtn;
      setAsrStatus('', false);
    }

    async function startVoiceRecording() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error(I18N[currentLang].voiceNotSupport);
      }

      const recordingGeneration = sessionGeneration;
      const voiceVersion = cancelVoiceActivity.version || 0;
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true
        }
      });
      if (recordingGeneration !== sessionGeneration || voiceVersion !== (cancelVoiceActivity.version || 0)) {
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
        let energy = 0;
        for (let index = 0; index < input.length; index++) energy += input[index] * input[index];
        const level = Math.min(1, Math.sqrt(energy / input.length) * 8);
        const waveform = document.getElementById('audioWaveformWrapper');
        if (waveform) waveform.style.setProperty('--voice-level', String(level));
      };

      recorderSource.connect(recorderProcessor);
      recorderProcessor.connect(audioContext.destination);

      isRecording = true;
      voiceBtn.classList.add('recording');
      voiceBtn.textContent = I18N[currentLang].voiceStop;
      updateVoiceControls();
      setAsrStatus(I18N[currentLang].voiceRecording, true, { type: 'i18n', key: 'voiceRecording' });

      // Show center pulsing visual
      document.getElementById("audioWaveformWrapper").style.display = "flex";
    }

    async function stopVoiceRecording() {
      const asrGeneration = sessionGeneration;
      const voiceVersion = cancelVoiceActivity.version || 0;
      isRecording = false;
      if (typeof updateVoiceControls === 'function') updateVoiceControls();
      voiceBtn.classList.remove('recording');
      voiceBtn.textContent = I18N[currentLang].voiceBtn;

      // Hide center pulsing visual
      document.getElementById("audioWaveformWrapper").style.display = "none";

      const chunks = recordedChunks;
      recordedChunks = [];
      await releaseVoiceRecordingResources();
      if (asrGeneration !== sessionGeneration) return;
      if (voiceVersion !== (cancelVoiceActivity.version || 0)) return;

      if (!chunks.length) {
        setAsrStatus(I18N[currentLang].voiceNoAudio, true, { type: 'i18n', key: 'voiceNoAudio' });
        return;
      }

      const samples = mergeFloat32Chunks(chunks);
      const audioBlob = encodeWav(samples, recordingSampleRate);

      setAsrStatus(I18N[currentLang].voiceTranscribing, true, { type: 'i18n', key: 'voiceTranscribing' });
      voiceBtn.disabled = true;

      const controller = new AbortController();
      asrAbortController = controller;
      if (typeof updateVoiceControls === 'function') updateVoiceControls();
      try {
        const transcriptLang = currentLang;
        const data = await uploadAudioForAsr(audioBlob, controller.signal, transcriptLang);
        if (asrGeneration !== sessionGeneration) return;
        if (controller.signal.aborted || voiceVersion !== (cancelVoiceActivity.version || 0)) return;
        const transcript = (
          transcriptLang === 'en'
            ? (data.text || data.transcript || data.corrected_text || '')
            : (data.corrected_text || data.text || data.transcript || '')
        ).trim();
        const directToLlm = data.direct_to_llm !== false;

        if (!transcript) {
          setAsrStatus(I18N[currentLang].voiceEmptyText, true, { type: 'i18n', key: 'voiceEmptyText' });
          return;
        }

        const hasRiskOrChanges = (data.warnings && data.warnings.length > 0) ||
                                 (data.replacements && data.replacements.length > 0) ||
                                 !!data.normalization_changed;
        const shouldAutoSend = transcriptLang !== 'en' && directToLlm && !hasRiskOrChanges && !messageInput.value.trim();

        if (shouldAutoSend) {
          setAsrStatus(renderAsrNormalization(data, true), true, { type: 'normalization', data, autoSent: true });
          await sendMessage(transcript, { source: 'voice' });
        } else {
          messageInput.value = messageInput.value.trim()
            ? messageInput.value + '\n' + transcript : transcript;
          globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
          setAsrStatus(renderAsrNormalization(data, false), true, { type: 'normalization', data, autoSent: false });
          messageInput.focus();
        }
      } catch (err) {
        if (err.name === 'AbortError' || controller.signal.aborted || asrGeneration !== sessionGeneration) return;
        const suffix = escapeHtml(err.message || err);
        setAsrStatus(`${I18N[currentLang].voiceError}${suffix}`, true, { type: 'i18n', key: 'voiceError', suffix });
      } finally {
        if (asrAbortController === controller) asrAbortController = null;
        if (asrGeneration === sessionGeneration) {
          if (typeof updateVoiceControls === 'function') updateVoiceControls();
          applyInteractionState(currentActions, currentReadOnly);
        }
      }
    }

    async function toggleVoiceRecording() {
      if (isStartingVoice || asrAbortController || isSending || !currentActions.can_send) return;
      const voiceGeneration = sessionGeneration;
      const voiceVersion = cancelVoiceActivity.version || 0;
      try {
        if (isRecording) {
          await stopVoiceRecording();
        } else {
          isStartingVoice = true;
          applyInteractionState(currentActions, currentReadOnly);
          updateVoiceControls();
          await startVoiceRecording();
        }
      } catch (err) {
        if (voiceGeneration !== sessionGeneration || voiceVersion !== (cancelVoiceActivity.version || 0)) return;
        isRecording = false;
        await releaseVoiceRecordingResources();
        voiceBtn.classList.remove('recording');
        voiceBtn.textContent = I18N[currentLang].voiceBtn;
        voiceBtn.disabled = false;
        const suffix = escapeHtml(err.message || err);
        setAsrStatus(`${I18N[currentLang].voiceNotAvailable}${suffix}`, true, { type: 'i18n', key: 'voiceNotAvailable', suffix });
      } finally {
        isStartingVoice = false;
        updateVoiceControls();
        applyInteractionState(currentActions, currentReadOnly);
      }
    }

    // ==================== 历史记录功能 ====================
    function renderHistoryList(records) {
      const listDiv = document.getElementById('historyList');
      if (!listDiv) return;
      if (!Array.isArray(records) || records.length === 0) {
        listDiv.innerHTML = `<div style="padding:8px; color:var(--text-secondary);">${I18N[currentLang].historyNone}</div>`;
        return;
      }
      let html = '';
      const locale = currentLang === 'zh' ? 'zh-CN' : undefined;
      for (const rec of records) {
        const localizedType = translateValue('task_type_key', rec.task_type);
        html += `
          <div class="history-item" data-id="${escapeHtml(rec.id)}" style="padding:6px; border-bottom:1px solid var(--border-cyan, #D5E0FC); cursor:pointer; font-size:0.75rem;">
            <div><strong>${escapeHtml(rec.task_id)}</strong> (${escapeHtml(localizedType)})</div>
            <div style="font-size:0.65rem; color:var(--text-secondary);">${new Date(rec.saved_at).toLocaleString(locale)}</div>
          </div>
        `;
      }
      listDiv.innerHTML = html;
      document.querySelectorAll('.history-item').forEach(el => {
        el.addEventListener('click', async () => {
          const hid = el.getAttribute('data-id');
          await restoreHistory(hid);
          listDiv.style.display = 'none';
        });
      });
    }

    async function loadHistoryList() {
      const listDiv = document.getElementById('historyList');
      try {
        const res = await fetch(API_BASE + '/api/history/list');
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data.code !== 200) {
          if (listDiv) {
            listDiv.innerHTML = `<div class="history-error" style="padding:8px; color:var(--error-color, #C81E3A); font-size:0.75rem;">${escapeHtml(
              currentLang === 'zh'
                ? `加载历史列表失败：${data.msg || ('HTTP ' + res.status)}`
                : `Failed to load history: ${data.msg || ('HTTP ' + res.status)}`
            )}</div>`;
            listDiv.style.display = 'block';
          }
          return;
        }
        lastHistoryRecords = Array.isArray(data.data) ? data.data : [];
        renderHistoryList(lastHistoryRecords);
        if (listDiv.style.display === 'none') {
          listDiv.style.display = 'block';
        } else {
          listDiv.style.display = 'none';
        }
      } catch (err) {
        console.error('加载历史列表失败', err);
        if (listDiv) {
          listDiv.innerHTML = `<div class="history-error" style="padding:8px; color:var(--error-color, #C81E3A); font-size:0.75rem;">${escapeHtml(
            currentLang === 'zh'
              ? `加载历史列表失败：${err.message || err}`
              : `Failed to load history: ${err.message || err}`
          )}</div>`;
          listDiv.style.display = 'block';
        }
      }
    }

    async function restoreHistory(historyId) {
      const priorSession = sessionId;
      const priorResponse = lastResponseData;
      cancelActiveRequest();
      sessionGeneration++;
      window.sessionGeneration = sessionGeneration;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      const restoreSeq = ++currentRequestSeq;
      const restoreGen = sessionGeneration;
      await cancelVoiceActivity();
      if (restoreSeq !== currentRequestSeq || restoreGen !== sessionGeneration) return;
      currentAbortController = new AbortController();
      let effectiveSessionId = sessionId;
      if (!effectiveSessionId) {
        effectiveSessionId = 'temp_' + Date.now();
      }

      try {
        const res = await fetch(API_BASE + '/api/history/load', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ history_id: historyId, session_id: effectiveSessionId, restore_mode: 'fork', ...(currentLang === 'en' ? { lang: 'en' } : {}) }),
          signal: currentAbortController.signal,
        });
        const data = await res.json();
        if (restoreSeq !== currentRequestSeq || restoreGen !== sessionGeneration) return;
        if (data.code !== 200) {
          alert(I18N[currentLang].restoreFailed + (data.msg || 'unknown'));
          return;
        }
        if (data.session_id) sessionId = data.session_id;
        else sessionId = effectiveSessionId;
        try { localStorage.setItem('seagent_session_id', sessionId); } catch(e){}

        messageContainer.innerHTML = '';
        for (const msg of data.conversation_history) {
          addMessage(msg.role, msg.content, { restored: true });
        }
        messageContainer.scrollTop = messageContainer.scrollHeight;
        globalThis.window?.SEAgentWorkspace?.followLatest?.(true);

        // Issue #31: 优先使用 ui_state 恢复状态
        if (data.ui_state) {
          updateSidebar(data, { origin: 'restore' });
          // applyInteractionState 已在 updateSidebar 内调用
          if (data.ui_state.phase === 'done' || data.ui_state.read_only) {
            addMessage('bot', I18N[currentLang].historyLoadedReadOnly);
          }
        } else {
          // compat 路径
          const isCompleted = (data.phase === 'done');
          updateSidebar({
            task_type: data.task_type,
            emergency: data.mode === 'emergency',
            collected: data.built_json,
            missing: data.missing,
            published_task_intent: isCompleted ? data.published_task_intent : null,
            final_json: isCompleted ? data.built_json : null
          }, { origin: 'restore' });
          if (isCompleted) {
            messageInput.disabled = true;
            sendBtn.disabled = true;
            addMessage('bot', I18N[currentLang].historyLoadedReadOnly);
          } else {
            document.getElementById('resultCard').style.display = 'none';
            messageInput.disabled = false;
            sendBtn.disabled = false;
          }
        }

        if (data.preserved_draft_history_id) {
          const notice = addMessage('bot', currentLang === 'zh'
            ? '原草稿已保存到历史记录，所选历史已在新会话中打开。'
            : 'Your previous draft was saved to history. The selected history is open in a new session.',
          { kind: 'system' });
          notice.classList.add('preserved-draft-notice');
          const openDraft = document.createElement('button');
          openDraft.type = 'button';
          openDraft.className = 'session-recovery-btn';
          openDraft.textContent = currentLang === 'zh' ? '打开原草稿' : 'Open previous draft';
          const restoredSession = sessionId;
          let noticeGeneration = sessionGeneration;
          openDraft.addEventListener('click', async () => {
            if (isSending || openDraft.disabled || restoredSession !== sessionId ||
                noticeGeneration !== sessionGeneration) return;
            openDraft.disabled = true;
            await restoreHistory(data.preserved_draft_history_id);
            if (notice.isConnected && restoredSession === sessionId) {
              // A failed restore retains this notice and can be retried.
              noticeGeneration = sessionGeneration;
              openDraft.disabled = false;
            }
          });
          notice.querySelector('.bubble-wrapper').appendChild(openDraft);
        }
        document.getElementById('historyList').style.display = 'none';
      } catch (err) {
        if (err.name === 'AbortError') return;
        console.error('还原历史失败', err);
        alert(I18N[currentLang].restoreNetError);
      } finally {
        if (restoreSeq === currentRequestSeq && restoreGen === sessionGeneration) {
          isSending = false;
          currentAbortController = null;
          applyInteractionState(currentActions, currentReadOnly);
          // A failed restore retains this task, but its guarded controls need the new generation.
          if (priorResponse && lastResponseData === priorResponse && sessionId === priorSession) {
            updateSidebar(priorResponse, { origin: 'render' });
          }
        }
      }
    }

    async function sendMessage(msg, options = {}) {
      // Issue #31: isSending 防重发送
      if (isSending || !msg.trim() || isDone) return;
      const source = options.source || 'text';
      const expectedConfirmationToken = lastResponseData?.ui_state?.confirmation_token;
      const submittedDraft = messageInput.value.trim() === msg.trim();

      const showConfirmationConflict = failure => {
        if (failure?.error !== 'ConfirmationStale') return false;
        if (failure.session_id) {
          sessionId = failure.session_id;
          try { localStorage.setItem('seagent_session_id', sessionId); } catch (e) {}
        }
        if (failure.ui_state) updateSidebar(failure, { origin: 'refresh' });
        const notice = addMessage('bot', failure.msg || (currentLang === 'zh'
          ? '任务摘要或执行条件已变化，请重新核对当前摘要后确认。'
          : 'The task summary or execution conditions changed. Review the updated summary and confirm again.'));
        if (failure.ui_state && notice) renderDecisionCardInBubble(notice, failure.ui_state);
        return true;
      };

      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      const mySeq = ++currentRequestSeq;
      const myGen = sessionGeneration;
      const requestId = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `req_${Date.now()}_${mySeq}_${Math.random().toString(16).slice(2)}`;
      currentAbortController = new AbortController();
      addMessage('user', msg);
      if (submittedDraft) messageInput.value = '';
      globalThis.window?.SEAgentWorkspace?.resizeComposer?.();

      let data = {};
      let streamHandled = false;
      let accumulatedReply = '';
      let botMsgDiv = null;
      let streamReader = null;

      try {
        // 优先尝试基于 Server-Sent Events (SSE) 的流式交互
        try {
          if (window.ReadableStream && typeof TextDecoder !== 'undefined') {
            const streamRes = await fetch(API_BASE + '/api/chat/stream', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ session_id: sessionId, request_id: requestId, message: msg, source,
                expected_confirmation_token: expectedConfirmationToken, lang: currentLang }),
              signal: currentAbortController.signal,
            });
            if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;
            if (streamRes.status === 401) {
              if (submittedDraft || !messageInput.value.trim()) messageInput.value = msg;
              globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
              addMessage('bot', currentLang === 'zh'
                ? '连接凭据无效，请填写有效凭据后重新发送。'
                : 'Access credentials are required. Enter valid credentials and send again.');
              return;
            }

            if (!streamRes.ok && streamRes.status !== 404 && streamRes.status !== 405) {
              const failure = await streamRes.json();
              if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;
              if (showConfirmationConflict(failure)) return;
              if (failure && failure.error) {
                const errMsg = failure.msg || failure.message || (currentLang === 'zh' ? '请求处理异常' : 'Request failed');
                addMessage('bot', `⛔ ${currentLang === 'zh' ? '错误' : 'Error'} (${failure.error}): ${errMsg}`);
                return;
              }
              throw new Error(`Unexpected stream response (HTTP ${streamRes.status})`);
            }

            if (streamRes.ok && (streamRes.headers.get('content-type') || '').includes('text/event-stream')) {
              const reader = streamRes.body.getReader();
              streamReader = reader;
              const decoder = new TextDecoder();
              let streamBuffer = '';
              const engineFactory = typeof createTypewriterEngine === 'function'
                ? createTypewriterEngine
                : function(onChunk, onComplete) {
                    let cur = '';
                    return {
                      enqueue(t) { cur += t; if (onChunk) onChunk(cur, false); },
                      finish() { if (onChunk) onChunk(cur, true); if (onComplete) onComplete(cur); },
                      flush() { if (onChunk) onChunk(cur, true); if (onComplete) onComplete(cur); },
                      cancel() {},
                      getDisplayed() { return cur; }
                    };
                  };
              const typewriter = engineFactory((currentText, isFinal) => {
                if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;
                const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;
                if (!botMsgDiv) {
                  botMsgDiv = addMessage('bot', currentText, { kind: 'streaming' });
                } else {
                  if (botMsgDiv.dataset.messageKind === 'streaming-status') {
                    botMsgDiv.dataset.messageKind = 'streaming';
                  }
                  const bubble = botMsgDiv.querySelector('.bubble');
                  if (bubble) {
                    bubble.innerHTML = renderMessageContent(currentText, 'bot') + (isFinal ? '' : '<span class="streaming-cursor"></span>');
                  }
                  botMsgDiv.setAttribute('data-original', currentText);
                }
                if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
                globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
              });
              if (typeof activeTypewriter !== 'undefined') {
                activeTypewriter = typewriter;
              }

              while (true) {
                const { done, value } = await reader.read();
                if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) {
                  typewriter.cancel();
                  if (typeof activeTypewriter !== 'undefined' && activeTypewriter === typewriter) activeTypewriter = null;
                  return;
                }
                if (done) break;
                streamBuffer += decoder.decode(value, { stream: true });
                const lines = streamBuffer.split('\n');
                streamBuffer = lines.pop() || '';

                for (const rawLine of lines) {
                  const line = rawLine.trim();
                  if (line.startsWith('data: ')) {
                    const payloadStr = line.slice(6);
                    if (payloadStr === '[DONE]') continue;
                    try {
                      const parsed = JSON.parse(payloadStr);
                      if (parsed.status === 'connected' && parsed.session_id) {
                        sessionId = parsed.session_id;
                        try { localStorage.setItem('seagent_session_id', sessionId); } catch(e){}
                      } else if (parsed.step && !accumulatedReply) {
                        const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;
                        let stepMsg = parsed.message || (currentLang === 'zh' ? '正在分析与处理...' : 'Analyzing and processing...');
                        if (currentLang === 'en') {
                          const stepMap = {
                            '请求已接收，正在等待处理。': 'Request received, waiting to process.',
                            '正在审查请求合法性与全局门禁...': 'Reviewing request and safety gates...',
                            '正在分析指令意图与调度模式...': 'Analyzing request intent and routing mode...',
                            '正在抽取并归一化作业参数...': 'Extracting and normalizing task parameters...',
                            '正在组织知识库检索反馈...': 'Retrieving knowledge base evidence...',
                            '正在组织紧急干预响应...': 'Preparing emergency intervention response...',
                            '正在组织待确认反馈...': 'Preparing pending confirmation prompt...',
                            '正在生成已发布归档提示...': 'Preparing archived task notice...',
                            '正在生成复合任务提示...': 'Preparing compound request notice...',
                            '正在组织任务反馈与状态卡片...': 'Preparing task response and status card...',
                            '正在生成处理结果...': 'Generating response...',
                            '正在生成发布结果...': 'Preparing publication result...',
                            '正在更新槽位状态...': 'Updating task parameter state...',
                            '正在生成约束审查反馈...': 'Generating constraint review feedback...',
                          };
                          if (stepMap[stepMsg]) {
                            stepMsg = stepMap[stepMsg];
                          } else if (parsed.step === 'intent_routed') {
                            const mode = parsed.dialogue_mode || stepMsg.split(/[:：]/).pop().trim();
                            const modeLabels = {
                              task_collection: 'Task collection',
                              knowledge_qa: 'Knowledge Q&A',
                              emergency_intervention: 'Emergency intervention',
                              general_chat: 'General conversation',
                            };
                            stepMsg = mode ? `Intent routed: ${modeLabels[mode] || mode}` : 'Intent routing completed';
                          } else if (/[\u3400-\u4dbf\u4e00-\u9fff]/.test(stepMsg)) {
                            const codeFallback = {
                              queued: 'Request received, waiting to process.',
                              guard_check: 'Reviewing request and safety gates...',
                              intent_routing: 'Analyzing request intent and routing mode...',
                              slot_filling: 'Extracting and normalizing task parameters...',
                              translating: 'Preparing English response...',
                              synthesizing: 'Preparing response...',
                            };
                            stepMsg = codeFallback[parsed.step] || 'Processing request...';
                          }
                        }
                        const displayText = `⚡ ${stepMsg}`;
                        if (!botMsgDiv) {
                          botMsgDiv = addMessage('bot', displayText, { kind: 'streaming-status' });
                        } else if (botMsgDiv.dataset.messageKind === 'streaming-status') {
                          const bubble = botMsgDiv.querySelector('.bubble');
                          if (bubble) bubble.textContent = displayText;
                          botMsgDiv.setAttribute('data-original', displayText);
                        }
                        if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
                        globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
                      } else if (parsed.slot) {
                        const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;
                        if (!botMsgDiv) {
                          botMsgDiv = addMessage('bot', '', { kind: 'streaming' });
                        }
                        let slotContainer = botMsgDiv.querySelector('.bubble-slot-tags-container');
                        if (!slotContainer) {
                          slotContainer = document.createElement('div');
                          slotContainer.className = 'bubble-slot-tags-container';
                          const wrapper = botMsgDiv.querySelector('.bubble-wrapper') || botMsgDiv;
                          wrapper.appendChild(slotContainer);
                        }
                        const tagId = `slot-tag-${parsed.key}`;
                        let tagEl = slotContainer.querySelector(`#${tagId}`);
                        if (!tagEl) {
                          tagEl = document.createElement('span');
                          tagEl.id = tagId;
                          tagEl.className = 'bubble-slot-tag';
                          slotContainer.appendChild(tagEl);
                        }
                        const rawVal = (parsed.value !== null && parsed.value !== undefined) ? parsed.value : (parsed.raw_value || '');
                        const valStr = typeof translateValue === 'function' ? translateValue(parsed.key, rawVal) : String(rawVal);
                        const fieldLabel = typeof getFieldLabel === 'function' ? getFieldLabel(parsed.key) : parsed.key;
                        tagEl.innerHTML = `⚡ ${escapeHtml(String(fieldLabel))}: <strong>${escapeHtml(String(valStr))}</strong>`;
                        if (typeof patchSidebarSlot === 'function') patchSidebarSlot(parsed);
                        if (typeof highlightSidebarSlot === 'function') highlightSidebarSlot(parsed.key);
                        if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
                        globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
                      } else if (parsed.warnings || parsed.warning) {
                        const warnList = parsed.warnings || (parsed.warning ? [parsed.warning] : []);
                        if (!botMsgDiv) {
                          botMsgDiv = addMessage('bot', '', { kind: 'streaming' });
                        }
                        if (typeof renderStreamingWarningNotice === 'function') {
                          renderStreamingWarningNotice(botMsgDiv, warnList);
                        }
                      } else if (parsed.delta) {
                        if (botMsgDiv && botMsgDiv.dataset.messageKind === 'streaming-status') {
                          botMsgDiv.dataset.messageKind = 'streaming';
                        }
                        accumulatedReply += parsed.delta;
                        typewriter.enqueue(parsed.delta);
                      } else if (parsed.code === 200 && parsed.ui_state) {
                        data = parsed;
                        streamHandled = true;
                        typewriter.finish();
                      } else if (parsed.error) {
                        typewriter.cancel();
                        if (typeof activeTypewriter !== 'undefined' && activeTypewriter === typewriter) activeTypewriter = null;
                        if (showConfirmationConflict(parsed)) {
                          streamHandled = true;
                          return;
                        }
                        const errMsg = parsed.msg || parsed.message || (currentLang === 'zh' ? '请求处理异常' : 'Request failed');
                        const reqId = parsed.request_id ? ` [request_id: ${parsed.request_id}]` : '';
                        const retryHint = parsed.retryable ? (currentLang === 'zh' ? ' (可尝试重试)' : ' (Retryable)') : '';
                        addMessage('bot', `⛔ ${currentLang === 'zh' ? '错误' : 'Error'} (${parsed.error}): ${errMsg}${reqId}${retryHint}`);
                        streamHandled = true;
                        return;
                      }
                    } catch (e) {}
                  }
                }
                if (streamHandled) break;
              }

              if (streamHandled && data.code === 200) {
                const shouldFollow = globalThis.window?.SEAgentWorkspace?.isNearBottom?.() ?? true;
                typewriter.flush();
                if (typeof activeTypewriter !== 'undefined' && activeTypewriter === typewriter) activeTypewriter = null;
                if (botMsgDiv) {
                  if (['streaming-status', 'streaming'].includes(botMsgDiv.dataset.messageKind)) {
                    delete botMsgDiv.dataset.messageKind;
                  }
                  const finalText = data.reply || accumulatedReply;
                  const bubble = botMsgDiv.querySelector('.bubble');
                  if (bubble) {
                    bubble.innerHTML = renderMessageContent(finalText, 'bot');
                  }
                  const translateBtn = botMsgDiv.querySelector('.msg-translate-bar');
                  if (translateBtn) { translateBtn.hidden = false; translateBtn.disabled = false; }
                  if (data.reply_original && currentLang !== 'en') {
                    botMsgDiv.setAttribute('data-original', data.reply_original);
                    botMsgDiv.setAttribute('data-translation-cache', finalText);
                    botMsgDiv.setAttribute('data-translation-source', data.reply_original);
                    botMsgDiv.setAttribute('data-translation-target', 'English');
                    botMsgDiv.setAttribute('data-translation-warning', '');
                    if (translateBtn) {
                      translateBtn.innerText = I18N[currentLang]?.transOriginal || 'Show original';
                      translateBtn.setAttribute('data-translation-state', 'idle');
                      translateBtn.setAttribute('data-translated', 'true');
                    }
                  } else {
                    botMsgDiv.setAttribute('data-original', finalText);
                    if (translateBtn && typeof translateBtn.setAttribute === 'function') {
                      if (I18N?.[currentLang]?.transTranslate) {
                        translateBtn.innerText = I18N[currentLang].transTranslate;
                      }
                      translateBtn.setAttribute('data-translation-state', 'idle');
                      translateBtn.setAttribute('data-translated', 'false');
                    }
                    if (currentLang === 'en' && typeof hasChinese === 'function' && hasChinese(finalText)) {
                      // Translation starts only once the authoritative final reply is present.
                      if (translateBtn) autoTranslateMessage(botMsgDiv);
                    }
                  }
                }
                if (data.session_id) {
                  sessionId = data.session_id;
                  try { localStorage.setItem('seagent_session_id', sessionId); } catch(e){}
                }
                const phase = data.ui_state ? data.ui_state.phase : (data.done ? 'done' : null);
                if (phase === 'done' && !data.rejected) {
                  if (!data.published_task_intent && data.final_json) {
                    addMessage('bot', I18N[currentLang].taskSuccessMsg);
                    addMessage('bot', '```json\n' + JSON.stringify(data.final_json, null, 2) + '\n```', { preTranslated: true });
                  }
                } else if (data.rejected || phase === 'rejected') {
                  addMessage('bot', I18N[currentLang].taskRejectedMsg);
                }
                updateSidebar(data, { origin: 'reply' });
                if (data.ui_state && botMsgDiv) {
                  renderDecisionCardInBubble(botMsgDiv, data.ui_state);
                }
                if (data.tool_traces && botMsgDiv) {
                  renderToolTracesInBubble(botMsgDiv, data.tool_traces);
                }
                if (shouldFollow) messageContainer.scrollTop = messageContainer.scrollHeight;
                globalThis.window?.SEAgentWorkspace?.followLatest?.(shouldFollow);
                return;
              }
              throw new Error('SSE response ended before the result arrived');
            }
            // Only a missing/unsupported endpoint proves the message was not processed.
            if (streamRes.status !== 404 && streamRes.status !== 405) {
              throw new Error(`Unexpected stream response (HTTP ${streamRes.status})`);
            }
          }
        } catch (streamErr) {
          if (typeof activeTypewriter !== 'undefined' && activeTypewriter) {
            try { activeTypewriter.cancel(); } catch (e) {}
            activeTypewriter = null;
          }
          if (streamErr.name === 'AbortError' || mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;
          console.warn('SSE response failed; message will not be resent:', streamErr);
          if (botMsgDiv) {
            const partialReply = accumulatedReply || (currentLang === 'zh' ? '响应中断' : 'Response interrupted');
            const bubble = botMsgDiv.querySelector('.bubble');
            if (bubble) bubble.innerHTML = renderMessageContent(partialReply, 'bot');
            botMsgDiv.setAttribute('data-original', partialReply);
            delete botMsgDiv.dataset.messageKind;
          }
          const recoveryMessage = addMessage('bot', currentLang === 'zh'
            ? '响应中断，服务器可能已处理此消息；为避免重复执行，未自动重发。请先核对会话状态。'
            : 'The response was interrupted and the server may have processed this message. It was not resent automatically to avoid duplicate execution. Check the session state first.');
          if (typeof appendRecoveryAction === 'function') appendRecoveryAction(recoveryMessage);
          return;
        }

        // 同步请求仅用于浏览器不支持流式或服务端明确没有流式端点。
        try {
          const res = await fetch(API_BASE + '/api/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: sessionId, request_id: requestId, message: msg, source,
              expected_confirmation_token: expectedConfirmationToken, lang: currentLang }),
            signal: currentAbortController.signal,
          });

          if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;

          let rawText = '';
          try {
            rawText = await res.text();
          } catch (e) {
            addMessage('bot', `${currentLang === 'zh' ? '响应读取失败' : 'Failed to read response'} (HTTP ${res.status})`);
            return;
          }

          if (mySeq !== currentRequestSeq || myGen !== sessionGeneration) return;

          try {
            data = JSON.parse(rawText);
          } catch (e) {
            addMessage('bot', `${currentLang === 'zh' ? '服务响应非标准格式' : 'Invalid response format'} (HTTP ${res.status})`);
            return;
          }

          if (!res.ok || data.ok === false || (data.code && data.code !== 200)) {
            if (showConfirmationConflict(data)) return;
            if (res.status === 401 && (submittedDraft || !messageInput.value.trim())) messageInput.value = msg;
            globalThis.window?.SEAgentWorkspace?.resizeComposer?.();
            const errMsg = data.msg || data.message || (currentLang === 'zh' ? '请求处理异常' : 'Request failed');
            const reqId = data.request_id ? ` [request_id: ${data.request_id}]` : '';
            const retryHint = data.retryable ? (currentLang === 'zh' ? ' (可尝试重试)' : ' (Retryable)') : '';
            addMessage('bot', `⛔ ${currentLang === 'zh' ? '错误' : 'Error'} (${data.error || 'ServerErr'}): ${errMsg}${reqId}${retryHint}`);
            return;
          }

          if (data.session_id) {
            sessionId = data.session_id;
            try { localStorage.setItem('seagent_session_id', sessionId); } catch(e){}
          }

          let syncBotDiv = null;
          if (data.reply) {
            if (data.reply_original && currentLang !== 'en') {
              syncBotDiv = addMessage('bot', data.reply_original, { preTranslated: data.reply });
              const syncBubble = syncBotDiv?.querySelector('.bubble');
              const syncBtn = syncBotDiv?.querySelector('.msg-translate-bar');
              if (syncBubble) syncBubble.innerHTML = renderMessageContent(data.reply, 'bot');
              syncBotDiv?.setAttribute('data-translation-cache', data.reply);
              syncBotDiv?.setAttribute('data-translation-source', data.reply_original);
              syncBotDiv?.setAttribute('data-translation-target', 'English');
              syncBotDiv?.setAttribute('data-translation-warning', '');
              if (syncBtn) {
                syncBtn.innerText = I18N[currentLang]?.transOriginal || 'Show original';
                syncBtn.setAttribute('data-translation-state', 'idle');
                syncBtn.setAttribute('data-translated', 'true');
              }
            } else {
              syncBotDiv = addMessage('bot', data.reply);
            }
          }

          const phase = data.ui_state ? data.ui_state.phase : (data.done ? 'done' : null);
          if (phase === 'done' && !data.rejected) {
            if (!data.published_task_intent && data.final_json) {
              addMessage('bot', I18N[currentLang].taskSuccessMsg);
              addMessage('bot', '```json\n' + JSON.stringify(data.final_json, null, 2) + '\n```', { preTranslated: true });
            }
          } else if (data.rejected || phase === 'rejected') {
            addMessage('bot', I18N[currentLang].taskRejectedMsg);
          }

          updateSidebar(data, { origin: 'reply' });
          if (data.ui_state && syncBotDiv) {
            renderDecisionCardInBubble(syncBotDiv, data.ui_state);
          }
          if (data.tool_traces && syncBotDiv) {
            renderToolTracesInBubble(syncBotDiv, data.tool_traces);
          }
        } catch (err) {
          if (err.name === 'AbortError') return;
          addMessage('bot', I18N[currentLang].networkError);
        }
      } finally {
        if (streamReader) {
          try { await streamReader.cancel(); }
          catch (err) { console.warn('SSE reader cleanup failed:', err); }
        }
        if (mySeq === currentRequestSeq && myGen === sessionGeneration) {
          isSending = false;
          currentAbortController = null;
          applyInteractionState(currentActions, currentReadOnly);
          messageInput.focus();
        }
      }
    }

    async function restoreSessionFromStorage() {
      let savedSid = null;
      try { savedSid = localStorage.getItem('seagent_session_id'); } catch(e){}
      if (!savedSid) return false;
      const restoreSeq = ++currentRequestSeq;
      const restoreGen = sessionGeneration;
      const controller = new AbortController();
      currentAbortController = controller;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      try {
        const res = await fetch(API_BASE + '/api/session/state?session_id=' + encodeURIComponent(savedSid) + (currentLang === 'en' ? '&lang=en' : ''), {
          signal: controller.signal,
        });
        const data = await res.json();
        // A reset or history selection may have replaced the context while loading.
        if (restoreSeq !== currentRequestSeq || restoreGen !== sessionGeneration) return true;
        if (!res.ok || !data.ok) throw new Error(data.msg || `HTTP ${res.status}`);
        if (data.ok && data.exists) {
          sessionId = savedSid;
          messageContainer.innerHTML = '';
          if (data.history && data.history.length > 0) {
            for (const m of data.history) {
              addMessage(m.role, m.content, { restored: true, preTranslated: m.role === 'user' });
            }
            removeReloadNotificationBubbles();
            messageContainer.scrollTop = messageContainer.scrollHeight;
            globalThis.window?.SEAgentWorkspace?.followLatest?.(true);
          } else {
            addWelcomeMessage();
          }
          // Issue #31: 优先使用 ui_state 恢复状态
          if (data.ui_state) {
            updateSidebar(data, { origin: 'restore' });
            // applyInteractionState 已在 updateSidebar 内调用
          } else {
            isDone = !!data.done;
            updateSidebar(data, { origin: 'restore' });
          }
          return true;
        }
      } catch (e) {
        if (restoreSeq !== currentRequestSeq || restoreGen !== sessionGeneration) return true;
        console.error('Session restore failed', e);
        // Keep the saved session recoverable after a network or authentication failure.
        sessionId = savedSid;
        addMessage('bot', currentLang === 'zh'
          ? '会话恢复失败，已保留原会话。请检查连接或凭据后刷新页面重试。'
          : 'Session restore failed. Your session was preserved. Check the connection or credentials, then reload to retry.');
        return true;
      } finally {
        if (restoreSeq === currentRequestSeq && restoreGen === sessionGeneration) {
          isSending = false;
          currentAbortController = null;
          applyInteractionState(currentActions, currentReadOnly);
        }
      }
      return false;
    }

    async function reset() {
      window.reset = reset;
      cancelActiveRequest();
      sessionGeneration++;
      window.sessionGeneration = sessionGeneration;
      isSending = true;
      applyInteractionState(currentActions, currentReadOnly);
      const resetSeq = ++currentRequestSeq;
      const resetGen = sessionGeneration;
      await cancelVoiceActivity();
      if (resetSeq !== currentRequestSeq || resetGen !== sessionGeneration) return false;
      const resetSessionId = sessionId;
      const controller = new AbortController();
      currentAbortController = controller;

      if (resetSessionId) {
        try {
          const res = await fetch(API_BASE + '/api/reset', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: resetSessionId, ...(currentLang === 'en' ? { lang: 'en' } : {}) }),
            signal: controller.signal,
          });
          const data = await res.json();
          if (resetSeq !== currentRequestSeq || resetGen !== sessionGeneration) return false;
          if (!res.ok || data.ok !== true || data.reset !== true) {
            throw new Error(data.msg || `HTTP ${res.status}`);
          }
        } catch (err) {
          if (resetSeq !== currentRequestSeq || resetGen !== sessionGeneration) return false;
          console.error('Reset failed', err);
          isSending = false;
          currentAbortController = null;
          applyInteractionState(currentActions, currentReadOnly);
          // A failed reset keeps the prior session; rebuild guarded actions for its current generation.
          if (lastResponseData) updateSidebar(lastResponseData, { origin: 'render' });
          addMessage('bot', I18N[currentLang].resetFailed);
          return false;
        }
      }

      try { localStorage.removeItem('seagent_session_id'); } catch(e){}
      sessionId = null;
      lastResponseData = null;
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
      document.getElementById('dispatchCard').hidden = true;
      document.getElementById('historyList').style.display = 'none';
      messageInput.value = '';
      globalThis.window?.SEAgentWorkspace?.resizeComposer?.();

      isSending = false;
      currentAbortController = null;
      applyInteractionState(RESET_ACTIONS, false);
      globalThis.window?.SEAgentWorkspace?.reset?.(currentLang, { origin: 'reset' });
      messageInput.focus();
      return true;
    }

    sendBtn.addEventListener('click', () => sendMessage(messageInput.value));
    // Issue #31: 改用 keydown，检查 isComposing 防止中文输入法误提交；Shift+Enter 换行
    messageInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage(messageInput.value);
      }
    });
    voiceBtn.addEventListener('click', toggleVoiceRecording);
    const voiceCancelBtn = document.getElementById('voiceCancelBtn');
    if (voiceCancelBtn) voiceCancelBtn.addEventListener('click', async () => {
      await cancelVoiceActivity();
      updateVoiceControls();
      applyInteractionState(currentActions, currentReadOnly);
      messageInput.focus();
    });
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
    document.getElementById('dispatchRetryBtn').addEventListener('click', retryDispatch);
    document.getElementById('dispatchRefreshBtn').addEventListener('click', refreshSessionStateAfterReload);



    window.reset = reset;
    window.restoreHistory = restoreHistory;
    window.sendMessage = sendMessage;
    window.updateSidebar = updateSidebar;
    window.applyInteractionState = applyInteractionState;

    globalThis.window?.SEAgentWorkspace?.setLanguage?.(currentLang);
    if (currentLang !== 'zh') {
      updateLanguage();
    }
    updateVoiceControls();
    restoreSessionFromStorage().then(restored => {
      if (!restored) reset();
      removeReloadNotificationBubbles();
    });

    updateSimulatedTime(true);
    if (timeUpdateInterval) clearInterval(timeUpdateInterval);
    timeUpdateInterval = setInterval(() => updateSimulatedTime(false), 1000);
    startReloadEventPolling();
    window.addEventListener('seagent-auth-change', () => {
      if (reloadPollTimer) clearInterval(reloadPollTimer);
      reloadPollTimer = null;
      startReloadEventPolling();
      refreshSessionStateAfterReload();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initFrontend);
  } else {
    initFrontend();
  }
})();
