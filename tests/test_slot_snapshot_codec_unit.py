"""Unit tests for src/slots/codec/slot_snapshot_codec.py."""

from __future__ import annotations

import copy
import math
from typing import Any

import pytest

from src.slots.codec.slot_snapshot_codec import (
    SLOT_SNAPSHOT_SCHEMA_VERSION,
    SlotSnapshotCodec,
    SnapshotValidationError,
    _robot_selection_lineage_contract_error,
    normalize_slot_value_type,
    validate_specification_object,
)
from src.slots.slot_store import Slot, SlotStore, ValidationAcknowledgement
from src.validation.validator import ValidationResult, Violation


# ---------------------------------------------------------------------------
# normalize_slot_value_type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("schema_type", "value", "expected"),
    [
        ("string", "hello", "string"),
        ("STRING", "hello", "string"),
        ("number", 12.5, "number"),
        ("boolean", True, "boolean"),
        ("list", ["a", "b"], "list"),
        ("coord", {"lat": 20.0, "lon": 115.0}, "coord"),
        ("datetime", "2026-06-01T10:00:00", "datetime"),
        ("object", {"k": "v"}, "object"),
        ("string", {"lat": 21.5, "lon": 114.2}, "coord"),
        ("string", "2026-06-01T10:00:00", "datetime"),
        ("string", "2026-06-01T10:00:00Z", "datetime"),
        ("string", "not-T-iso-date", "string"),
        ("string", None, "string"),
        ("tasktype", "管缆巡检", "string"),
        ("raw", "原始值", "string"),
        ("auto", True, "boolean"),
        ("auto", 42, "number"),
        ("auto", 3.14, "number"),
        ("auto", ["cam"], "list"),
        ("auto", {"lat": 18.0, "lon": 112.0}, "coord"),
        ("auto", {"foo": "bar"}, "object"),
        ("auto", "2026-06-01T08:30:00", "datetime"),
        ("auto", "plain text", "string"),
        ("auto", None, "string"),
        ("fixed", 99, "number"),
        ("fixed", None, "string"),
        (None, False, "boolean"),
        (None, 100.0, "number"),
        (None, [1, 2], "list"),
        (None, {"lat": 0.0, "lon": 0.0}, "coord"),
        (None, {"a": 1}, "object"),
        (None, "2026-06-01T12:00:00", "datetime"),
        (None, "short", "string"),
        (None, None, "string"),
    ],
)
def test_normalize_slot_value_type_valid_and_legacy_types(
    schema_type: str | None,
    value: Any,
    expected: str,
) -> None:
    """Maps canonical, legacy, and value-inferred types deterministically."""
    assert normalize_slot_value_type(schema_type, value) == expected


def test_normalize_slot_value_type_preserves_unknown_schema_type() -> None:
    """Unknown schema_type is returned unchanged so validation can fail closed."""
    assert normalize_slot_value_type("custom_unknown", "abc") == "custom_unknown"


# ---------------------------------------------------------------------------
# validate_specification_object
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec_obj",
    [
        None,
        {
            "type": "power_hp",
            "value": 75,
            "unit": "hp",
            "display_value": "75HP",
            "variant_id": "observation_rov_75hp",
        },
        {
            "type": "power_hp",
            "value": 250.0,
            "unit": "HP",
            "display_value": "250HP",
            "variant_id": "general_work_class_rov_250hp",
        },
        {
            "type": "diameter_mm",
            "value": 324,
            "unit": "mm",
            "display_value": "324mm",
            "variant_id": "autonomous_underwater_vehicle_324cc",
        },
    ],
)
def test_validate_specification_object_accepts_valid_specs(spec_obj: Any) -> None:
    """Valid power_hp, diameter_mm, and None specs pass validation."""
    validate_specification_object(spec_obj)


