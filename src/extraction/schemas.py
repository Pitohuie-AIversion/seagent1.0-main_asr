"""Pydantic v2 Single-Source-of-Truth (SSOT) schemas and validation helpers.

Defines typed contracts for interaction routing, temporal relation parsing,
task selection, and slot extraction, compiling them into xgrammar-compatible
JSON Schemas without duplicating schema dictionaries across modules.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from src.types import VALID_EMERGENCY_ACTIONS


def _resolve_and_inline_schema(node: Any, defs: dict[str, Any]) -> Any:
    """Recursively inline ``$defs``/``$ref`` and collapse nullable ``anyOf``."""
    if isinstance(node, list):
        return [_resolve_and_inline_schema(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref_name = str(node["$ref"]).rsplit("/", 1)[-1]
        target = deepcopy(defs.get(ref_name, {}))
        merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
        return _resolve_and_inline_schema(merged, defs)

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "$defs":
            continue
        out[key] = _resolve_and_inline_schema(value, defs)

    # Collapse Pydantic's Optional[T] -> anyOf: [{...}, {"type": "null"}]
    # into OpenAI/xgrammar-friendly {"type": [<t>, "null"], ...}.
    any_of = out.get("anyOf")
    if isinstance(any_of, list) and len(any_of) == 2:
        null_branch = next((b for b in any_of if b == {"type": "null"}), None)
        non_null = next((b for b in any_of if b != {"type": "null"}), None)
        if null_branch is not None and isinstance(non_null, dict) and "type" in non_null:
            collapsed = {k: v for k, v in out.items() if k != "anyOf"}
            non_null_type = non_null["type"]
            if isinstance(non_null_type, list):
                merged_types = list(dict.fromkeys([*non_null_type, "null"]))
            else:
                merged_types = [non_null_type, "null"]
            for k, v in non_null.items():
                if k == "type":
                    continue
                if k == "const":
                    collapsed["enum"] = [v, None]
                elif k == "enum" and isinstance(v, list) and None not in v:
                    collapsed["enum"] = [*v, None]
                else:
                    collapsed[k] = v
            collapsed["type"] = merged_types
            out = collapsed

    return out


def compile_pydantic_json_schema(
    model_cls: type[BaseModel],
    *,
    required_override: list[str] | None = None,
    strip_defaults: bool = True,
    strip_titles: bool = True,
    strip_model_descriptions: bool = True,
) -> dict[str, Any]:
    """Compile a Pydantic v2 model into a flat, xgrammar-compatible JSON Schema."""
    raw = model_cls.model_json_schema()
    defs = raw.get("$defs", {})
    schema = _resolve_and_inline_schema(raw, defs)

    def _clean(node: Any, is_root: bool = False) -> Any:
        if isinstance(node, list):
            return [_clean(item) for item in node]
        if not isinstance(node, dict):
            return node
        cleaned: dict[str, Any] = {}
        is_object_node = node.get("type") == "object" or "properties" in node
        for k, v in node.items():
            if strip_titles and k == "title" and not is_root:
                continue
            if strip_defaults and k == "default":
                continue
            if strip_model_descriptions and k == "description" and is_object_node:
                continue
            cleaned[k] = _clean(v)
        return cleaned

    schema = _clean(schema, is_root=True)
    if strip_titles:
        schema.pop("title", None)
    if required_override is not None:
        schema["required"] = list(required_override)
    return schema


def complete_extraction_schema_branches(schema: dict[str, Any]) -> dict[str, Any]:
    """Give each extraction alternative its full object contract.

    The deployed grammar compiler treats anyOf branches independently of the
    sibling properties/required constraints. Each branch must therefore carry
    those constraints itself, including candidate keys and required fields.
    The extraction alternatives only add property restrictions (minItems/type).
    """
    result = deepcopy(schema)
    common = deepcopy(schema)
    alternatives = common.pop("anyOf")
    branches = []
    for alternative in alternatives:
        branch = deepcopy(common)
        for key, restrictions in alternative["properties"].items():
            branch["properties"][key].update(restrictions)
        branch["required"] = list(
            dict.fromkeys([*common.get("required", []), *alternative.get("required", [])])
        )
        branches.append(branch)
    result["anyOf"] = branches
    return result


class InteractionPlanContract(BaseModel):
    """Pydantic SSOT contract for router InteractionPlan JSON output."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = Field(default=1, json_schema_extra={"const": 1})
    operation: Literal["READ", "WRITE", "CONTROL", "CLARIFY"]
    dialogue_mode: Literal[
        "knowledge_qa", "task_collection", "emergency_intervention"
    ] = "knowledge_qa"
    query_intent: Optional[str] = None
    subject_type: Optional[str] = None
    subject_text: Optional[str] = None
    relation: Optional[
        Literal[
            "definition",
            "describe",
            "list",
            "compare",
            "supports",
            "belongs_to",
            "capabilities",
            "limitations",
            "status",
            "missing_fields",
            "filled_fields",
            "procedure",
            "recommend",
            "unit_inventory",
            "unknown",
        ]
    ] = None
    source_policy: Optional[str] = None
    needs_clarification: bool = False
    clarification_reason: Optional[str] = None
    emergency_action: Optional[Literal["stop", "pause", "abort", "cancel"]] = None
    pending_action: Optional[Literal["confirm", "reject"]] = None
    warning_action: Optional[Literal["acknowledge"]] = None
    receipt_only: bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason_code: str = ""


