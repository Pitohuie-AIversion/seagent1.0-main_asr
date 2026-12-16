"""
history_manager.py — 对话历史快照的保存与加载
"""

import copy
import fcntl
from heapq import nsmallest
import json
import logging
import os
import tempfile
from uuid import uuid4
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .result_paths import get_history_dir
from .trial_evidence import atomic_bytes


logger = logging.getLogger(__name__)
SNAPSHOT_VERSION = 2


def _ensure_dir() -> Path:
    """确保 history 目录存在并返回。"""
    return get_history_dir(create=True)


def _safe_filename_component(value: str, field_name: str) -> str:
    """校验用于文件名的外部标识，禁止绝对路径和目录穿越。"""
    text = str(value or "").strip()
    if not text or text in {".", ".."} or Path(text).name != text:
        raise ValueError(f"Invalid {field_name} for history filename")
    return text


def _resolve_history_file(history_id: str) -> Path:
    """把历史 ID 安全解析到 history 目录内。"""
    safe_id = _safe_filename_component(history_id, "history_id")
    if Path(safe_id).suffix.lower() != ".json":
        raise ValueError("history_id must reference a .json file")

    history_dir = get_history_dir(create=False).resolve()
    filepath = (history_dir / safe_id).resolve()
    if filepath.parent != history_dir:
        raise ValueError("history_id escapes history directory")
    return filepath


def _serialize_slot_store(slot_store: Any) -> Dict[str, Any]:
    """兼容新版 SlotStore、旧版 LHL SlotStore 及已导出的字典快照。"""
    if slot_store is None:
        return {}
    if isinstance(slot_store, dict):
        return copy.deepcopy(slot_store)

    exporter = getattr(slot_store, "export_snapshot", None)
    if callable(exporter):
        snapshot = exporter()
        if not isinstance(snapshot, dict):
            raise TypeError("SlotStore.export_snapshot() must return a dictionary")
        return snapshot

    slots = getattr(slot_store, "slots", None)
    unresolved = getattr(slot_store, "unresolved", None)
    version = getattr(slot_store, "version", None)
    if not isinstance(slots, dict) or not isinstance(unresolved, list):
        raise TypeError("slot_store must be a snapshot dictionary or SlotStore-like object")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise TypeError("slot_store.version must be a non-negative integer")

    serialized_slots: Dict[str, Any] = {}
    for key, slot in slots.items():
        serializer = getattr(slot, "to_dict", None)
        if not isinstance(key, str) or not callable(serializer):
            raise TypeError("slot_store contains an invalid slot entry")
        serialized_slots[key] = serializer()

    return {
        "store_version": version,
        "slots": serialized_slots,
        "unresolved": copy.deepcopy(unresolved),
    }