@pytest.mark.parametrize(
    ("bad_spec", "match"),
    [
        ("75HP", "must be a dictionary"),
        (True, "must be a dictionary"),
        (123, "must be a dictionary"),
        (
            {"type": "power_hp", "value": 75, "unit": "hp", "display_value": "75HP"},
            "missing required field 'variant_id'",
        ),
        (
            {
                "type": "unknown_type",
                "value": 75,
                "unit": "hp",
                "display_value": "75HP",
                "variant_id": "v1",
            },
            "must be 'power_hp' or 'diameter_mm'",
        ),
        (
            {
                "type": "power_hp",
                "value": 75,
                "unit": "mm",
                "display_value": "75HP",
                "variant_id": "v1",
            },
            "unit must be 'hp'",
        ),
        (
            {
                "type": "diameter_mm",
                "value": 324,
                "unit": "hp",
                "display_value": "324mm",
                "variant_id": "v1",
            },
            "unit must be 'mm'",
        ),
        (
            {
                "type": "power_hp",
                "value": 75,
                "unit": "hp",
                "display_value": "",
                "variant_id": "v1",
            },
            "display_value must be a non-empty string",
        ),
        (
            {
                "type": "power_hp",
                "value": 75,
                "unit": "hp",
                "display_value": "75HP",
                "variant_id": "",
            },
            "variant_id must be a non-empty string",
        ),
        (
            {
                "type": "power_hp",
                "value": 0,
                "unit": "hp",
                "display_value": "0HP",
                "variant_id": "v1",
            },
            "finite positive number",
        ),
        (
            {
                "type": "power_hp",
                "value": -10,
                "unit": "hp",
                "display_value": "-10HP",
                "variant_id": "v1",
            },
            "finite positive number",
        ),
        (
            {
                "type": "power_hp",
                "value": True,
                "unit": "hp",
                "display_value": "1HP",
                "variant_id": "v1",
            },
            "finite positive number",
        ),
        (
            {
                "type": "power_hp",
                "value": math.nan,
                "unit": "hp",
                "display_value": "NaN",
                "variant_id": "v1",
            },
            "finite positive number",
        ),
        (
            {
                "type": "power_hp",
                "value": math.inf,
                "unit": "hp",
                "display_value": "Inf",
                "variant_id": "v1",
            },
            "finite positive number",
        ),
    ],
)
def test_validate_specification_object_rejects_invalid_specs(bad_spec: Any, match: str) -> None:
    """Malformed or inconsistent specification objects raise SnapshotValidationError."""
    with pytest.raises(SnapshotValidationError, match=match):
        validate_specification_object(bad_spec)


# ---------------------------------------------------------------------------
# _robot_selection_lineage_contract_error
# ---------------------------------------------------------------------------


def test_robot_selection_lineage_no_explicit_selector() -> None:
    """Returns None when no robot selector is set or all selectors are None."""
    assert _robot_selection_lineage_contract_error({}, None) is None
    assert _robot_selection_lineage_contract_error({"equipment_class": None}, "bad") is None


@pytest.mark.parametrize(
    ("task_state", "selection"),
    [
        (
            {"equipment_class": "observation_rov"},
            {"robot_class": "observation_rov"},
        ),
        (
            {"equipment_family": "观察级深海机器人"},
            {"robot_class": "observation_rov", "family_id": "observation_rov"},
        ),
        (
            {"equipment_type": "观察级深海机器人 75HP"},
            {
                "robot_class": "observation_rov",
                "family_id": "observation_rov",
                "variant_id": "observation_rov_75hp",
                "equipment_type": "观察级深海机器人 75HP",
            },
        ),
        (
            {"equipment_unit_id": "OBSROV-75-001"},
            {
                "robot_class": "observation_rov",
                "family_id": "observation_rov",
                "variant_id": "observation_rov_75hp",
                "equipment_type": "观察级深海机器人 75HP",
                "unit_id": "OBSROV-75-001",
            },
        ),
    ],
)
def test_robot_selection_lineage_valid_all_four_levels(
    task_state: dict[str, Any],
    selection: dict[str, Any],
) -> None:
    """All four selector levels return None when full canonical lineage is present."""
    assert _robot_selection_lineage_contract_error(task_state, selection) is None