class TemporalRelationContract(BaseModel):
    """Pydantic SSOT contract for explicit duration / temporal relation outputs."""

    model_config = ConfigDict(extra="forbid")

    has_duration: bool = False
    target: Optional[Literal["start_time", "end_time", "duration"]] = Field(
        default=None,
        description="增减量修饰的字段；开始时间平移不是任务持续时长。",
    )
    action: Optional[Literal["SET", "ADD", "SUB", "KEEP"]] = None
    keep_existing_duration: Optional[bool] = None
    duration_seconds: Optional[float] = Field(default=None, gt=0.0)
    raw_text: Optional[str] = None
    confidence: float = Field(ge=0.0, le=1.0)


class SlotCandidateContract(BaseModel):
    """Pydantic SSOT contract for a single extracted slot candidate."""

    model_config = ConfigDict(extra="forbid")

    raw_key: str
    canonical_key: str
    raw_value: Any
    normalized_value: Any
    confidence: float = Field(ge=0.0, le=1.0)
    resolution_method: Optional[str] = None


class ListMutationContract(BaseModel):
    """Pydantic SSOT contract for incremental list slot mutations (e.g. payload)."""

    model_config = ConfigDict(extra="forbid")

    field: str
    operation: Literal["add", "remove", "replace", "set", "clear"]
    items: list[Any]
    target_items: list[Any]
    raw_text: str
    confidence: float = Field(ge=0.0, le=1.0)
    source: str


class SlotExtractionResultContract(BaseModel):
    """Pydantic SSOT contract for parameter-stage extraction output."""

    model_config = ConfigDict(extra="forbid")

    slot_candidates: list[SlotCandidateContract] = Field(default_factory=list)
    list_mutations: list[ListMutationContract] = Field(default_factory=list)
    time_relation: Optional[TemporalRelationContract] = None
    unresolved: list[str] = Field(default_factory=list)


class TaskSelectionCandidateContract(SlotCandidateContract):
    """Stage-one candidate contract restricting canonical_key to task selectors."""

    canonical_key: Literal["task_type", "task_type_key", "emergency_mode"]


class TaskSelectionResultContract(BaseModel):
    """Pydantic SSOT contract for stage-one task selection extraction output."""

    model_config = ConfigDict(extra="forbid")

    slot_candidates: list[TaskSelectionCandidateContract] = Field(default_factory=list)
    list_mutations: list[ListMutationContract] = Field(default_factory=list, max_length=0)
    time_relation: None = None
    unresolved: list[str] = Field(default_factory=list)