def save_conversation(
    session_id: str,
    conversation_history: List[Dict[str, str]],
    task_state: Dict[str, Any],
    built_json: Dict[str, Any],
    mode: str,
    phase: str,
    intent_id: Optional[str] = None,
    slot_store: Any = None,
    dialogue_mode: Optional[str] = None,
    last_mode_transition: Optional[Dict[str, Any]] = None,
    mode_transition_history: Optional[List[Dict[str, Any]]] = None,
    control_state: Optional[str] = None,
    last_control_request: Optional[Dict[str, Any]] = None,
    history_branch: Optional[str] = None,
    *,
    history_revision: int = 0,
    recovery_dir: Optional[Path] = None,
) -> str:
    """保存 v2 对话快照，并返回不含路径的文件名。"""
    history_dir = recovery_dir if recovery_dir is not None else _ensure_dir()
    if recovery_dir is not None:
        history_dir.mkdir(parents=True, mode=0o700, exist_ok=True)

    if intent_id:
        safe_intent_id = _safe_filename_component(intent_id, "intent_id")
        suffix = "_" + _safe_filename_component(history_branch, "history_branch") if history_branch else ""
        filename = f"history_{safe_intent_id}{suffix}.json"
    else:
        safe_session_id = _safe_filename_component(session_id, "session_id")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{safe_session_id}_{timestamp}.json"

    filepath = history_dir / filename
    snapshot = {
        "snapshot_version": SNAPSHOT_VERSION,
        "history_revision": history_revision,
        "session_id": session_id,
        "saved_at": datetime.now().isoformat(),
        "conversation_history": conversation_history,
        "slot_store": _serialize_slot_store(slot_store),
        "task_state": task_state,
        "built_json": built_json,
        "mode": mode,
        "phase": phase,
        "dialogue_mode": dialogue_mode or "task_collection",
        "last_mode_transition": last_mode_transition,
        "mode_transition_history": mode_transition_history or [],
        "control_state": control_state or "idle",
        "last_control_request": last_control_request,
        "task_id": built_json.get("task_id") or task_state.get("task_id") or "unknown",
        "task_type": task_state.get("task_type_key", "unknown"),
        "intent_id": intent_id,
    }
    # Writers serialize on a stable lock file. Readers see a complete snapshot
    # through atomic replacement, including when reading older history files.
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    lock_fd = os.open(history_dir / ".history_manager.lock", flags, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if recovery_dir is not None else 0))
        if filepath.is_symlink():
            raise ValueError("Refusing to overwrite a symbolic-link history file")

        if recovery_dir is not None and filepath.exists():
            current = json.loads(filepath.read_text(encoding="utf-8"))
            if current.get("session_id") != session_id:
                raise ValueError("Refusing to replace another session's history")
            if current.get("history_revision", 0) >= history_revision:
                return filename

        with tempfile.TemporaryDirectory(prefix=".history-write-", dir=history_dir) as tmp_dir:
            tmp_filepath = Path(tmp_dir) / filename
            with tmp_filepath.open("x", encoding="utf-8") as file:
                json.dump(snapshot, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
            tmp_filepath.replace(filepath)
            directory_fd = os.open(history_dir, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        os.close(lock_fd)
    return filename


def stage_history(directory, values):
    """Save an immutable retry snapshot outside the failed history directory."""
    data = dict(values, slot_store=_serialize_slot_store(values["slot_store"]))
    pending = Path(directory) / "history_pending" / (uuid4().hex + ".json")
    atomic_bytes(pending, json.dumps(data, ensure_ascii=False).encode())


# Process-local scan positions only. The immutable retry files remain authoritative.
_history_cursors: dict[Path, str] = {}


def recover_history(directory, limit=20):
    directory = Path(directory)
    target = directory / "runtime" / "result" / "history"
    pending = directory / "history_pending"
    cursor = _history_cursors.get(pending, "")
    batch = nsmallest(limit, pending.glob("*.json"), key=lambda path: (path.name <= cursor, path.name))
    if len(batch) == limit and batch:
        _history_cursors[pending] = batch[-1].name
    else:
        _history_cursors.pop(pending, None)
    for path in batch:
        try:
            values = json.loads(path.read_bytes())
            if not isinstance(values, dict) or not values.get("intent_id") or not values.get("history_revision"):
                raise ValueError("Invalid history retry")
            save_conversation(**values, recovery_dir=target)
            path.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
        except (OSError, TypeError, ValueError, AttributeError):
            logger.warning("Could not restore pending conversation %s", path.name)


def list_history() -> List[Dict[str, Any]]:
    """返回按保存时间倒序排列的历史记录摘要。"""
    history_dir = get_history_dir(create=False)
    if not history_dir.exists():
        return []

    records = []
    for filepath in history_dir.glob("*.json"):
        if filepath.name.startswith("."):
            continue
        try:
            with open(filepath, "r", encoding="utf-8") as file:
                data = json.load(file)
            if not isinstance(data, dict):
                continue
            saved_at = data.get("saved_at", "")
            # 必须包含 conversation_history 或有效 saved_at 结构，排除非历史快照文件（如 session_head/rev 等）
            if not saved_at or not isinstance(data.get("conversation_history"), list):
                continue
            records.append(
                {
                    "id": filepath.name,
                    "saved_at": saved_at,
                    "task_id": data.get("task_id", "unknown"),
                    "task_type": data.get("task_type", "unknown"),
                    "session_id": data.get("session_id", ""),
                    "last_question": next((str(message.get("content", ""))[:48]
                                           for message in reversed(data["conversation_history"])
                                           if isinstance(message, dict) and message.get("role") == "user"), ""),
                }
            )
        except (OSError, json.JSONDecodeError, TypeError, AttributeError) as exc:
            logger.warning("Skipping invalid history file %s: %s", filepath, exc)

    records.sort(key=lambda item: item["saved_at"], reverse=True)
    return records


def load_history(history_id: str) -> Optional[Dict[str, Any]]:
    """根据安全文件名加载完整快照；不存在时返回 None。"""
    filepath = _resolve_history_file(history_id)
    if not filepath.exists() or not filepath.is_file():
        return None
    with open(filepath, "r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("History snapshot must be a JSON object")
    return data