@pytest.mark.parametrize(
    "selector_key",
    ["equipment_class", "equipment_family", "equipment_type", "equipment_unit_id"],
)
@pytest.mark.parametrize("bad_selection", [None, "invalid", ["list"], 42])
def test_robot_selection_lineage_non_dict_selection(
    selector_key: str,
    bad_selection: Any,
) -> None:
    """Non-dict selection always reports the root missing lineage field ('robot_class')."""
    assert (
        _robot_selection_lineage_contract_error({selector_key: "val"}, bad_selection)
        == "robot_class"
    )


@pytest.mark.parametrize(
    ("task_state", "selection", "expected_missing"),
    [
        ({"equipment_class": "observation_rov"}, {}, "robot_class"),
        ({"equipment_class": "observation_rov"}, {"robot_class": "   "}, "robot_class"),
        (
            {"equipment_family": "观察级深海机器人"},
            {"robot_class": "observation_rov"},
            "family_id",
        ),
        (
            {"equipment_family": "观察级深海机器人"},
            {"family_id": "observation_rov"},
            "robot_class",
        ),
        (
            {"equipment_type": "观察级深海机器人 75HP"},
            {"robot_class": "observation_rov", "family_id": "observation_rov"},
            "variant_id",
        ),
        (
            {"equipment_type": "观察级深海机器人 75HP"},
            {
                "robot_class": "observation_rov",
                "family_id": "observation_rov",
                "variant_id": "observation_rov_75hp",
                "equipment_type": "",
            },
            "equipment_type",
        ),
        (
            {"equipment_unit_id": "OBSROV-75-001"},
            {
                "robot_class": "observation_rov",
                "family_id": "observation_rov",
                "variant_id": "observation_rov_75hp",
                "equipment_type": "观察级深海机器人 75HP",
            },
            "unit_id",
        ),
        (
            {"equipment_unit_id": "OBSROV-75-001"},
            {
                "robot_class": "observation_rov",
                "family_id": "observation_rov",
                "variant_id": None,
                "equipment_type": "观察级深海机器人 75HP",
                "unit_id": "OBSROV-75-001",
            },
            "variant_id",
        ),
    ],
)
def test_robot_selection_lineage_missing_or_blank_fields(
    task_state: dict[str, Any],
    selection: dict[str, Any],
    expected_missing: str,
) -> None:
    """Missing, None, or whitespace-only lineage fields are reported across all 4 levels."""
    assert _robot_selection_lineage_contract_error(task_state, selection) == expected_missing


# ---------------------------------------------------------------------------
# export_snapshot <-> restore_snapshot symmetry (Schema v2)
# ---------------------------------------------------------------------------