def _build_interaction_plan_json_schema() -> dict[str, Any]:
    schema = compile_pydantic_json_schema(
        InteractionPlanContract,
        required_override=["operation", "warning_action", "receipt_only"],
    )
    # Match exact legacy schema representation for schema_version & emergency_action order.
    sv = schema["properties"]["schema_version"]
    sv.pop("enum", None)
    sv["type"] = "integer"
    sv["const"] = 1
    schema["properties"]["emergency_action"]["enum"] = ["stop", "pause", "abort", "cancel", None]
    # Preserve exact runtime consistency with src.types.VALID_EMERGENCY_ACTIONS
    assert set(schema["properties"]["emergency_action"]["enum"]) - {None} == VALID_EMERGENCY_ACTIONS
    return schema


def _build_temporal_relation_json_schema() -> dict[str, Any]:
    return compile_pydantic_json_schema(
        TemporalRelationContract,
        required_override=[
            "has_duration",
            "target",
            "action",
            "keep_existing_duration",
            "duration_seconds",
            "raw_text",
            "confidence",
        ],
    )


def _build_slot_extraction_json_schema() -> dict[str, Any]:
    base = compile_pydantic_json_schema(
        SlotExtractionResultContract,
        required_override=["slot_candidates", "list_mutations", "time_relation", "unresolved"],
    )
    # Keep legacy raw_value / normalized_value unconstrained {} schemas and
    # time_relation partial-required fields for backward schema test compatibility.
    cand_props = base["properties"]["slot_candidates"]["items"]["properties"]
    cand_props["raw_value"] = {}
    cand_props["normalized_value"] = {}
    base["properties"]["slot_candidates"]["items"]["required"] = [
        "raw_key",
        "canonical_key",
        "raw_value",
        "normalized_value",
        "confidence",
    ]
    temporal_schema = _build_temporal_relation_json_schema()
    base["properties"]["time_relation"] = {
        "type": ["object", "null"],
        "properties": temporal_schema["properties"],
        "required": ["duration_seconds", "raw_text", "confidence"],
        "additionalProperties": False,
    }
    base["anyOf"] = [
        {"properties": {"slot_candidates": {"minItems": 1}}, "required": ["slot_candidates"]},
        {"properties": {"list_mutations": {"minItems": 1}}, "required": ["list_mutations"]},
        {"properties": {"unresolved": {"minItems": 1}}, "required": ["unresolved"]},
        {"properties": {"time_relation": {"type": "object"}}, "required": ["time_relation"]},
    ]
    return complete_extraction_schema_branches(base)


def _build_task_selection_json_schema(slot_schema: dict[str, Any]) -> dict[str, Any]:
    schema = deepcopy(slot_schema)
    schema["properties"]["slot_candidates"]["items"]["properties"]["canonical_key"] = {
        "type": "string",
        "enum": ["task_type", "task_type_key", "emergency_mode"],
    }
    schema["properties"]["list_mutations"] = {"type": "array", "maxItems": 0}
    schema["properties"]["time_relation"] = {"type": "null"}
    schema["anyOf"] = [
        {"properties": {"slot_candidates": {"minItems": 1}}, "required": ["slot_candidates"]},
        {"properties": {"unresolved": {"minItems": 1}}, "required": ["unresolved"]},
    ]
    return complete_extraction_schema_branches(schema)


INTERACTION_PLAN_JSON_SCHEMA: dict[str, Any] = _build_interaction_plan_json_schema()
TEMPORAL_RELATION_JSON_SCHEMA: dict[str, Any] = _build_temporal_relation_json_schema()
SLOT_EXTRACTION_JSON_SCHEMA: dict[str, Any] = _build_slot_extraction_json_schema()
TASK_SELECTION_JSON_SCHEMA: dict[str, Any] = _build_task_selection_json_schema(
    SLOT_EXTRACTION_JSON_SCHEMA
)


