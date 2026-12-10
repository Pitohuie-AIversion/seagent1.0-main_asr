import os
from unittest.mock import MagicMock, patch

import web_backend
from src import hot_reload
from src.dialogue_manager import DialogueManager
from src.hot_reload import (
    check_changed_files,
    force_reload,
    get_reload_events,
    maybe_auto_reload,
    perform_reload,
)


def test_force_reload_success():
    """测试强制热重载能够成功执行并返回重载模块列表"""
    with patch("importlib.reload", side_effect=lambda m: m):
        res = force_reload()
        assert res["ok"] is True
        assert "src.prompts" in res["reloaded_modules"]
        assert "src.dialogue_manager" in res["reloaded_modules"]


def test_auto_reload_without_changes(tmp_path, monkeypatch):
    monkeypatch.delenv("DISABLE_HOT_RELOAD")
    monkeypatch.setattr(hot_reload, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(hot_reload, "SRC_DIR", tmp_path)
    monkeypatch.setattr(hot_reload, "_initialized", False)
    monkeypatch.setattr(hot_reload, "_file_mtimes", {})
    assert check_changed_files() == []
    assert maybe_auto_reload() is None


def test_automatic_reload_hooks_are_disabled_during_pytest(monkeypatch):
    scanner = MagicMock()
    reloader = MagicMock()
    monkeypatch.setattr(hot_reload, "check_changed_files", scanner)
    monkeypatch.setattr(web_backend.importlib, "reload", reloader)
    monkeypatch.setattr(web_backend, "_module_mtimes", {"src.dialogue_manager": 0})
    assert os.environ["DISABLE_HOT_RELOAD"] == "1"
    with web_backend.app.test_client() as client:
        client.get("/api/dev/reload-events")
    scanner.assert_not_called()
    reloader.assert_not_called()


def test_session_state_migration_during_reload(monkeypatch):
    """测试热重载期间已有的会话状态能够被无缝迁移保留"""
    # 构造 mock llm 和 kb
    mock_llm = MagicMock()
    mock_kb = MagicMock()
    
    # 设置 web_backend 中的全局共享对象
    monkeypatch.setattr(web_backend, "_shared_llm", mock_llm)
    monkeypatch.setattr(web_backend, "_shared_kb", mock_kb)
    
    sid = "test-session-hot-reload-001"
    mgr = DialogueManager(mock_llm, mock_kb, session_id=sid)
    mgr.mode = "emergency"
    mgr.conversation_history = [{"role": "user", "content": "hello"}]
    
    with web_backend._sessions_lock:
        web_backend._sessions_manager[sid] = mgr

    # 执行热重载
    with patch("importlib.reload", side_effect=lambda m: m):
        success, msg, _ = perform_reload()
    assert success is True

    # 验证 session 中的 manager 仍然保留了之前的状态
    with web_backend._sessions_lock:
        migrated_mgr = web_backend._sessions_manager.get(sid)
        assert migrated_mgr is not None
        assert migrated_mgr.session_id == sid
        assert migrated_mgr.mode == "emergency"
        assert len(migrated_mgr.conversation_history) == 1
        assert migrated_mgr.conversation_history[0]["content"] == "hello"

    # 清理
    with web_backend._sessions_lock:
        web_backend._sessions_manager.pop(sid, None)


def test_api_dev_reload_endpoint():
    """测试 /api/dev/reload 接口返回正确 JSON"""
    with patch("importlib.reload", side_effect=lambda m: m):
        with web_backend.app.test_client() as client:
            resp = client.get("/api/dev/reload")
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["ok"] is True
            assert "src.dialogue_manager" in data["reloaded_modules"]


def test_perform_reload_records_frontend_event():
    before_events = get_reload_events()
    before_id = before_events[-1]["event_id"] if before_events else 0

    with patch("importlib.reload", side_effect=lambda m: m):
        success, msg, reloaded = perform_reload(changed_files=["/tmp/state.yaml"])

    assert success is True
    events = get_reload_events(after_event_id=before_id)
    assert len(events) == 1
    event = events[0]
    assert event["ok"] is True
    assert event["message"] == msg
    assert event["changed_files"] == ["state.yaml"]
    assert event["reloaded_modules_count"] == len(reloaded)


def test_api_dev_reload_events_endpoint_returns_new_events():
    before_events = get_reload_events()
    before_id = before_events[-1]["event_id"] if before_events else 0

    with patch("importlib.reload", side_effect=lambda m: m):
        perform_reload(changed_files=["/tmp/config/state.yaml"])

    with web_backend.app.test_client() as client:
        resp = client.get(f"/api/dev/reload-events?after={before_id}")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert data["events"]
        assert data["events"][-1]["changed_files"] == ["state.yaml"]
