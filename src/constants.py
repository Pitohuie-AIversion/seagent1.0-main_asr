"""
src/constants.py - 全局业务常量与字段标签定义
"""

from __future__ import annotations

SOFT_WARNING_GUIDANCE = {
    "zh": "查看任务工作单中的“待确认风险”后，可修改相关参数，或在接受风险后点击“确认风险并继续核验”（也可发送同名指令），待核验通过后再单独确认发布。",
    "en": 'After reading “Risk to review” in the task worksheet, revise the affected parameters or select “Acknowledge risk and continue checks” (also accepted in chat) to recheck the task before confirming publication separately.',
}


FIELD_LABELS = {
    "task_id":             "任务编号",
    "task_type":           "任务类型",
    "start_time":          "开始时间",
    "end_time":            "结束时间",
    "cable_position":      "管缆位置",
    "cable_type":          "管缆类型",
    "start_point":         "起始点经纬度",
    "end_point":           "结束点经纬度",
    "water_depth":         "水深（米）",
    "equipment_class":     "机器人类别",
    "equipment_family":    "机器人系列",
    "equipment_type":      "设备型号",
    "equipment_name":      "设备全称",
    "equipment_unit_id":   "具体机器人编号",
    "payload":             "携带工具",
    "support_vessel":      "支持船编号",
    "oilfield_name":       "油田名称",
    "oilfield_coordinates":"油田经纬度",
    "wellhead_id":         "井口编号",
}

FIELD_LABELS_EN = {
    "task_id":             "Task ID",
    "task_type":           "Task Type",
    "start_time":          "Start Time",
    "end_time":            "End Time",
    "cable_position":      "Cable Position",
    "cable_type":          "Cable Type",
    "start_point":         "Start Coordinates",
    "end_point":           "End Coordinates",
    "water_depth":         "Water Depth (m)",
    "equipment_class":     "Robot Class",
    "equipment_family":    "Robot Family",
    "equipment_type":      "Equipment Model",
    "equipment_name":      "Equipment Name",
    "equipment_unit_id":   "Robot Unit ID",
    "payload":             "Payload",
    "support_vessel":      "Support Vessel ID",
    "oilfield_name":       "Oilfield Name",
    "oilfield_coordinates":"Oilfield Coordinates",
    "wellhead_id":         "Wellhead ID",
}