def test_export_and_restore_snapshot_v2_symmetry(make_kb) -> None:
    """Schema v2 round-trip preserves slots, versions, unresolved, validation, and acks."""
    kb = make_kb()
    store = SlotStore(kb=kb)
    slots = store.clone_slots()

    slots["task_type"] = Slot(
        slot_name="task_type",
        value="管缆巡检",
        value_type="string",
        status="valid",
        source="user_input",
        raw_value="巡检管缆",
        confidence=0.98,
    )
    slots["task_type_key"] = Slot(
        slot_name="task_type_key",
        value="pipeline_inspection",
        value_type="string",
        status="valid",
        source="user_input",
        raw_value="pipeline_inspection",
        confidence=0.99,
    )
    slots["water_depth"] = Slot(
        slot_name="water_depth",
        value=300.0,
        value_type="number",
        status="conflict",
        source="llm_semantic",
        raw_value="很深很深",
        confidence=0.72,
        validation_error="无法将 'abc' 规范化为数值",
        candidate_value="abc",
    )
    slots["oilfield_coordinates"] = Slot(
        slot_name="oilfield_coordinates",
        value={"lat": 20.5, "lon": 115.25},
        value_type="coord",
        status="valid",
        source="oilfield_default",
    )
    slots["start_time"] = Slot(
        slot_name="start_time",
        value="2026-06-01T10:00:00",
        value_type="datetime",
        status="valid",
        source="user_input",
        raw_value="明天上午10点",
    )
    slots["payload"] = Slot(
        slot_name="payload",
        value=["高清水下摄像机"],
        value_type="list",
        status="valid",
        source="user_input",
    )
    slots["equipment_unit_id"] = Slot(
        slot_name="equipment_unit_id",
        value="OBSROV-75-001",
        value_type="string",
        status="valid",
        source="user_input",
    )
    slots["equipment_type"] = Slot(
        slot_name="equipment_type",
        value="观察级深海机器人 75HP",
        value_type="string",
        status="valid",
        source="auto",
    )
    slots["equipment_family"] = Slot(
        slot_name="equipment_family",
        value="观察级深海机器人",
        value_type="string",
        status="valid",
        source="auto",
    )
    slots["equipment_class"] = Slot(
        slot_name="equipment_class",
        value="observation_rov",
        value_type="string",
        status="valid",
        source="auto",
    )

    store.commit_transaction(slots, ["未识别的额外备注"], request_id="req_snap_1")
    # Bump water_depth version once more to verify per-slot version > 1 round-trip.
    slots_v2 = store.clone_slots()
    slots_v2["water_depth"].validation_error = "Updated validation error"
    store.commit_transaction(slots_v2, ["未识别的额外备注"], request_id="req_snap_2")

    violation = Violation(
        constraint_id="C_DEPTH_01",
        constraint_name="水深软告警",
        message="接近推荐水深边界",
        severity="soft",
        related_fields=["water_depth"],
        check_type="depth_warning",
        observed_value=300.0,
        threshold=500.0,
    )
    store.validation_result = ValidationResult(
        overall_status="blocked_soft",
        validated_at="2026-06-01T09:00:00",
        task_version=store.version,
        validation_version=3,
        validation_fingerprint="fp-abc-123",
        state_snapshot={"water_depth": 300.0},
        violations=[violation],
        purpose="preview",
    )
    store.validation_acknowledgements = [
        ValidationAcknowledgement(
            constraint_id="C_DEPTH_01",
            acknowledged_at="2026-06-01T09:01:00",
            task_version=store.version,
            validation_version=3,
            validation_fingerprint="fp-abc-123",
            status_ref="OBSROV-75-001",
            state_version=2,
            field="water_depth",
            value=300.0,
        )
    ]

    exported = store.export_snapshot()
    assert exported["snapshot_schema_version"] == SLOT_SNAPSHOT_SCHEMA_VERSION == 2
    assert exported["store_version"] == store.version

    restored = SlotStore.from_snapshot(exported, kb=make_kb())

    assert restored.version == store.version
    assert restored.unresolved == ["未识别的额外备注"]

    restored_wd = restored.slots["water_depth"]
    orig_wd = store.slots["water_depth"]
    assert restored_wd.value == 300.0
    assert restored_wd.raw_value == "很深很深"
    assert restored_wd.candidate_value == "abc"
    assert restored_wd.validation_error == "Updated validation error"
    assert restored_wd.version == orig_wd.version
    assert restored_wd.status == "conflict"
    assert restored_wd.confidence == pytest.approx(0.72)

    assert restored.slots["oilfield_coordinates"].value == {"lat": 20.5, "lon": 115.25}
    assert restored.slots["start_time"].value == "2026-06-01T10:00:00"
    assert restored.slots["payload"].value == ["高清水下摄像机"]

    assert isinstance(restored.validation_result, ValidationResult)
    assert restored.validation_result.overall_status == "blocked_soft"
    assert restored.validation_result.validation_fingerprint == "fp-abc-123"
    assert len(restored.validation_result.violations) == 1
    assert restored.validation_result.violations[0].constraint_id == "C_DEPTH_01"

    assert len(restored.validation_acknowledgements) == 1
    ack = restored.validation_acknowledgements[0]
    assert isinstance(ack, ValidationAcknowledgement)
    assert ack.constraint_id == "C_DEPTH_01"
    assert ack.status_ref == "OBSROV-75-001"
    assert ack.value == 300.0

    # Mutating original exported dict does not leak into restored store
    exported["unresolved"].append("mutated")
    exported["slots"]["payload"]["value"].append("mutated")
    assert restored.unresolved == ["未识别的额外备注"]
    assert restored.slots["payload"].value == ["高清水下摄像机"]

    assert restored.export_snapshot() == store.export_snapshot()


