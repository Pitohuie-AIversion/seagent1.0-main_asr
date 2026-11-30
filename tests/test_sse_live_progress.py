"""Exercise SSE progress without allowing HTTP lifetime to own a transaction."""

import json
import threading

import pytest
from flask import Flask, current_app, has_request_context, jsonify

import src.web.chat_stream as streaming


@pytest.fixture
def app(monkeypatch):
    application = Flask(__name__)
    application.config["TESTING"] = True
    monkeypatch.setattr(streaming, "_STREAM_WORKERS", threading.BoundedSemaphore(8))
    return application


def _start(app, process_turn):
    return streaming.start_chat_stream(
        process_turn, app=app, session_id="live-session", request_id="live-request",
    )


def _result(reply="已校验回复"):
    return {"code": 200, "reply": reply, "ui_state": {}, "request_id": "live-request"}


def _events(text):
    parsed = []
    for block in text.split("\n\n"):
        lines = block.splitlines()
        if len(lines) >= 2 and lines[0].startswith("event: ") and lines[1].startswith("data: "):
            raw = lines[1][6:]
            parsed.append((lines[0][7:], raw if raw == "[DONE]" else json.loads(raw)))
    return parsed


def test_ping_and_real_step_arrive_before_transaction_completes(app):
    release = threading.Event()
    entered = threading.Event()

    def process_turn(step_sink):
        assert current_app._get_current_object() is app
        assert not has_request_context()
        step_sink("step", {"step": "slot_filling", "message": "正在提取"})
        # The transport ignores state events until the transaction returns.
        step_sink("slot", {"key": "water_depth", "value": 300})
        entered.set()
        assert release.wait(5)
        return _result(), 200, [("slot", {"key": "water_depth", "value": 300})]

    @app.post("/stream")
    def route():
        return _start(app, process_turn)

    with app.test_client() as client:
        response = client.post("/stream", buffered=False)
        try:
            chunks = iter(response.response)
            first = next(chunks).decode()
            assert "event: ping" in first and '"status": "connected"' in first
            assert entered.wait(2)
            assert not release.is_set()
            queued = next(chunks).decode()
            assert "event: step" in queued and '"step": "queued"' in queued
            assert "请求已接收，正在等待处理。" in queued
            progress = next(chunks).decode()
            assert "event: step" in progress and "slot_filling" in progress
            assert "event: slot" not in first + queued + progress
            assert "event: delta" not in first + queued + progress
            assert "event: result" not in first + queued + progress
            release.set()
            tail = b"".join(chunks).decode()
            events = _events(tail)
            assert [name for name, _ in events].count("result") == 1
            assert [name for name, _ in events].count("end") == 1
            assert events[0] == ("slot", {"key": "water_depth", "value": 300})
            assert "".join(data["delta"] for name, data in events if name == "delta") == "已校验回复"
        finally:
            release.set()
            response.close()


def test_heartbeat_arrives_while_transaction_is_waiting(app, monkeypatch):
    monkeypatch.setattr(streaming, "_STREAM_HEARTBEAT_SECONDS", 0.01)
    release = threading.Event()

    def process_turn(step_sink):
        assert release.wait(5)
        return _result(), 200, []

    response = _start(app, process_turn)
    try:
        chunks = iter(response.response)
        assert "connected" in next(chunks)
        queued = next(chunks)
        assert '"step": "queued"' in queued
        assert "请求已接收，正在等待处理。" in queued
        heartbeat = next(chunks)
        assert "event: ping" in heartbeat and '"status": "processing"' in heartbeat
        assert not release.is_set()
        release.set()
        assert "event: result" in "".join(chunks)
    finally:
        release.set()
        response.close()


def test_disconnect_after_ping_preserves_transaction_and_releases_capacity(app, monkeypatch):
    capacity = threading.BoundedSemaphore(1)
    monkeypatch.setattr(streaming, "_STREAM_WORKERS", capacity)
    release = threading.Event()
    committed = threading.Event()
    session_lock = threading.Lock()
    effects = []

    def process_turn(step_sink):
        with session_lock:
            assert release.wait(5)
            effects.extend(["process", "save-before-dispatch", "dispatch", "save-after-dispatch"])
        committed.set()
        return _result(), 200, []

    response = _start(app, process_turn)
    try:
        assert "connected" in next(iter(response.response))
        response.close()
        assert not committed.is_set()
        release.set()
        assert committed.wait(2)
        assert capacity.acquire(timeout=2)
        capacity.release()
        assert effects == ["process", "save-before-dispatch", "dispatch", "save-after-dispatch"]
        assert session_lock.acquire(timeout=1)
        session_lock.release()
        recovery = _start(app, lambda sink: (_result(), 200, []))
        assert "event: result" in recovery.get_data(as_text=True)
        recovery.close()
    finally:
        release.set()
        response.close()