VALUE_LABELS_EN = {
    "pipeline_inspection": "Pipeline Inspection",
    "pipeline_burial": "Pipeline Burial",
    "tree_valve_operation": "Tree Valve Operation",
    "管缆巡检": "Pipeline Inspection",
    "管缆埋设": "Pipeline Burial",
    "采油树控制面板插入": "Tree Valve Insertion",
    "采油树控制面板拔出": "Tree Valve Extraction",
    "采油树控制面板插拔": "Tree Valve Operation",
    "海底油气管道": "Subsea Oil/Gas Pipeline",
    "电力电缆": "Power Cable",
    "光纤通信缆": "Fiber Optic Cable",
    "管缆埋设机器人": "Cable Burial Robot",
    "工作级ROV": "Work-Class ROV",
    "观察级ROV": "Observation-Class ROV",
    "AUV": "Autonomous Underwater Vehicle (AUV)",
    "履带式海底重载作业机器人": "Crawler-Type Heavy-Duty Seabed Robot",
    "拖曳式海底重载作业机器人": "Towed Heavy-Duty Seabed Robot",
    "特种工作级深海机器人": "Special Work-Class Deep-Sea Robot",
    "通用工作级深海机器人": "General Work-Class Deep-Sea ROV",
    "轻型工作级深海机器人": "Light Work-Class Deep-Sea ROV",
    "观察级深海机器人": "Observation-Class Deep-Sea ROV",
    "水下无人自主航行器": "Autonomous Underwater Vehicle",
    "履带式海底重载作业机器人 1600HP": "Crawler-Type Heavy-Duty Seabed Robot 1600HP",
    "拖曳式海底重载作业机器人 1500HP": "Towed Heavy-Duty Seabed Robot 1500HP",
    "特种工作级深海机器人 600HP": "Special Work-Class Deep-Sea Robot 600HP",
    "通用工作级深海机器人 250HP": "General Work-Class Deep-Sea ROV 250HP",
    "轻型工作级深海机器人 150HP": "Light Work-Class Deep-Sea ROV 150HP",
    "观察级深海机器人 75HP": "Observation-Class Deep-Sea ROV 75HP",
    "水下无人自主航行器 324CC": "Autonomous Underwater Vehicle 324CC",
    "履带式海底重载作业机器人1600HP-001": "Crawler-Type Heavy-Duty Seabed Robot 1600HP-001",
    "拖曳式海底重载作业机器人1500HP-001": "Towed Heavy-Duty Seabed Robot 1500HP-001",
    "特种工作级深海机器人600HP-001": "Special Work-Class Deep-Sea Robot 600HP-001",
    "通用工作级深海机器人250HP-001": "General Work-Class Deep-Sea ROV 250HP-001",
    "轻型工作级深海机器人150HP-001": "Light Work-Class Deep-Sea ROV 150HP-001",
    "轻型工作级深海机器人150HP-002": "Light Work-Class Deep-Sea ROV 150HP-002",
    "观察级深海机器人75HP-001": "Observation-Class Deep-Sea ROV 75HP-001",
    "水下无人自主航行器-324cc-001": "Autonomous Underwater Vehicle 324CC-001",
    "海管海缆巡检": "Pipeline Inspection",
    "高清摄像机": "HD Underwater Camera",
    "DVL多普勒测速系统": "DVL Velocity Log System",
    "光学测量模块": "Optical Measurement Module",
    "双目视觉模块": "Stereo Vision Module",
    "多波束声呐": "Multibeam Sonar",
    "夹爪": "Gripper",
    "履带与滑橇组件": "Crawler & Skid Assembly",
    "机械式声呐": "Mechanical Sonar",
    "海缆压埋装置": "Subsea Cable Burial Device",
    "清洗刷": "Cleaning Brush",
    "采样器": "Sampler",
    "CTD": "CTD Sensor",
    "通用载荷": "General Payloads",
    "海洋石油681": "Haiyang Shiyou 681",
    "海洋石油286": "Haiyang Shiyou 286",
    "海洋石油708": "Haiyang Shiyou 708",
    "流花11-1油田": "Liuhua 11-1 Oilfield",
    "陆丰14-8油田": "Lufeng 14-8 Oilfield",
    "文昌16-2油田": "Wenchang 16-2 Oilfield",
    "陵水17-2油田": "Lingshui 17-2 Oilfield",
    "陵水17-2气田": "Lingshui 17-2 Gasfield",
    "蓬莱19-3油田": "Penglai 19-3 Oilfield",
    "春晓26-1油田": "Chunxiao 26-1 Oilfield",
    "高清水下摄像机": "HD Underwater Camera",
    "LED水下照明灯": "LED Underwater Light",
    "激光标尺": "Laser Scale",
    "前视声呐": "Forward-Looking Sonar",
    "INS惯性导航系统": "INS Inertial Navigation System",
    "DVL多普勒测速仪": "DVL Doppler Velocity Log",
    "USBL定位设备": "USBL Positioning Equipment",
    "深度传感器": "Depth Sensor",
    "高压水射流喷冲埋设模块": "High-Pressure Water-Jet Burial Module",
    "机械切割开沟模块（可选）": "Mechanical Cutting and Trenching Module (Optional)",
    "海缆压埋/保持装置": "Subsea Cable Burial/Hold-Down Device",
    "埋深控制装置": "Burial Depth Control Device",
    "TSS管缆跟踪传感器": "TSS Cable/Pipeline Tracking Sensor",
    "激光标尺（可选）": "Laser Scale (Optional)",
    "成像声呐": "Imaging Sonar",
    "多波束声呐（可选）": "Multibeam Sonar (Optional)",
    "水下定位信标（可选）": "Underwater Positioning Beacon (Optional)",
    "声学应答器（可选）": "Acoustic Transponder (Optional)",
    "海床地质探测设备（可选）": "Seabed Geological Survey Equipment (Optional)",
    "腐蚀检测设备（可选）": "Corrosion Inspection Equipment (Optional)",
    "温度/压力传感器模块（可选）": "Temperature/Pressure Sensor Module (Optional)",
    "多功能液压机械臂": "Multifunctional Hydraulic Manipulator",
    "电液机械臂": "Electro-Hydraulic Manipulator",
    "双目视觉模块（可选）": "Stereo Vision Module (Optional)",
    "LED照明系统": "LED Lighting System",
    "三维视觉系统（可选）": "3D Vision System (Optional)",
    "成像声呐（可选）": "Imaging Sonar (Optional)",
    "USBL超短基线定位系统": "USBL Positioning System",
    "高度计": "Altimeter",
    "泄漏检测传感器（可选）": "Leak Detection Sensor (Optional)",
    "单目水下成像系统": "Monocular Underwater Imaging System",
    "双目水下成像系统": "Binocular Underwater Imaging System",
    "水下成像系统": "Underwater Imaging System",
    "浑水水下成像系统": "Turbid-Water Imaging System",
    "云台摄像机": "Pan-Tilt Camera",
    "履带模块": "Crawler Module",
    "前视声呐系统": "Forward-Looking Sonar System",
    "侧扫声呐系统": "Side-Scan Sonar System",
    "侧扫声呐": "Side-Scan Sonar",
    "多波束声呐系统": "Multibeam Sonar System",
    "多波束测深声呐": "Multibeam Echosounder",
    "合成孔径声呐": "Synthetic Aperture Sonar",
    "浅地层剖面仪": "Sub-Bottom Profiler",
    "DVL测速系统": "DVL Velocity Log System",
    "USBL定位系统": "USBL Positioning System",
    "USBL辅助定位模块": "USBL Auxiliary Positioning Module",
    "深度计": "Depth Gauge",
    "机械扫描声呐": "Mechanical Scanning Sonar",
    "腐蚀检测探头": "Corrosion Inspection Probe",
    "厚度检测传感器": "Thickness Measurement Sensor",
    "泄漏检测传感器": "Leak Detection Sensor",
    "水质传感器": "Water Quality Sensor",
    "溶解氧传感器": "Dissolved Oxygen Sensor",
    "浊度传感器": "Turbidity Sensor",
    "TSS管缆跟踪系统": "TSS Cable/Pipeline Tracking System",
    "压缆器": "Cable Depressor",
    "埋深感应装置": "Burial Depth Sensor",
    "机械切割开沟模块": "Mechanical Cutting and Trenching Module",
    "水下定位信标": "Underwater Positioning Beacon",
    "声学应答器": "Acoustic Transponder",
    "海床地质探测设备": "Seabed Geological Survey Equipment",
    "管缆外观检测设备": "Pipeline Visual Inspection Equipment",
    "海缆保护施工工具": "Subsea Cable Protection Tool",
    "三维视觉系统": "3D Vision System",
    "轻型多功能液压机械臂": "Light Multifunctional Hydraulic Manipulator",
    "轻型电液机械臂": "Light Electro-Hydraulic Manipulator",
    "五自由度机械臂": "5-DOF Manipulator",
    "机械臂末端夹爪 / 夹具": "Manipulator Gripper / Clamp",
    "阀门扭矩工具": "Valve Torque Tool",
    "液压飞线插拔工具": "Hydraulic Flying Lead Stabbing Tool",
    "电气飞线插拔工具": "Electrical Flying Lead Stabbing Tool",
    "六维力 / 力矩传感器": "6-Axis Force / Torque Sensor",
    "旋转清洗刷": "Rotary Cleaning Brush",
    "采样工具": "Sampling Tool",
    "液压剪切 / 水下锯切工具": "Hydraulic Cutter / Subsea Saw",
    "液压剪切器": "Hydraulic Cutter",
    "液压电缆剪切器": "Hydraulic Cable Cutter",
    "ROV液压热插拔接头": "ROV Hydraulic Hot Stab",
}