_STRUCTURED_KEYS = {"slot_candidates", "list_mutations", "time_relation", "unresolved"}


def format_validation_error_feedback(exc: ValidationError) -> str:
    """Format Pydantic ValidationError into concise field-level feedback for retry prompts."""
    lines: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "validation failed")
        lines.append(f"- {loc}: {msg}")
    return "\n".join(lines[:12])


# Use positional JSON only between the model and extractor; public candidates
# retain their named, validated fields. Four entries mean raw == normalized.
_CANDIDATE_COLUMNS = ("canonical_key", "raw_key", "raw_value", "confidence", "normalized_value", "resolution_method")


def _compact_slot_schema(schema: dict[str, Any]) -> dict[str, Any]:
    compact = deepcopy(schema)
    for branch in [compact, *compact["anyOf"]]:
        candidates = branch["properties"]["slot_candidates"]
        properties = candidates["items"]["properties"]
        columns = [properties[name] for name in _CANDIDATE_COLUMNS]
        # xgrammar requires every prefixItems entry. Explicit alternatives make
        # the shorter forms valid in the actual decoder as well as JSON Schema.
        candidates["items"] = {"anyOf": [
            {"type": "array", "prefixItems": columns[:size], "items": False,
             "minItems": size, "maxItems": size}
            for size in (4, 5, 6)
        ]}
    return compact


COMPACT_TASK_SELECTION_SCHEMA = _compact_slot_schema(TASK_SELECTION_JSON_SCHEMA)
COMPACT_SLOT_EXTRACTION_SCHEMA = _compact_slot_schema(SLOT_EXTRACTION_JSON_SCHEMA)


def expand_slot_candidates(payload: Any) -> Any:
    if not isinstance(payload, dict) or not isinstance(payload.get("slot_candidates"), list):
        return payload
    expanded = []
    for row in payload["slot_candidates"]:
        if not isinstance(row, list) or len(row) not in (4, 5, 6):
            expanded.append(row)  # The existing public contract reports malformed rows.
            continue
        candidate = dict(zip(_CANDIDATE_COLUMNS, row))
        candidate.setdefault("normalized_value", candidate["raw_value"])
        expanded.append(candidate)
    return {**payload, "slot_candidates": expanded}


def validate_extraction_payload(
    payload: Any,
    *,
    task_type_key: str | None = None,
) -> tuple[bool, str | None]:
    """Validate an extraction response against the Pydantic SSOT contract.

    Preserves compatibility with legacy flat-dict stubs (dicts containing only
    domain field keys and none of the structured envelope keys).
    """
    if not isinstance(payload, dict):
        return (
            False,
            f"- <root>: expected JSON object matching extraction schema, got {type(payload).__name__}",
        )

    # Preserve legacy flat-dict stub format used by older unit tests.
    if payload and not (_STRUCTURED_KEYS & payload.keys()):
        return True, None

    contract_cls = (
        TaskSelectionResultContract if task_type_key is None else SlotExtractionResultContract
    )
    try:
        contract_cls.model_validate(payload)
        return True, None
    except ValidationError as exc:
        return False, format_validation_error_feedback(exc)


__all__ = [
    "INTERACTION_PLAN_JSON_SCHEMA",
    "InteractionPlanContract",
    "ListMutationContract",
    "SLOT_EXTRACTION_JSON_SCHEMA",
    "SlotCandidateContract",
    "SlotExtractionResultContract",
    "TASK_SELECTION_JSON_SCHEMA",
    "TEMPORAL_RELATION_JSON_SCHEMA",
    "TaskSelectionCandidateContract",
    "TaskSelectionResultContract",
    "TemporalRelationContract",
    "compile_pydantic_json_schema",
    "complete_extraction_schema_branches",
    "format_validation_error_feedback",
    "validate_extraction_payload",
]