# ---------------------------------------------------------------------------
# Schema v1 -> v2 migration compatibility
# ---------------------------------------------------------------------------


def test_restore_snapshot_v1_migration_legacy_types_and_equipment_spec(make_kb) -> None:
    """Restores legacy V1 snapshot (no schema version, legacy value_types, equipment_specification)."""
    kb = make_kb()
    v1_snapshot = {
        # No snapshot_schema_version => V1
        "store_version": 4,
        "slots": {
            "task_type": {
                "slot_name": "task_type",
                "value": "管缆巡检",
                "value_type": "tasktype",
                "status": "valid",
                "source": "user_input",
                "version": 1,
            },
            "task_type_key": {
                "slot_name": "task_type_key",
                "value": "pipeline_inspection",
                "value_type": "raw",
                "status": "valid",
                "source": "user_input",
                "version": 1,
            },
            "water_depth": {
                "slot_name": "water_depth",
                "value": 250.0,
                "value_type": "auto",
                "status": "valid",
                "version": 2,
            },
            "equipment_specification": {
                "slot_name": "equipment_specification",
                "value": {
                    "type": "power_hp",
                    "value": 75,
                    "unit": "hp",
                    "display_value": "75HP",
                    "variant_id": "observation_rov_75hp",
                },
                "value_type": "object",
                "status": "valid",
                "version": 1,
            },
        },
        "unresolved": ["legacy_item"],
        "validation_result": {
            "overall_status": "valid",
            "validated_at": "2026-06-01T08:00:00",
            "task_version": 4,
            "validation_version": 1,
            "validation_fingerprint": "fp-v1",
            "state_snapshot": {"water_depth": 250.0},
            "violations": [],
        },
        "validation_acknowledgements": [],
    }

    store = SlotStore(kb=kb)
    store.restore_snapshot(v1_snapshot)

    assert store.version == 4
    assert store.unresolved == ["legacy_item"]
    assert store.slots["task_type"].value_type == "string"
    assert store.slots["task_type_key"].value_type == "string"
    assert store.slots["water_depth"].value_type == "number"
    assert "equipment_specification" not in store.slots
    assert store.slots["equipment_type"].status == "valid"
    assert store.slots["equipment_type"].value == "观察级深海机器人 75HP"
    assert store.slots["equipment_type"].source == "snapshot_migration"
    # Ancestors materialized from validated equipment_type
    assert store.slots["equipment_class"].status == "valid"
    assert store.slots["equipment_class"].value == "observation_rov"
    assert store.slots["equipment_family"].status == "valid"
    assert store.slots["equipment_family"].value == "观察级深海机器人"
    assert store.validation_result.validation_fingerprint == "fp-v1"

    re_exported = store.export_snapshot()
    assert re_exported["snapshot_schema_version"] == 2