def test_full_progress_queue_and_disconnect_do_not_block_commit(app, monkeypatch):
    capacity = threading.BoundedSemaphore(1)
    monkeypatch.setattr(streaming, "_STREAM_WORKERS", capacity)
    all_progress_emitted = threading.Event()
    release = threading.Event()
    committed = threading.Event()

    def process_turn(step_sink):
        for index in range(1000):
            step_sink("step", {"step": "processing", "index": index})
        all_progress_emitted.set()
        assert release.wait(5)
        committed.set()
        return _result(), 200, []

    response = _start(app, process_turn)
    try:
        assert all_progress_emitted.wait(2)
        assert "connected" in next(iter(response.response))
        response.close()
        release.set()
        assert committed.wait(2)
        assert capacity.acquire(timeout=2)
        capacity.release()
    finally:
        release.set()
        response.close()


def test_capacity_rejection_is_503_and_recovers_after_workers_finish(app):
    release = threading.Event()
    calls = []

    def process_turn(step_sink):
        calls.append(True)
        assert release.wait(5)
        return _result(), 200, []

    @app.post("/stream")
    def route():
        try:
            return _start(app, process_turn)
        except streaming.StreamCapacityError:
            return jsonify({"code": 503, "error": "ServerBusy", "retryable": True}), 503

    responses = []
    client = app.test_client()
    try:
        for _ in range(8):
            response = client.post("/stream", buffered=False)
            assert response.status_code == 200
            responses.append(response)
        rejected = client.post("/stream", buffered=False)
        assert rejected.status_code == 503
        assert rejected.get_json() == {"code": 503, "error": "ServerBusy", "retryable": True}
        release.set()
        for response in responses:
            assert "event: result" in response.get_data(as_text=True)
        assert len(calls) == 8
        recovery = client.post("/stream", buffered=False)
        assert recovery.status_code == 200
        assert "event: result" in recovery.get_data(as_text=True)
        recovery.close()
        assert len(calls) == 9
    finally:
        release.set()
        for response in responses:
            response.close()


@pytest.mark.parametrize("unexpected", [False, True])
def test_worker_error_has_no_result_and_releases_capacity(app, monkeypatch, unexpected):
    monkeypatch.setattr(streaming, "_STREAM_WORKERS", threading.BoundedSemaphore(1))

    def process_turn(step_sink):
        step_sink("step", {"step": "guard_check"})
        if unexpected:
            raise RuntimeError("unexpected worker failure")
        return {"code": 409, "error": "SessionReset", "request_id": "live-request", "retryable": True}, 409, []

    response = _start(app, process_turn)
    events = _events(response.get_data(as_text=True))
    response.close()
    names = [name for name, _ in events]
    assert names[0] == "ping"
    assert names.count("error") == 1
    assert "result" not in names and "delta" not in names and "end" not in names
    error = next(data for name, data in events if name == "error")
    assert error["error"] == ("InternalServerError" if unexpected else "SessionReset")
    assert error["code"] == (500 if unexpected else 409)
    assert error["request_id"] == "live-request"
    recovery = _start(app, lambda sink: (_result(), 200, []))
    assert "event: result" in recovery.get_data(as_text=True)
    recovery.close()


@pytest.mark.parametrize('bad_value', [object(), '\ud800'])
def test_serialization_failure_never_streams_partial_success(app, bad_value):
    payload = _result()
    payload["unserializable"] = bad_value
    response = _start(app, lambda sink: (payload, 200, [("slot", {"key": "water_depth"})]))
    raw = response.get_data(as_text=True)
    response.close()
    assert "InternalServerError" in raw
    assert "event: error" in raw
    assert all(f"event: {kind}" not in raw for kind in ("slot", "delta", "result", "end"))


def test_thread_start_failure_releases_capacity(app, monkeypatch):
    monkeypatch.setattr(streaming, "_STREAM_WORKERS", threading.BoundedSemaphore(1))

    def fail_start(self):
        raise RuntimeError("cannot start worker")

    with monkeypatch.context() as patcher:
        patcher.setattr(threading.Thread, "start", fail_start)
        with pytest.raises(RuntimeError, match="cannot start worker"):
            _start(app, lambda sink: (_result(), 200, []))

    recovery = _start(app, lambda sink: (_result(), 200, []))
    assert "event: result" in recovery.get_data(as_text=True)
    recovery.close()