def get_field_label(key: str, lang: str = "zh") -> str:
    if lang == "en":
        return FIELD_LABELS_EN.get(key, FIELD_LABELS.get(key, key))
    return FIELD_LABELS.get(key, key)


def translate_value_label(value: str, lang: str = "zh") -> str:
    if lang == "en":
        return VALUE_LABELS_EN.get(str(value), str(value))
    return str(value)


_EN_VALUE_ALIASES = {
    "pipeline and cable inspection": "管缆巡检",
    "pipeline & cable inspection": "管缆巡检",
    "pipeline/cable inspection": "管缆巡检",
    "pipeline inspection": "管缆巡检",
    "pipeline burial": "管缆埋设",
    "cable burial": "管缆埋设",
    "tree valve operation": "采油树控制面板插拔",
    "christmas tree valve operation": "采油树控制面板插拔",
    "subsea oil and gas pipeline": "海底油气管道",
    "subsea oil & gas pipeline": "海底油气管道",
    "subsea oil/gas pipeline": "海底油气管道",
    "oil and gas pipeline": "海底油气管道",
    "power cable": "电力电缆",
    "fiber optic communication cable": "光纤通信缆",
    "fiber optic cable": "光纤通信缆",
    "communication cable": "光纤通信缆",
    "observation-class rov": "观察级ROV",
    "observation class rov": "观察级ROV",
    "work-class rov": "工作级ROV",
    "work class rov": "工作级ROV",
    "autonomous underwater vehicle (auv)": "AUV",
    "autonomous underwater vehicle": "水下无人自主航行器",
    "hd underwater camera": "高清水下摄像机",
    "ctd sensor": "CTD",
    "imaging sonar": "成像声呐",
}

