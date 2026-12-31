"""
output_builder.py — 标准 JSON 构建器 & 完整性检查器

职责：
1. 从 task_state 按照 task_schemas.yaml 中的 output_schema 构建标准 flat JSON
2. 用 Python 判断哪些字段缺失（不依赖 LLM）
3. 解析 allowed_values_ref，从 assets/robot_fleet 中动态获取合法值列表

输出 JSON 结构规则：
- 所有字段并列，无嵌套
- 唯一例外：type=coord 的字段值为 {"lat": float, "lon": float}
"""

import copy
import logging
from typing import Any

from .knowledge_retriever import KnowledgeBase, RobotSelectionDataError
from .simulated_time import get_business_date
from .coord_parser import parse_coord_value
from .id_sequence import next_daily_task_id, peek_daily_task_id, validate_task_prefix
from .exceptions import IdReservationError
from .result_paths import get_task_dir, get_history_dir
from .normalizer import FieldNormalizer

logger = logging.getLogger(__name__)


class OutputBuilder:
    def __init__(self, kb: KnowledgeBase):
        self.kb = kb
        # 缓存 allowed_values_ref 解析结果（运行期间配置不变）
        self._ref_cache: dict[str, list[str]] = {}

    # ══════════════════════════════════════════════════════════════════════════
    # 主接口
    # ══════════════════════════════════════════════════════════════════════════

    def get_required(
            self,
            task_type_key: str,
            mode: str = "normal",
            task_state: dict | None = None,
    ) -> list[dict]:
        """
        获取当前任务模板下所需字段（含 allowed_values）
        """
        schema_key = "emergency" if mode == "emergency" else "normal"
        schema = self._get_schema(task_type_key, schema_key)
        if not schema:
            return [{"key": "task_type_key", "label": "任务类型", "type": "string"}]

        required: list[dict] = []

        for field_def in schema:
            key = field_def["key"]
            label = field_def["label"]
            ftype = field_def["type"]
            if ftype not in ("auto", "fixed"):
                item = {"key": key, "label": label, "type": ftype}
                catalog = self._resolve_candidate_catalog(
                    field_def,
                    task_type_key,
                    task_state,
                )
                allowed = [item["canonical_value"] for item in catalog]
                if allowed:
                    item["allowed_values"] = allowed
                alias_mappings, ambiguous_aliases = self._build_alias_indexes(catalog)
                if alias_mappings:
                    item["alias_mappings"] = alias_mappings
                if ambiguous_aliases:
                    item["ambiguous_aliases"] = ambiguous_aliases
                if catalog:
                    item["candidate_evidence"] = catalog
                if key == "payload" and task_state and task_state.get("equipment_type"):
                    robot = self.kb.get_rov(task_state["equipment_type"])
                    if robot:
                        item["onboard_payloads"] = list(robot.get("onboard_payloads") or [])
                        item["onboard_payload_groups"] = copy.deepcopy(robot.get("onboard_payload_groups") or {})
                        item["payload_groups"] = copy.deepcopy(robot.get("payload_groups") or {})
                        item["payload_spec_v2"] = copy.deepcopy(robot.get("payload_spec_v2") or {})
                        if hasattr(self.kb, "resolve_payload_hierarchy"):
                            hier = self.kb.resolve_payload_hierarchy(robot)
                            item["payload_metadata"] = hier.get("payload_metadata") or {}
                required.append(item)

        return required

    def build(
        self,
        task_state: dict,
        task_type_key: str,
        mode: str = "normal",   # "normal" | "emergency"
    ) -> tuple[dict, list[dict]]:
        """
        构建标准 flat JSON 并返回缺失字段列表。

        Returns:
            (json_dict, missing_fields)
            json_dict     — 尽可能填充的结果，缺失字段不出现在 dict 中
            missing_fields — [{"key": str, "label": str, "type": str, "allowed_values": [...]}]
        """
        schema_key = "emergency" if mode == "emergency" else "normal"
        schema = self._get_schema(task_type_key, schema_key)
        if not schema:
            return {}, [{"key": "task_type_key", "label": "任务类型", "type": "string", "allowed_values": []}]

        result: dict = {}
        missing: list[dict] = []

        for field_def in schema:
            key       = field_def["key"]
            label     = field_def["label"]
            ftype     = field_def["type"]
            allowed   = self._resolve_allowed(field_def, task_type_key, task_state)

            value = self._extract_field(key, ftype, field_def, task_state, task_type_key)

            if value is not None:
                result[key] = value
            elif ftype not in ("auto", "fixed"):
                missing_item = {
                    "key":            key,
                    "label":          label,
                    "type":           ftype,
                    "allowed_values": allowed,
                }
                if key == "payload":
                    missing_item.update(
                        self._selected_robot_payload_context(
                            task_type_key,
                            task_state,
                        )
                    )
                missing.append(missing_item)

        return result, missing

    def _selected_robot_payload_context(
        self,
        task_type_key: str,
        task_state: dict | None,
    ) -> dict:
        if not isinstance(task_state, dict):
            return {}
        eq_selectors = [
            task_state.get("equipment_type"),
            task_state.get("equipment_name"),
            task_state.get("equipment_family"),
            task_state.get("equipment_class"),
            task_state.get("equipment_unit_id"),
        ]
        robot = None
        for sel in eq_selectors:
            if not sel or not str(sel).strip():
                continue
            sel_str = str(sel).strip()
            robot = self.kb.get_rov_for_task(sel_str, task_type_key) or self.kb.get_rov(sel_str)
            if not robot and hasattr(self.kb, "resolve_robot_unit"):
                unit_res = self.kb.resolve_robot_unit(sel_str, task_type_key)
                if unit_res and unit_res.get("robot"):
                    robot = unit_res.get("robot")
            if robot:
                break

        if not robot and hasattr(self.kb, "resolve_robot_selection_from_task_state"):
            try:
                selection = self.kb.resolve_robot_selection_from_task_state(task_state, task_type=task_type_key)
                if selection and selection.get("variant"):
                    robot = selection.get("variant")
            except Exception:
                pass

        if not robot:
            return {}
        onboard = [
            str(item)
            for item in robot.get("onboard_payloads", [])
            if item is not None and str(item).strip()
        ]
        ctx = {
            "equipment_type": robot.get("full_name") or task_state.get("equipment_type") or "选定机器人",
            "onboard_payloads": onboard,
        }
        if hasattr(self.kb, "resolve_payload_hierarchy"):
            hier = self.kb.resolve_payload_hierarchy(robot)
            ctx["payload_metadata"] = hier.get("payload_metadata") or {}
        return ctx

    def get_allowed_values(self, task_type_key: str, field_key: str, mode: str = "normal") -> list[str]:
        """查询某个字段的合法值列表（供 normalizer 调用）"""
        schema_key = "emergency" if mode == "emergency" else "normal"
        schema = self._get_schema(task_type_key, schema_key)
        if not schema:
            return []
        for field_def in schema:
            if field_def["key"] == field_key:
                return self._resolve_allowed(field_def, task_type_key)
        return []

    def get_schema(self, task_type_key: str, mode: str = "normal") -> list[dict]:
        """返回完整 schema 定义列表"""
        schema_key = "emergency" if mode == "emergency" else "normal"
        return self._get_schema(task_type_key, schema_key) or []

    # ══════════════════════════════════════════════════════════════════════════
    # 字段值提取
    # ══════════════════════════════════════════════════════════════════════════

    def _extract_field(
        self,
        key: str,
        ftype: str,
        field_def: dict,
        task_state: dict,
        task_type_key: str,
    ) -> Any:
        if ftype == "auto":
            return task_state.get(key)

        if ftype == "fixed":
            return field_def.get("fixed_value")

        # tasktype: allowed_values 来自本模板的 task_type_values
        if ftype == "tasktype":
            raw = task_state.get(key)
            if raw is None:
                return None
            allowed = self._get_template_task_type_values(task_type_key)
            return raw if raw in allowed else None

        raw = task_state.get(key)

        if ftype == "coord":
            return self._validate_coord(raw)

        if ftype == "number":
            return self._validate_number(raw)

        if ftype == "datetime":
            return self._validate_datetime(raw)

        if ftype in ("object", "raw"):
            return raw if raw else None

        if ftype == "string":
            if raw is None or not isinstance(raw, str):
                return None
            allowed = self._resolve_allowed(field_def, task_type_key, task_state)
            if not allowed:
                return raw
            # 必须是 allowed_values 中的值，否则视为未规范化（缺失）
            if raw in allowed:
                return raw

            # 新增逻辑：去除所有空格后匹配，返回 allowed 中的原始值
            raw_stripped = raw.replace(" ", "")  # 去掉所有空格
            for item in allowed:
                if isinstance(item, str) and item.replace(" ", "") == raw_stripped:
                    return item  # 返回 allowed 里的原始值

            return None  # 未规范化，交给 normalizer 处理

        if ftype == "list":
            if not raw:
                return None
            raw_list = [raw] if isinstance(raw, str) else (list(raw) if isinstance(raw, (list, tuple, set)) else None)
            if not raw_list:
                return None
            allowed = self._resolve_allowed(field_def, task_type_key, task_state)
            if not allowed:
                return list(raw_list)

            allowed_stripped_map = {str(item).replace(" ", ""): item for item in allowed}
            valid_list = []
            for item in raw_list:
                if item in allowed:
                    valid_list.append(item)
                elif isinstance(item, str) and item.replace(" ", "") in allowed_stripped_map:
                    matched = allowed_stripped_map[item.replace(" ", "")]
                    valid_list.append(matched)
                else:
                    # 任一元素非法 → 整个列表返回 None
                    return None

            return list(valid_list)

        return None

    # ══════════════════════════════════════════════════════════════════════════
    # task_id 显式生成入口
    # ══════════════════════════════════════════════════════════════════════════

    def reserve_task_id(self, task_type_key: str) -> str:
        """显式预留新的任务业务编号 (<PREFIX>-YYYYMMDD-NNN)。

        权威前缀仅取自 KnowledgeBase.task_schemas["task_templates"][task_type_key]["code"]。
        前缀缺失或非法时直接抛出 IdReservationError。
        此函数消耗正式编号，只应在最终确认发布时调用一次。
        """
        return self._generate_task_id(task_type_key)

    def preview_task_id(self, task_type_key: str) -> str:
        """预览下一个任务业务编号 (<PREFIX>-YYYYMMDD-NNN)，只读估算，不消耗编号。

        用于草稿阶段向用户展示预计任务编号，对用户必须说明这是预估值。
        权威编号以发布时 reserve_task_id() 的返回值为准。

        前缀缺失或非法时直接抛出 IdReservationError。
        """
        templates = self.kb.task_schemas.get("task_templates", {})
        if task_type_key not in templates:
            raise IdReservationError(f"Task type key {task_type_key!r} not found in task templates schema.")

        template = templates[task_type_key]
        code = template.get("code")
        if not code or not validate_task_prefix(code):
            raise IdReservationError(
                f"Invalid or missing code prefix {code!r} for task_type_key {task_type_key!r}."
            )

        allowed_prefixes = [t.get("code") for t in templates.values() if t.get("code")]
        today = get_business_date().strftime("%Y%m%d")
        return peek_daily_task_id(
            code,
            today,
            3,
            [(get_task_dir(create=False), "task_id"), (get_history_dir(create=False), "task_id")],
            allowed_prefixes=allowed_prefixes,
        )

    def _generate_task_id(self, task_type_key: str, task_state: dict | None = None) -> str:
        templates = self.kb.task_schemas.get("task_templates", {})
        if task_type_key not in templates:
            raise IdReservationError(f"Task type key {task_type_key!r} not found in task templates schema.")

        template = templates[task_type_key]
        code = template.get("code")
        if not code or not validate_task_prefix(code):
            raise IdReservationError(
                f"Invalid or missing code prefix {code!r} for task_type_key {task_type_key!r}."
            )

        allowed_prefixes = [t.get("code") for t in templates.values() if t.get("code")]
        today = get_business_date().strftime("%Y%m%d")
        return next_daily_task_id(
            code,
            today,
            3,
            [(get_task_dir(create=False), "task_id"), (get_history_dir(create=False), "task_id")],
            allowed_prefixes=allowed_prefixes,
        )



    def _get_template_task_type_values(self, task_type_key: str) -> list[str]:
        """返回某模板下的合法 task_type 值（供 tasktype 字段校验用）"""
        templates = self.kb.task_schemas.get("task_templates", {})
        return templates.get(task_type_key, {}).get("task_type_values", [])

    # ══════════════════════════════════════════════════════════════════════════
    # 类型校验工具
    # ══════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _validate_coord(raw: Any) -> dict | None:
        return parse_coord_value(raw)

    @staticmethod
    def _validate_number(raw: Any) -> float | None:
        if raw is None:
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _validate_datetime(raw: Any) -> str | None:
        if not isinstance(raw, str) or "T" not in raw:
            return None
        return FieldNormalizer._normalize_datetime(raw)

    # ══════════════════════════════════════════════════════════════════════════
    # allowed_values 解析
    # ══════════════════════════════════════════════════════════════════════════

    def resolve_allowed_values(
        self,
        field_def: dict | str,
        task_type_key: str = "",
        task_state: dict | None = None,
    ) -> list[str]:
        """解析字段在当前任务状态下的合法候选值。"""
        if isinstance(field_def, str):
            field_name = field_def
            field_def = self.kb.task_schemas.get("fields", {}).get(field_name, {})
            if not field_def:
                field_def = {"allowed_values_ref": f"payload_options.{task_type_key}"}
        return self._resolve_allowed(field_def, task_type_key, task_state)

    def _resolve_alias_mappings(
        self,
        field_def: dict,
        task_type_key: str = "",
        task_state: dict | None = None,
    ) -> dict[str, str]:
        """向现有提取上下文提供分层 alias -> 标准值映射。

        allowed_values 仍只包含标准候选；aliases 仅用于识别用户的模糊表达，
        且不会跨机器人系列、型号和单机层级复用。
        """
        ref = field_def.get("allowed_values_ref")
        mappings: dict[str, str] = {}
        ambiguous_aliases: set[str] = set()

        def add_mapping(alias: object, standard: object) -> None:
            if not alias or not standard:
                return
            alias_text = str(alias)
            standard_text = str(standard)
            if alias_text in ambiguous_aliases:
                return
            existing = mappings.get(alias_text)
            if existing is not None and existing != standard_text:
                mappings.pop(alias_text, None)
                ambiguous_aliases.add(alias_text)
                return
            mappings[alias_text] = standard_text

        if ref == "robot_family_full_names":
            for _, family in self.kb.get_robot_families_for_task(task_type_key):
                standard = family.get("full_name")
                if not standard:
                    continue
                for alias in family.get("aliases", []):
                    add_mapping(alias, standard)
            return mappings

        if ref in ("robot_full_names", "robot_variant_full_names"):
            class_selector = (
                str(task_state.get("equipment_class") or "")
                if task_state
                else ""
            )
            family_selector = (
                str(task_state.get("equipment_family") or "")
                if task_state
                else ""
            )
            for robot in self.kb.get_task_allowed_robot_variants(
                task_type_key,
                family_selector or None,
                class_selector or None,
            ):
                standard = robot.get("full_name")
                if not standard:
                    continue
                for alias in robot.get("aliases", []):
                    add_mapping(alias, standard)
                # 兼容：允许 Family 级别的别名（如“天鹰座”）直接映射到对应的型号
                fam_id = robot.get("family_id")
                if fam_id:
                    fam_cfg = self.kb.robot_fleet.get("robot_families", {}).get(fam_id, {})
                    for alias in fam_cfg.get("aliases", []):
                        add_mapping(alias, standard)
            return mappings

        if ref == "robot_unit_ids":
            variant_selector = (
                str(task_state.get("equipment_type") or "")
                if task_state
                else ""
            )
            if not variant_selector:
                return {}
            robots = [
                self.kb.get_rov_for_task(variant_selector, task_type_key)
            ]
            for robot in (item for item in robots if item):
                fam_id = robot.get("family_id")
                fam_aliases = []
                if fam_id:
                    fam_cfg = self.kb.robot_fleet.get("robot_families", {}).get(fam_id, {})
                    fam_aliases = fam_cfg.get("aliases", [])
                for unit in robot.get("fleet_units", []):
                    unit_id = unit.get("unit_id")
                    if not unit_id:
                        continue
                    targets = [
                        unit_id,
                        unit.get("display_name"),
                        *unit.get("aliases", []),
                        *fam_aliases,  # 允许 Family 裸别名（如“天鹰座”）在单机搜寻阶段连带匹配映射
                    ]
                    for alias in targets:
                        add_mapping(alias, unit_id)

            return mappings

        return mappings



    def _resolve_candidate_catalog(
        self,
        field_def: dict,
        task_type_key: str = "",
        task_state: dict | None = None,
    ) -> list[dict]:
        """统一构建候选目录，避免 allowed_values / aliases / evidence 三处不一致。"""
        ref = field_def.get("allowed_values_ref")
        catalog: list[dict] = []

        if field_def.get("type") == "tasktype" or "allowed_values" in field_def or not ref:
            aliases_by_value = {}
            if field_def.get("key") == "cable_type":
                assets = getattr(self.kb, "assets", {}) or {}
                aliases_by_value = {
                    item["label"]: list(item.get("aliases") or [])
                    for item in assets.get("cable_types", []) if item.get("label")
                }
            return [
                {
                    "canonical_value": value,
                    "aliases": aliases_by_value.get(value, []),
                    "display_name": None,
                    "parent": None,
                }
                for value in self._resolve_allowed(field_def, task_type_key, task_state)
            ]

        if ref in ("robot_category_labels", "robot_class_labels", "robot_classes"):
            try:
                classes = self.kb.list_robot_classes(task_type_key)
                domain = self.kb.get_feasible_robot_selection_domain(
                    task_type_key,
                    task_state,
                )
                feasible_class_ids = {
                    item["class_id"] for item in domain["classes"]
                }
                for c in classes:
                    if c.get("class_id") not in feasible_class_ids:
                        continue
                    class_id = c.get("class_id")
                    name = c.get("full_name") or c.get("class_id")
                    if name:
                        class_node = next(
                            (
                                node
                                for node in domain["classes"]
                                if node.get("class_id") == class_id
                            ),
                            {},
                        )
                        feasible_family_ids = {
                            node.get("family_id")
                            for node in class_node.get("families", [])
                        }
                        class_aliases = [str(name), str(class_id)]
                        for a in (c.get("aliases", []) or []):
                            if a and str(a) not in class_aliases:
                                class_aliases.append(str(a))
                        descriptions: list[str] = []
                        for family_id, family in self.kb.robot_fleet.get(
                            "robot_families", {}
                        ).items():
                            if family_id not in feasible_family_ids:
                                continue
                            brief = " ".join(str(family.get("brief") or "").split())
                            if brief:
                                descriptions.append(brief[:500])
                        catalog.append({
                            "canonical_value": name,
                            "aliases": class_aliases,
                            "display_name": c.get("full_name"),
                            "parent": None,
                            "description": "\n".join(descriptions),
                        })
                return catalog
            except RobotSelectionDataError as exc:
                logger.warning("Robot candidate catalog resolution failed: ref=%s task=%s error=%s", ref, task_type_key, exc)
                return []

        if ref == "robot_family_full_names":
            for _, family in self.kb.get_robot_families_for_task(task_type_key):
                standard = family.get("full_name")
                if standard:
                    catalog.append(
                        {
                            "canonical_value": standard,
                            "aliases": list(family.get("aliases", []) or []),
                            "display_name": family.get("display_name"),
                            "parent": None,
                            "description": " ".join(str(family.get("brief") or "").split())[:500],
                        }
                    )
            return catalog


        if ref in ("robot_full_names", "robot_variant_full_names"):
            family_selector = str(task_state.get("equipment_family") or "") if task_state else ""
            class_selector = str(task_state.get("equipment_class") or "") if task_state else ""
            robots = self.kb.get_task_allowed_robot_variants(
                task_type_key,
                family_selector or None,
                class_selector or None,
            )
            domain = self.kb.get_feasible_robot_selection_domain(
                task_type_key,
                task_state,
            )
            family_id = (
                self.kb.resolve_robot_family_id(family_selector, task_type_key)
                if family_selector
                else None
            )
            class_id = (
                self.kb._resolve_class_key(class_selector)
                if class_selector
                else None
            )
            feasible_variant_ids = {
                variant["variant_id"]
                for class_node in domain["classes"]
                if not class_id or class_node["class_id"] == class_id
                for family in class_node["families"]
                if not family_id or family["family_id"] == family_id
                for variant in family["variants"]
            }
            for robot in robots:
                if robot.get("variant_id") not in feasible_variant_ids:
                    continue
                standard = robot.get("full_name")
                if standard:
                    parent = None
                    family = self.kb.robot_fleet.get("robot_families", {}).get(robot.get("family_id"))
                    if family and family.get("full_name"):
                        parent = {
                            "field": "equipment_family",
                            "value": family.get("full_name"),
                        }
                    catalog.append(
                        {
                            "canonical_value": standard,
                            "aliases": list(robot.get("aliases", []) or []),
                            "display_name": robot.get("display_name"),
                            "parent": parent,
                        }
                    )
            return catalog

        if ref == "robot_unit_ids":
            variant_selector = str(task_state.get("equipment_type") or "") if task_state else ""
            if not variant_selector:
                return []
            robot = self.kb.get_rov_for_task(variant_selector, task_type_key)
            if not robot:
                return []
            domain = self.kb.get_feasible_robot_selection_domain(
                task_type_key,
                task_state,
            )
            variant_node = next(
                (
                    variant
                    for class_node in domain["classes"]
                    for family in class_node["families"]
                    for variant in family["variants"]
                    if variant["variant_id"] == robot.get("variant_id")
                ),
                None,
            )
            if not variant_node:
                return []
            feasible_unit_ids = {
                unit["unit_id"] for unit in variant_node["units"]
            }
            for unit in robot.get("fleet_units", []):
                if unit.get("unit_id") not in feasible_unit_ids:
                    continue
                unit_id = unit.get("unit_id")
                if unit_id:
                    aliases = [
                        alias
                        for alias in [unit.get("display_name"), *(unit.get("aliases", []) or [])]
                        if alias
                    ]
                    catalog.append(
                        {
                            "canonical_value": unit_id,
                            "aliases": aliases,
                            "display_name": unit.get("display_name"),
                            "parent": {
                                "field": "equipment_type",
                                "value": robot.get("full_name"),
                            },
                        }
                    )
            return catalog

        aliases_by_name: dict[str, list[str]] = {}
        if field_def.get("key") == "payload":
            assets = getattr(self.kb, "assets", {}) or {}
            legacy_redirects = (
                (getattr(self.kb, "robot_fleet", {}) or {})
                .get("conformation_tree_v2", {})
                .get("legacy_redirects", {})
                .get("payload_name_aliases", {})
            ) or {}
            for item in (assets.get("payload_catalog") or {}).values():
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                cname = item["name"]
                merged = list(dict.fromkeys([*(item.get("aliases") or [])]))
                for old_n, new_n in legacy_redirects.items():
                    if new_n == cname and old_n != cname and old_n not in merged:
                        merged.append(old_n)
                aliases_by_name[cname] = merged
                for old_n, new_n in legacy_redirects.items():
                    if new_n == cname and old_n not in aliases_by_name:
                        aliases_by_name[old_n] = list(dict.fromkeys([cname, *merged]))

        def _payload_aliases_for(val: str) -> list[str]:
            if field_def.get("key") != "payload":
                return []
            if val in aliases_by_name:
                return [a for a in aliases_by_name[val] if a != val]
            if hasattr(self.kb, "get_payload_taxonomy_entry"):
                tax = self.kb.get_payload_taxonomy_entry(val)
                if tax:
                    cands = [tax["canonical_name"], *(tax.get("aliases") or [])]
                    return list(dict.fromkeys(a for a in cands if a and a != val))
            return []

        return [
            {
                "canonical_value": value,
                "aliases": _payload_aliases_for(value),
                "display_name": None,
                "parent": None,
            }
            for value in self._resolve_allowed(field_def, task_type_key, task_state)
        ]

    @staticmethod
    def canonicalize_payload_list(value: Any, field: dict) -> Any:
        """Map exact registered aliases without widening the allowed payloads."""
        if not isinstance(value, list):
            return value
        key = FieldNormalizer.make_match_key
        names = {key(name): name for name in field.get("allowed_values", [])}
        for alias, name in field.get("alias_mappings", {}).items():
            names.setdefault(key(alias), name)
        mapped = [names.get(key(item), item) if isinstance(item, str) else item for item in value]
        if mapped == value:
            return value
        result = []
        for item in mapped:
            if item not in result:
                result.append(item)
        return result

    def _build_alias_indexes(
        self,
        catalog: list[dict],
    ) -> tuple[dict[str, str], dict[str, list[str]]]:
        """拆分唯一 alias 与歧义 alias；歧义项保留给 LLM 语义兜底。"""
        alias_display: dict[str, str] = {}
        alias_targets: dict[str, dict[str, str]] = {}

        for item in catalog:
            standard = item.get("canonical_value")
            if not standard:
                continue
            for alias in item.get("aliases", []) or []:
                if not alias:
                    continue
                alias_text = str(alias)
                match_key = FieldNormalizer.make_match_key(alias_text)
                if not match_key:
                    continue
                alias_display.setdefault(match_key, alias_text)
                alias_targets.setdefault(match_key, {})[str(standard)] = str(standard)

        mappings: dict[str, str] = {}
        ambiguous_aliases: dict[str, list[str]] = {}
        for match_key, targets in alias_targets.items():
            alias_text = alias_display[match_key]
            values = list(targets.values())
            if len(values) == 1:
                mappings[alias_text] = values[0]
            else:
                ambiguous_aliases[alias_text] = values

        return mappings, ambiguous_aliases

    def _resolve_allowed(
        self,
        field_def: dict,
        task_type_key: str = "",
        task_state: dict | None = None,
    ) -> list[str]:
        # tasktype：合法值来自本模板的 task_type_values
        if field_def.get("type") == "tasktype":
            return self._get_template_task_type_values(task_type_key)

        # 内联定义优先
        if "allowed_values" in field_def:
            return field_def["allowed_values"]

        ref = field_def.get("allowed_values_ref")
        if not ref:
            return []

        dynamic_robot_refs = {
            "robot_category_labels",
            "robot_class_labels",
            "robot_classes",
            "robot_family_full_names",
            "robot_specifications",
            "equipment_specification",
            "robot_full_names",
            "robot_variant_full_names",
            "robot_unit_ids",
            "supported_payloads",
            "onboard_payloads",
            "all_payloads",
        }

        if ref in dynamic_robot_refs or ref.startswith("payload_options."):
            return self._lookup_ref(ref, task_type_key, task_state)

        if ref in self._ref_cache:
            return self._ref_cache[ref]

        result = self._lookup_ref(ref, task_type_key, task_state)
        self._ref_cache[ref] = result
        return result

    def _lookup_ref(
        self,
        ref: str,
        task_type_key: str = "",
        task_state: dict | None = None,
    ) -> list[str]:
        """
        解析 allowed_values_ref 字符串，从知识库中取对应列表。
        支持：
          robot_category_labels          → 所有 ROV 类型的 label
          robot_family_full_names        → 当前任务允许的机器人族 full_name
          robot_variant_full_names       → 当前任务及机器人族允许的型号 full_name
          robot_full_names               → robot_variant_full_names 的兼容名称
          payload_options.pipeline_inspection
          payload_options.tree_valve_operation
        """
        if ref in ("robot_category_labels", "robot_class_labels", "robot_classes"):
            try:
                classes = self.kb.list_robot_classes(task_type_key)
                domain = self.kb.get_feasible_robot_selection_domain(
                    task_type_key,
                    task_state,
                )
                feasible_class_ids = {
                    item["class_id"] for item in domain["classes"]
                }
                return [
                    c.get("full_name") or c.get("class_id")
                    for c in classes
                    if c and c.get("class_id") in feasible_class_ids
                ]
            except RobotSelectionDataError as exc:
                logger.warning("Robot category resolution failed: ref=%s task=%s error=%s", ref, task_type_key, exc)
                return []

        if ref == "robot_family_full_names":
            return self.kb.get_task_allowed_robot_family_names(task_type_key)

        if ref in ("robot_full_names", "robot_variant_full_names"):
            family_selector = ""
            class_selector = ""
            if task_state:
                family_selector = str(task_state.get("equipment_family") or "")
                class_selector = str(task_state.get("equipment_class") or "")
            robots = self.kb.get_task_allowed_robot_variants(
                task_type_key,
                family_selector or None,
                class_selector or None,
            )
            family_id = (
                self.kb.resolve_robot_family_id(family_selector, task_type_key)
                if family_selector
                else None
            )
            class_id = (
                self.kb._resolve_class_key(class_selector)
                if class_selector
                else None
            )
            feasible_variant_ids = {
                variant["variant_id"]
                for class_node in self.kb.get_feasible_robot_selection_domain(
                    task_type_key,
                    task_state,
                )["classes"]
                if not class_id or class_node["class_id"] == class_id
                for family in class_node["families"]
                if not family_id or family["family_id"] == family_id
                for variant in family["variants"]
            }
            return [
                robot["full_name"]
                for robot in robots
                if robot.get("variant_id") in feasible_variant_ids
            ]

        if ref == "robot_unit_ids":
            class_selector = str(task_state.get("equipment_class") or "") if task_state else ""
            family_selector = str(task_state.get("equipment_family") or "") if task_state else ""
            type_selector = task_state.get("equipment_type") if task_state else None
            if class_selector and family_selector and type_selector:
                try:
                    robot = self.kb.get_rov_for_task(str(type_selector), task_type_key)
                    units = self.kb.list_robot_units(
                        class_selector,
                        family_selector,
                        type_selector,
                        task_type_key,
                    )
                    domain = self.kb.get_feasible_robot_selection_domain(
                        task_type_key,
                        task_state,
                    )
                    variant_node = next(
                        (
                            variant
                            for class_node in domain["classes"]
                            for family in class_node["families"]
                            for variant in family["variants"]
                            if robot and variant["variant_id"] == robot.get("variant_id")
                        ),
                        None,
                    )
                    feasible_unit_ids = {
                        unit["unit_id"]
                        for unit in (variant_node["units"] if variant_node else [])
                    }
                    units = [
                        unit
                        for unit in units
                        if unit.get("unit_id") in feasible_unit_ids
                    ]
                    if units:
                        return [u.get("unit_id") for u in units if u and u.get("unit_id")]
                except RobotSelectionDataError as exc:
                    logger.warning("Robot unit resolution failed: ref=%s task=%s error=%s", ref, task_type_key, exc)
                    return []
            return self._get_robot_unit_ids(task_type_key, task_state)

        if ref.startswith("payload_options."):
            task_key = ref.split(".", 1)[1]
            raw_commons = list(self.kb.assets.get("payload_options", {}).get(task_key, {}).get("common", []))
            if hasattr(self.kb, "get_payload_taxonomy_entry"):
                task_commons = [
                    p for p in raw_commons
                    if (self.kb.get_payload_taxonomy_entry(p) or {}).get("is_mission_payload", True)
                ]
            else:
                task_commons = raw_commons
            eq_type = str(task_state.get("equipment_type") or "") if task_state else ""
            if eq_type:
                robot = self.kb.get_rov(eq_type)
                if robot:
                    # 当选定机器人后，推荐与合法携带工具只包含该机器支持的扩展载荷 supported_payloads
                    # （优先按当前任务通用建议集 task_commons 排序，再包含机器的其他 supported_payloads，排除自带设备 onboard_payloads）
                    robot_supported = list(robot.get("raw_supported_payloads", robot.get("supported_payloads", [])))
                    robot_supported_map = {p.strip().replace(" ", ""): p for p in robot_supported}
                    res = []
                    seen = set()
                    for item in task_commons:
                        k = item.strip().replace(" ", "")
                        if k in robot_supported_map and k not in seen:
                            res.append(robot_supported_map[k])
                            seen.add(k)
                    for item in robot_supported:
                        k = item.strip().replace(" ", "")
                        if k not in seen:
                            res.append(item)
                            seen.add(k)
                    return res
            if task_state and task_state.get("task_type_key"):
                # With no specific model, offer extensions supported by at least one
                # eligible model. Its onboard instruments cannot become optional tools.
                supported = dict.fromkeys(
                    tool for _, _, model in self.kb.worksheet_variants(task_type_key, task_state)
                    for tool in self.kb.get_rov(model["full_name"])["supported_payloads"]
                )
                return list(dict.fromkeys([*(t for t in task_commons if t in supported), *supported]))
            return task_commons

        if ref in ("supported_payloads", "onboard_payloads", "all_payloads"):
            eq_type = str(task_state.get("equipment_type") or "") if task_state else ""
            if eq_type:
                robot = self.kb.get_rov(eq_type)
                if robot:
                    if ref == "onboard_payloads":
                        return list(robot.get("onboard_payloads", []))
                    elif ref == "supported_payloads":
                        return list(robot.get("raw_supported_payloads", robot.get("supported_payloads", [])))
                    else:
                        return list(robot.get("supported_payloads", []))
            robots = self.kb.get_task_allowed_robot_variants(task_type_key) if task_type_key else self.kb.get_all_rovs()
            res: set[str] = set()
            for r in robots:
                if ref == "onboard_payloads":
                    res.update(r.get("onboard_payloads", []))
                elif ref == "supported_payloads":
                    res.update(r.get("raw_supported_payloads", r.get("supported_payloads", [])))
                else:
                    res.update(r.get("supported_payloads", []))
            return sorted(res)

        return []

    def _get_robot_unit_ids(
        self,
        task_type_key: str = "",
        task_state: dict | None = None,
    ) -> list[str]:
        selector = ""
        if task_state:
            selector = str(task_state.get("equipment_type") or "")

        if selector:
            robot = self.kb.get_rov(selector)
            if not robot or not self.kb.robot_matches_task(robot, task_type_key):
                return []
            domain = self.kb.get_feasible_robot_selection_domain(
                task_type_key,
                task_state,
            )
            variant_node = next(
                (
                    variant
                    for class_node in domain["classes"]
                    for family in class_node["families"]
                    for variant in family["variants"]
                    if variant["variant_id"] == robot.get("variant_id")
                ),
                None,
            )
            feasible_unit_ids = {
                unit["unit_id"]
                for unit in (variant_node["units"] if variant_node else [])
            }
            return [
                unit_id
                for unit_id in robot.get("unit_ids", [])
                if unit_id in feasible_unit_ids
            ]

        # 没有 equipment_type 时无法确定 model_variant，不能把当前任务下
        # 所有型号的 fleet_units 混成一个候选列表。
        return []

    # ══════════════════════════════════════════════════════════════════════════
    # Schema 获取
    # ══════════════════════════════════════════════════════════════════════════

    def _get_schema(self, task_type_key: str, schema_key: str) -> list[dict] | None:
        task_templates = self.kb.task_schemas.get("task_templates", {})
        task_cfg = task_templates.get(task_type_key, {})
        return task_cfg.get("output_schema", {}).get(schema_key)