def test_restore_snapshot_v1_unknown_equipment_type_downgrades_to_missing(make_kb) -> None:
    """V1 snapshot with retired equipment_type resets equipment_type while preserving family."""
    kb = make_kb()
    v1_snapshot = {
        "store_version": 2,
        "slots": {
            "equipment_family": {
                "slot_name": "equipment_family",
                "value": "观察级深海机器人",
                "value_type": "string",
                "status": "valid",
                "version": 1,
            },
            "equipment_type": {
                "slot_name": "equipment_type",
                "value": "已下线不存在的型号",
                "value_type": "string",
                "status": "valid",
                "version": 1,
            },
        },
        "unresolved": [],
    }

    store = SlotStore.from_snapshot(v1_snapshot, kb=kb)
    assert store.slots["equipment_type"].status == "missing"
    assert store.slots["equipment_type"].value is None
    assert store.slots["equipment_type"].source == "snapshot_migration"
    assert store.slots["equipment_family"].status == "valid"
    assert store.slots["equipment_family"].value == "观察级深海机器人"
    assert store.slots["equipment_class"].status == "valid"
    assert store.slots["equipment_class"].value == "observation_rov"


def test_restore_snapshot_materializes_ancestors_and_normalizes_unit_alias(make_kb) -> None:
    """Restoring equipment_unit_id alias canonicalizes unit_id and backfills missing ancestors."""
    kb = make_kb()
    snapshot = {
        "snapshot_schema_version": 2,
        "store_version": 1,
        "slots": {
            "equipment_unit_id": {
                "slot_name": "equipment_unit_id",
                "value": "OBSROV-1号机",
                "value_type": "string",
                "status": "valid",
                "version": 1,
            },
        },
        "unresolved": [],
    }

    store = SlotStore.from_snapshot(snapshot, kb=kb)
    unit_slot = store.slots["equipment_unit_id"]
    assert unit_slot.value == "OBSROV-75-001"
    assert unit_slot.raw_value == "OBSROV-1号机"
    assert unit_slot.source == "snapshot_migration"
    assert store.slots["equipment_class"].value == "observation_rov"
    assert store.slots["equipment_family"].value == "观察级深海机器人"
    assert store.slots["equipment_type"].value == "观察级深海机器人 75HP"


# ---------------------------------------------------------------------------
# Fail-closed SnapshotValidationError on malformed snapshots
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_snapshot", "match"),
    [
        (None, "Snapshot must be a dictionary"),
        (["not", "a", "dict"], "Snapshot must be a dictionary"),
        ("bad", "Snapshot must be a dictionary"),
        ({"snapshot_schema_version": 1, "slots": {}}, "Unsupported snapshot_schema_version"),
        ({"snapshot_schema_version": 99, "slots": {}}, "Unsupported snapshot_schema_version"),
        ({"snapshot_schema_version": True, "slots": {}}, "Unsupported snapshot_schema_version"),
        ({"snapshot_schema_version": "2", "slots": {}}, "Unsupported snapshot_schema_version"),
        ({"snapshot_schema_version": 2, "store_version": -1, "slots": {}}, "store_version"),
        ({"snapshot_schema_version": 2, "store_version": True, "slots": {}}, "store_version"),
        ({"snapshot_schema_version": 2, "store_version": "1", "slots": {}}, "store_version"),
        ({"snapshot_schema_version": 2, "slots": None}, "slots must be a dictionary"),
        ({"snapshot_schema_version": 2, "slots": []}, "slots must be a dictionary"),
        (
            {"snapshot_schema_version": 2, "slots": {}, "unresolved": "not-a-list"},
            "unresolved must be a list",
        ),
        (
            {"snapshot_schema_version": 2, "slots": {}, "validation": ["bad"]},
            "validation must be a dictionary or None",
        ),
        (
            {"snapshot_schema_version": 2, "slots": {}, "validation_acknowledgements": "bad"},
            "validation_acknowledgements must be a list",
        ),
        (
            {"snapshot_schema_version": 2, "slots": {}, "validation_acknowledgements": ["bad"]},
            "must be a dictionary",
        ),
    ],
)
def test_restore_snapshot_rejects_malformed_envelopes(
    make_kb,
    bad_snapshot: Any,
    match: str,
) -> None:
    """Malformed top-level snapshot envelopes fail closed with SnapshotValidationError."""
    store = SlotStore(kb=make_kb())
    with pytest.raises(SnapshotValidationError, match=match):
        store.restore_snapshot(bad_snapshot)