VALUE_LABELS_ZH = {
    **{v.strip().lower(): k for k, v in VALUE_LABELS_EN.items() if not k.isascii() or k == "AUV"},
    **_EN_VALUE_ALIASES,
}


def canonicalize_english_value(raw: object) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    if text in VALUE_LABELS_ZH:
        return VALUE_LABELS_ZH[text]
    compact = " ".join(text.replace("_", " ").split())
    return VALUE_LABELS_ZH.get(compact)

RECOMMENDATION_FIELD_BY_SUBJECT = {
    "device_class": "equipment_family",
    "device_family": "equipment_family",
    "device": "equipment_type",
}

ROBOT_CASCADE_FIELDS = {
    "equipment_class",
    "equipment_family",
    "equipment_type",
    "equipment_unit_id",
}

OILFIELD_CONTEXT_FIELDS = {
    "oilfield_name",
    "oilfield_coordinates",
    "raw_oilfield_name",
    "oilfield_match_status",
    "oilfield_match_confidence",
    "oilfield_match_evidence",
    "oilfield_match_candidates",
    "oilfield_entity_id",
    "pending_oilfield_name",
    "pending_oilfield_candidates",
}

TASK_TRANSITION_NON_INHERITED_FIELDS = {
    "task_type",
    "payload",
    "equipment_name",
    *ROBOT_CASCADE_FIELDS,
    *OILFIELD_CONTEXT_FIELDS,
}

# 软约束忽略关键词
SOFT_IGNORE_KEYWORDS = {"忽略", "继续", "确认", "无视", "不管", "没关系", "ok", "好的", "是"}

# 连续硬拒绝上限
HARD_REFUSAL_LIMIT = 4