def test_english_stream_localizes_queued_and_pretranslates_reply(app, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    for mod in ("vllm", "vllm.SamplingParams", "transformers"):
        sys.modules.setdefault(mod, MagicMock())

    import src.web.routes.chat as chat_routes
    import src.web.state as web_state

    # 1. Queued SSE step uses English when lang="en"
    stream_resp = streaming.start_chat_stream(
        lambda sink: ({"code": 200, "reply": "All set.", "ui_state": {}, "request_id": "en-req"}, 200, []),
        app=app, session_id="en-session", request_id="en-req", lang="en",
    )
    raw = stream_resp.get_data(as_text=True)
    stream_resp.close()
    assert "Request received, waiting to process." in raw
    assert "请求已接收" not in raw

    # 2. _process_chat_request localizes step messages and pre-translates Chinese reply safely
    class FakeMgr:
        def __init__(self):
            self._session_lock = threading.RLock()
            self.phase = "collecting"
            self.mode = "normal"
            self.task_state = {"task_type_key": "pipeline_inspection"}
            self._last_built_json = {}
            self._last_missing = []
            self.task_id_preview = "PI-1"
            self._last_tool_traces = []
            self.llm = None
            self.mcp_bridge = None
            self.received_langs = []

        def process(self, msg, *, request_id=None, event_sink=None, lang="zh"):
            self.received_langs.append(lang)
            if event_sink:
                event_sink("step", {"step": "guard_check", "message": "正在审查请求合法性与全局门禁..."})
                event_sink("step", {"step": "intent_routed", "message": "意图已收敛为: task_collection", "dialogue_mode": "task_collection"})
                event_sink("step", {"step": "slot_filling", "message": "正在抽取并归一化作业参数..."})
                event_sink("step", {"step": "synthesizing", "message": "正在组织知识库检索反馈..."})
            return "收到，任务类型为管缆巡检。"

    translate_calls = []
    fake_llm = SimpleNamespace(
        chat=lambda *a, **kw: (translate_calls.append(1) or "Received, task type is Pipeline Inspection.")
    )
    mgr = FakeMgr()
    monkeypatch.setattr(web_state, "_sessions_manager", {"en-session": mgr})
    monkeypatch.setattr(web_state, "_shared_llm", fake_llm)
    monkeypatch.setattr(chat_routes, "_persist_and_dispatch_done_transition", lambda m, p: None)
    monkeypatch.setattr(chat_routes, "print_status", lambda m: None)
    monkeypatch.setattr(chat_routes, "build_frontend_ui_state", lambda m: {"phase": "collecting", "slots": []})
    monkeypatch.setattr(
        chat_routes,
        "_get_backend_symbol",
        lambda name, fallback: (
            (lambda m: {"phase": "collecting", "slots": []})
            if name == "build_frontend_ui_state"
            else ((lambda m, p: None) if name == "_persist_and_dispatch_done_transition" else fallback)
        ),
    )

    steps = []
    payload, status, _ = chat_routes._process_chat_request(
        mgr, "en-session", "req-en-1", "pipeline inspection",
        step_sink=lambda et, d: steps.append((et, d)),
        lang="en",
    )
    assert status == 200
    assert mgr.received_langs == ["en"]
    assert payload["reply"] == "Received, task type is Pipeline Inspection."
    assert "reply_original" not in payload
    step_msgs = [d["message"] for _, d in steps]
    assert "Reviewing request and safety gates..." in step_msgs
    assert "Intent routed: Task collection" in step_msgs
    assert "Extracting and normalizing task parameters..." in step_msgs
    assert "Retrieving knowledge base evidence..." in step_msgs
    assert "Preparing English response..." in step_msgs
    assert all(not any("\u4e00" <= ch <= "\u9fff" for ch in m) for m in step_msgs)

    # 2b. Native English reply from DialogueManager skips server-side fallback translation completely
    class NativeEnMgr(FakeMgr):
        def process(self, msg, *, request_id=None, event_sink=None, lang="zh"):
            self.received_langs.append(lang)
            assert lang == "en"
            return "Received. Your task type is confirmed as Pipeline Inspection."

    translate_calls.clear()
    native_mgr = NativeEnMgr()
    monkeypatch.setattr(web_state, "_sessions_manager", {"en-native": native_mgr})
    native_steps = []
    native_payload, native_status, _ = chat_routes._process_chat_request(
        native_mgr, "en-native", "req-en-native", "pipeline inspection",
        step_sink=lambda et, d: native_steps.append((et, d)),
        lang="en",
    )
    assert native_status == 200
    assert native_payload["reply"] == "Received. Your task type is confirmed as Pipeline Inspection."
    assert "reply_original" not in native_payload
    assert translate_calls == []
    assert all(d.get("step") != "translating" for _, d in native_steps)

    # 3. Server translation failure falls back cleanly to original Chinese reply without erroring
    def failing_llm(*a, **kw):
        raise RuntimeError("translate outage")

    monkeypatch.setattr(web_state, "_shared_llm", SimpleNamespace(chat=failing_llm))
    with web_state._translation_cache_lock:
        web_state._translation_cache.pop("English:收到，水深已设为 200 米。", None)

    class FailReplyMgr(FakeMgr):
        def process(self, msg, *, request_id=None, event_sink=None):
            return "收到，水深已设为 200 米。"

    fail_mgr = FailReplyMgr()
    monkeypatch.setattr(web_state, "_sessions_manager", {"en-session-fail": fail_mgr})
    payload2, status2, _ = chat_routes._process_chat_request(
        fail_mgr, "en-session-fail", "req-en-2", "depth 200m",
        lang="en",
    )
    assert status2 == 200
    assert payload2["reply"] == "收到，水深已设为 200 米。"
    assert "reply_original" not in payload2