@pytest.mark.parametrize(
    ("slot_payload", "match"),
    [
        ("not-a-dict", "must be a dict or Slot"),
        (
            {"slot_name": "other_name", "status": "missing", "value_type": "string"},
            "does not match slot_name",
        ),
        (
            {"status": "bogus_status", "value_type": "string"},
            "Invalid status",
        ),
        (
            {"status": "missing", "value_type": "unknown_type"},
            "Invalid value_type",
        ),
        (
            {"status": "missing", "value_type": 123},
            "Invalid value_type",
        ),
        (
            {"status": "missing", "value_type": "string", "version": -1},
            "Invalid slot version",
        ),
        (
            {"status": "missing", "value_type": "string", "version": True},
            "Invalid slot version",
        ),
        (
            {"status": "missing", "value_type": "string", "version": "1"},
            "Invalid slot version",
        ),
        (
            {"status": "missing", "value_type": "string", "confidence": 1.5},
            "Invalid confidence",
        ),
        (
            {"status": "missing", "value_type": "string", "confidence": -0.1},
            "Invalid confidence",
        ),
        (
            {"status": "missing", "value_type": "string", "confidence": True},
            "Invalid confidence",
        ),
        (
            {"status": "missing", "value_type": "string", "updated_at": "not-an-iso-ts"},
            "Invalid ISO-8601 updated_at",
        ),
        (
            {"status": "valid", "value": None, "value_type": "string"},
            "cannot have null value",
        ),
        (
            {"status": "valid", "value": 123, "value_type": "string"},
            "not a valid string",
        ),
        (
            {"status": "valid", "value": True, "value_type": "number"},
            "not a valid finite number",
        ),
        (
            {"status": "valid", "value": float("nan"), "value_type": "number"},
            "not a valid finite number",
        ),
        (
            {"status": "valid", "value": "true", "value_type": "boolean"},
            "not a valid boolean",
        ),
        (
            {"status": "valid", "value": "not-list", "value_type": "list"},
            "not a valid list",
        ),
        (
            {"status": "valid", "value": {"lat": 95.0, "lon": 115.0}, "value_type": "coord"},
            "coord 'lat'",
        ),
        (
            {"status": "valid", "value": {"lat": 20.0, "lon": 200.0}, "value_type": "coord"},
            "coord 'lon'",
        ),
        (
            {"status": "valid", "value": {"lat": 20.0}, "value_type": "coord"},
            "missing required 'lat' or 'lon'",
        ),
        (
            {"status": "valid", "value": "2026-99-99T00:00:00", "value_type": "datetime"},
            "not a valid ISO-8601 timestamp",
        ),
    ],
)
def test_restore_snapshot_rejects_malformed_slot_entries(
    make_kb,
    slot_payload: Any,
    match: str,
) -> None:
    """Invalid slot status, value_type, version, confidence, or value compatibility fails closed."""
    store = SlotStore(kb=make_kb())
    snap = {
        "snapshot_schema_version": 2,
        "store_version": 1,
        "slots": {"water_depth": slot_payload},
        "unresolved": [],
    }
    with pytest.raises(SnapshotValidationError, match=match):
        store.restore_snapshot(snap)


