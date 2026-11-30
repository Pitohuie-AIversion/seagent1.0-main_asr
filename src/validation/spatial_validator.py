"""
src/validation/spatial_validator.py — 空间坐标与地理环境安全校验器

职责：
1. 空间禁入区 / 禁航区判定 (forbidden_area)；
2. DVL 声学作业高风险海域判定 (dvl_high_risk)；
3. 海底底质与机器人作业能力兼容性校验 (seabed_compatibility)。
"""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

from src.knowledge_retriever import (
    KnowledgeBase,
    format_seabed_type,
)

if TYPE_CHECKING:
    from .validator import Violation


SPATIAL_CHECKS = {
    "forbidden_area",
    "dvl_high_risk",
    "seabed_compatibility",
    "start_end_points_distinct",
}


class SpatialValidator:
    """空间坐标与地理环境安全校验器"""

    def __init__(self, kb: KnowledgeBase, parent_validator: Any = None):
        self.kb = kb
        self.parent_validator = parent_validator

    def check_rule(
        self,
        c: dict,
        check: str,
        task_state: dict,
        rov: dict | None,
        purpose: str = "publish",
    ) -> Violation | None:
        """执行单一空间与地理环境安全校验"""
        from .validator import _CHECK_FIELDS, make_rule_violation

        rel_fields = _CHECK_FIELDS.get(check, [])

        if check == "forbidden_area":
            for field_name in ["start_point", "end_point", "oilfield_coordinates", "cable_position"]:
                coords = task_state.get(field_name)
                if coords:
                    try:
                        env_info = self.kb.get_environment_info_dict(coords)
                    except Exception as e:
                        return make_rule_violation(
                            c,
                            msg_zh=f"查询环境坐标数据失败: {e}",
                            msg_en=f"Failed to query environment coordinate data: {e}",
                            severity="hard",
                            related_fields=rel_fields,
                            check_type=check,
                            observed_value=coords,
                        )
                    if not isinstance(env_info, dict):
                        return make_rule_violation(
                            c,
                            msg_zh="环境坐标查询结果非字典格式",
                            msg_en="Environment coordinate lookup returned an invalid non-dict result.",
                            severity="hard",
                            related_fields=rel_fields,
                            check_type=check,
                            observed_value=coords,
                        )
                    if env_info.get("forbidden") is True:
                        return make_rule_violation(
                            c,
                            msg_zh=c["violation_message"],
                            msg_en=c.get("violation_message_en"),
                            related_fields=rel_fields,
                            check_type=check,
                        )

        elif check == "dvl_high_risk":
            for field_name in ["start_point", "oilfield_coordinates", "cable_position"]:
                coords = task_state.get(field_name)
                if coords:
                    try:
                        env_info = self.kb.get_environment_info_dict(coords)
                    except Exception as e:
                        return make_rule_violation(
                            c,
                            msg_zh=f"查询环境坐标数据失败: {e}",
                            msg_en=f"Failed to query environment coordinate data: {e}",
                            severity="hard",
                            related_fields=rel_fields,
                            check_type=check,
                            observed_value=coords,
                        )
                    if not isinstance(env_info, dict):
                        return make_rule_violation(
                            c,
                            msg_zh="环境坐标查询结果非字典格式",
                            msg_en="Environment coordinate lookup returned an invalid non-dict result.",
                            severity="hard",
                            related_fields=rel_fields,
                            check_type=check,
                            observed_value=coords,
                        )
                    if env_info.get("dvl_risk") is True:
                        return make_rule_violation(
                            c,
                            msg_zh=c["violation_message"],
                            msg_en=c.get("violation_message_en"),
                            related_fields=rel_fields,
                            check_type=check,
                        )

        elif check == "seabed_compatibility" and rov:
            for field_name in ["start_point", "oilfield_coordinates"]:
                coords = task_state.get(field_name)
                if coords:
                    try:
                        env_info = self.kb.get_environment_info_dict(coords)
                    except Exception as e:
                        return make_rule_violation(
                            c,
                            msg_zh=f"查询底质环境数据失败: {e}",
                            msg_en=f"Failed to query seabed environment data: {e}",
                            severity="hard",
                            related_fields=rel_fields,
                            check_type=check,
                            observed_value=coords,
                        )
                    if not isinstance(env_info, dict):
                        return make_rule_violation(
                            c,
                            msg_zh="环境坐标查询结果非字典格式",
                            msg_en="Environment coordinate lookup returned an invalid non-dict result.",
                            severity="hard",
                            related_fields=rel_fields,
                            check_type=check,
                            observed_value=coords,
                        )
                    seabed = env_info.get("seabed_type")
                    if seabed and seabed != "unknown":
                        supported_raw = rov.get("supported_seabed")
                        if not supported_raw:
                            continue
                        supported = [supported_raw] if isinstance(supported_raw, str) else supported_raw
                        if seabed not in supported:
                            rov_name = rov.get("full_name", str(rov))
                            msg_zh = c["violation_message"].replace("{current_rov}", rov_name).replace("{current_seabed}", format_seabed_type(seabed))
                            msg_en = c.get("violation_message_en", msg_zh).replace("{current_rov}", rov_name).replace("{current_seabed}", str(seabed))
                            return make_rule_violation(
                                c,
                                msg_zh=msg_zh,
                                msg_en=msg_en,
                                related_fields=rel_fields,
                                check_type=check,
                                observed_value=seabed,
                            )

        elif check == "start_end_points_distinct":
            sp = task_state.get("start_point")
            ep = task_state.get("end_point")
            if isinstance(sp, dict) and isinstance(ep, dict):
                lat1 = sp.get("lat", sp.get("latitude"))
                lon1 = sp.get("lon", sp.get("longitude"))
                lat2 = ep.get("lat", ep.get("latitude"))
                lon2 = ep.get("lon", ep.get("longitude"))
                if lat1 is not None and lon1 is not None and lat2 is not None and lon2 is not None:
                    try:
                        f_lat1, f_lon1 = float(lat1), float(lon1)
                        f_lat2, f_lon2 = float(lat2), float(lon2)
                        if abs(f_lat1 - f_lat2) < 1e-5 and abs(f_lon1 - f_lon2) < 1e-5:
                            sp_zh = f"(北纬 {f_lat1:.4f}°, 东经 {f_lon1:.4f}°)"
                            ep_zh = f"(北纬 {f_lat2:.4f}°, 东经 {f_lon2:.4f}°)"
                            sp_en = f"({abs(f_lat1):.4f}°{'N' if f_lat1 >= 0 else 'S'}, {abs(f_lon1):.4f}°{'E' if f_lon1 >= 0 else 'W'})"
                            ep_en = f"({abs(f_lat2):.4f}°{'N' if f_lat2 >= 0 else 'S'}, {abs(f_lon2):.4f}°{'E' if f_lon2 >= 0 else 'W'})"
                            msg_zh = c["violation_message"].replace("{start_point}", sp_zh).replace("{end_point}", ep_zh)
                            msg_en = c.get("violation_message_en", msg_zh).replace("{start_point}", sp_en).replace("{end_point}", ep_en)
                            return make_rule_violation(
                                c,
                                msg_zh=msg_zh,
                                msg_en=msg_en,
                                related_fields=rel_fields,
                                check_type=check,
                                observed_value={"start_point": sp, "end_point": ep},
                            )
                    except (ValueError, TypeError):
                        pass
        return None