def test_restore_snapshot_rejects_bad_robot_lineage_and_preserves_existing_state(make_kb) -> None:
    """Bad lineage in v2 snapshot raises SnapshotValidationError and leaves existing store untouched."""
    kb = make_kb()
    store = SlotStore(kb=kb)
    initial_slots = store.clone_slots()
    initial_slots["water_depth"] = Slot("water_depth", value=120.0, value_type="number", status="valid")
    store.commit_transaction(initial_slots, ["keep_me"], request_id="req_init")
    before_export = copy.deepcopy(store.export_snapshot())

    # Mismatched family vs equipment_type in v2 must fail closed
    bad_lineage_snapshot = {
        "snapshot_schema_version": 2,
        "store_version": 5,
        "slots": {
            "equipment_family": {
                "slot_name": "equipment_family",
                "value": "履带式海底重载作业机器人",
                "value_type": "string",
                "status": "valid",
                "version": 1,
            },
            "equipment_type": {
                "slot_name": "equipment_type",
                "value": "观察级深海机器人 75HP",
                "value_type": "string",
                "status": "valid",
                "version": 1,
            },
        },
        "unresolved": ["should_not_commit"],
    }

    with pytest.raises(SnapshotValidationError, match="Invalid robot selection"):
        store.restore_snapshot(bad_lineage_snapshot)

    assert store.export_snapshot() == before_export


def test_restore_snapshot_rejects_missing_static_validator_on_kb(make_kb) -> None:
    """If kb lacks validate_robot_selection_from_task_state, robot lineage restore fails closed."""
    class _BrokenKB:
        pass

    store = SlotStore(kb=_BrokenKB())
    snapshot = {
        "snapshot_schema_version": 2,
        "store_version": 1,
        "slots": {
            "equipment_class": {
                "slot_name": "equipment_class",
                "value": "observation_rov",
                "value_type": "string",
                "status": "valid",
                "version": 1,
            },
        },
        "unresolved": [],
    }
    with pytest.raises(SnapshotValidationError, match="STATIC_ROBOT_VALIDATOR_UNAVAILABLE"):
        store.restore_snapshot(snapshot)


def test_codec_rejects_non_dict_slots_mapping_and_legacy_spec_errors(make_kb) -> None:
    """Legacy equipment_specification missing/unknown/conflicting variant_id raises SnapshotValidationError."""
    kb = make_kb()
    codec = SlotSnapshotCodec(SlotStore(kb=kb))

    bad_missing_vid = {
        "store_version": 1,
        "slots": {
            "equipment_specification": {
                "slot_name": "equipment_specification",
                "value": None,
                "candidate_value": None,
                "value_type": "object",
                "status": "missing",
            }
        },
    }
    with pytest.raises(SnapshotValidationError, match="missing valid variant_id"):
        codec.restore_snapshot(bad_missing_vid)

    bad_unknown_vid = {
        "store_version": 1,
        "slots": {
            "equipment_type": {"slot_name": "equipment_type", "value": None, "value_type": "string", "status": "missing"},
            "equipment_specification": {
                "slot_name": "equipment_specification",
                "value": {
                    "type": "power_hp",
                    "value": 999,
                    "unit": "hp",
                    "display_value": "999HP",
                    "variant_id": "nonexistent_variant",
                },
                "value_type": "object",
                "status": "valid",
            },
        },
    }
    with pytest.raises(SnapshotValidationError, match="not found in robot fleet"):
        codec.restore_snapshot(bad_unknown_vid)

    bad_conflict_family = {
        "store_version": 1,
        "slots": {
            "equipment_family": {
                "slot_name": "equipment_family",
                "value": "履带式海底重载作业机器人",
                "value_type": "string",
                "status": "valid",
            },
            "equipment_specification": {
                "slot_name": "equipment_specification",
                "value": {
                    "type": "power_hp",
                    "value": 75,
                    "unit": "hp",
                    "display_value": "75HP",
                    "variant_id": "observation_rov_75hp",
                },
                "value_type": "object",
                "status": "valid",
            },
        },
    }
    with pytest.raises(SnapshotValidationError, match="conflicts with equipment_class or equipment_family"):
        codec.restore_snapshot(bad_conflict_family)
