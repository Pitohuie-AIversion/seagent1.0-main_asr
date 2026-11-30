"""
src/web/routes_chat.py - 核心对话流、SSE 打字机事件推流、会话重置与状态查询路由
"""

import inspect
import json
import logging
import uuid
from typing import Any
from flask import Blueprint, current_app, jsonify, request
import src.web.state as state
from src.web.chat_request_cache import ChatRequestCache, RequestIdConflict, RequestReplayUnavailable
from src.web.chat_stream import StreamCapacityError, start_chat_stream
from src.exceptions import (
    ContextBudgetError,
    IdReservationError,
    IntentIdConflict,
    TaskPersistenceError,
    TaskRollbackError,
)
from src.session.history_manager import save_conversation
from src.dispatch.task_dispatch import dispatch_completed_task, save_dispatch_history
from src.slots.slot_store import SlotVersionConflict
from src.handlers.command_predicates import is_final_publish_confirmation
from src.session.ui_state_builder import build_frontend_ui_state, confirmation_conflict
from src.web.routes.translate import _CJK_RE, _is_dirty_translation, _translate_text_internal
from src.web.state import (
    _require_api_token,
    get_mcp_bridge,
    get_or_create_manager,
    print_status,
)

logger = logging.getLogger(__name__)

chat_bp = Blueprint("chat", __name__)


def _get_backend_symbol(name: str, fallback: Any) -> Any:
    return state.get_service_symbol(name, fallback)


def _request_error(error: str, message: str, request_id: str | None = None):
    payload = {
        "ok": False,
        "code": 400,
        "error": error,
        "msg": message,
        "retryable": False,
    }
    if request_id is not None:
        payload["request_id"] = request_id
    return jsonify(payload), 400


_STEP_MSG_EN = {
    "请求已接收，正在等待处理。": "Request received, waiting to process.",
    "正在审查请求合法性与全局门禁...": "Reviewing request and safety gates...",
    "正在分析指令意图与调度模式...": "Analyzing request intent and routing mode...",
    "正在抽取并归一化作业参数...": "Extracting and normalizing task parameters...",
    "正在组织知识库检索反馈...": "Retrieving knowledge base evidence...",
    "正在组织紧急干预响应...": "Preparing emergency intervention response...",
    "正在组织待确认反馈...": "Preparing pending confirmation prompt...",
    "正在生成已发布归档提示...": "Preparing archived task notice...",
    "正在生成复合任务提示...": "Preparing compound request notice...",
    "正在组织任务反馈与状态卡片...": "Preparing task response and status card...",
    "正在生成处理结果...": "Generating response...",
    "正在生成发布结果...": "Preparing publication result...",
    "正在更新槽位状态...": "Updating task parameter state...",
    "正在生成约束审查反馈...": "Generating constraint review feedback...",
}

_STEP_BY_CODE_EN = {
    "queued": "Request received, waiting to process.",
    "guard_check": "Reviewing request and safety gates...",
    "intent_routing": "Analyzing request intent and routing mode...",
    "slot_filling": "Extracting and normalizing task parameters...",
    "translating": "Preparing English response...",
    "synthesizing": "Preparing response...",
}


def _normalize_chat_lang(raw_lang: Any) -> str:
    return "en" if isinstance(raw_lang, str) and raw_lang.strip().lower().startswith("en") else "zh"


def _localize_step_payload(payload: dict, lang: str) -> dict:
    if lang != "en" or not isinstance(payload, dict):
        return payload
    localized = dict(payload)
    step_code = str(localized.get("step") or "")
    msg = str(localized.get("message") or "")
    if step_code == "intent_routed":
        mode = localized.get("dialogue_mode") or msg.split(":", 1)[-1].strip()
        mode_labels = {
            "task_collection": "Task collection",
            "knowledge_qa": "Knowledge Q&A",
            "emergency_intervention": "Emergency intervention",
            "general_chat": "General conversation",
        }
        localized["message"] = f"Intent routed: {mode_labels.get(mode, mode)}" if mode else "Intent routing completed"
        return localized
    if msg in _STEP_MSG_EN:
        localized["message"] = _STEP_MSG_EN[msg]
    elif step_code in _STEP_BY_CODE_EN:
        localized["message"] = _STEP_BY_CODE_EN[step_code]
    elif _CJK_RE.search(msg):
        localized["message"] = "Processing request..."
    return localized


def _request_lang(data: dict | None = None) -> str:
    if isinstance(data, dict) and data.get("lang"):
        return _normalize_chat_lang(data.get("lang"))
    arg_lang = request.args.get("lang")
    if arg_lang:
        return _normalize_chat_lang(arg_lang)
    accept_lang = request.headers.get("Accept-Language", "")
    if accept_lang.strip().lower().startswith("en"):
        return "en"
    return "zh"


def _localize_history_for_client(history: list | None, lang: str) -> list:
    if not isinstance(history, list):
        return []
    if lang != "en" or state._shared_llm is None:
        return history
    localized = []
    for item in history:
        if not isinstance(item, dict):
            localized.append(item)
            continue
        role = item.get("role")
        content = item.get("content")
        if role in ("assistant", "bot") and isinstance(content, str) and _CJK_RE.search(content):
            try:
                translated = _translate_text_internal(content, "English")
                if isinstance(translated, str) and translated and translated != content and not _is_dirty_translation("English", translated):
                    localized.append({**item, "content": translated})
                    continue
            except Exception:
                pass
        localized.append(item)
    return localized


def _read_json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        lang = _request_lang()
        return None, _request_error(
            "InvalidJSON",
            "Request body must be a valid JSON object." if lang == "en" else "请求体必须是有效的 JSON 对象。",
        )
    return data, None


def _read_chat_request():
    """Validate transport input before looking up or mutating a conversation."""
    data, error = _read_json_object()
    if error is not None:
        return None, error

    lang = _request_lang(data)
    for key in ('message', 'session_id', 'request_id', 'expected_confirmation_token'):
        value = data.get(key)
        if isinstance(value, str):
            try:
                value.encode('utf-8')
            except UnicodeEncodeError:
                # Reject before session lookup or mutation, and never echo an invalid identifier.
                return None, _request_error(
                    'InvalidRequest',
                    f'{key} contains invalid Unicode characters.' if lang == 'en' else f'{key} 包含无效 Unicode 字符。',
                )

    raw_request_id = data.get("request_id")
    request_id = (
        raw_request_id if isinstance(raw_request_id, str) and raw_request_id.strip()
        else f"req_{uuid.uuid4().hex[:8]}"
    )
    for key in ("session_id", "request_id"):
        value = data.get(key)
        if value is not None and value != "" and (not isinstance(value, str) or not value.strip()):
            return None, _request_error(
                "InvalidRequest",
                f"{key} must be a non-empty string." if lang == "en" else f"{key} 必须是非空字符串。",
                request_id,
            )

    msg = data.get("message", "")
    if not isinstance(msg, str):
        return None, _request_error(
            "InvalidRequest",
            "Message must be a string." if lang == "en" else "消息内容必须是字符串。",
            request_id,
        )
    msg = msg.strip()
    if not msg:
        return None, _request_error(
            "EmptyMessage",
            "Message cannot be empty." if lang == "en" else "消息内容不能为空。",
            request_id,
        )
    sid = data.get("session_id") or str(uuid.uuid4())
    confirmation_token = data.get("expected_confirmation_token")
    if confirmation_token is not None and (
        not isinstance(confirmation_token, str) or len(confirmation_token) > 512
    ):
        return None, _request_error(
            "InvalidRequest",
            "expected_confirmation_token must be a valid confirmation token."
            if lang == "en"
            else "expected_confirmation_token 必须是有效的摘要确认标识。",
            request_id,
        )
    return (sid, request_id, msg, confirmation_token, lang), None


def _dispatch_ros2_on_done_transition(mgr, phase_before):
    """Dispatch only the state-machine edge into done, never a later done request."""
    task_intent = getattr(mgr, "final_result", None)
    if phase_before == "done" or mgr.phase != "done" or not task_intent:
        return None
    return dispatch_completed_task(mgr, get_mcp_bridge())


def _persist_and_dispatch_done_transition(mgr, phase_before):
    """当会话首次到达 done 阶段时，先保存会话快照再尝试下发 ROS 2。"""
    mgr._history_persistence_warning = None

    def history_failed():
        if getattr(mgr, "_turn_lang", "zh") == "en":
            mgr._history_persistence_warning = (
                "Current session state could not be saved; refer to the Task dispatch status and avoid resending duplicate control commands."
            )
        else:
            mgr._history_persistence_warning = (
                "当前会话状态未能保存；执行结果请以当前发送状态为准，请勿重复发送控制指令。"
            )

    save_fn = _get_backend_symbol("save_conversation", save_conversation)
    if getattr(mgr, "_pending_published_intent", None) is not None:
        try:
            save_dispatch_history(mgr, save_fn)
        except Exception as exc:
            logging.error("保存待核对发布记录失败: %s", exc, exc_info=True)
            history_failed()
        return getattr(mgr, "ros2_dispatch", None)
    if mgr.phase != "done":
        return getattr(mgr, "ros2_dispatch", None)
    if phase_before == "done":
        try:
            save_dispatch_history(mgr, save_fn)
        except Exception:
            logger.exception("保存后续执行控制状态失败")
            history_failed()
        return getattr(mgr, "ros2_dispatch", None)

    try:
        save_dispatch_history(mgr, save_fn)
    except Exception as exc:
        logging.error("保存历史快照失败: %s", exc, exc_info=True)
        history_failed()

    dispatch_fn = _get_backend_symbol(
        "_dispatch_ros2_on_done_transition", _dispatch_ros2_on_done_transition
    )
    ros2_dispatch = dispatch_fn(mgr, phase_before)
    if isinstance(ros2_dispatch, dict):
        mgr.ros2_dispatch = ros2_dispatch
    try:
        save_dispatch_history(mgr, save_fn)
    except Exception as exc:
        logging.error("保存下发结果失败: %s", exc, exc_info=True)
        history_failed()
    return ros2_dispatch


def _chat_failure(exc, request_id, lang='zh'):
    en = (lang == 'en')
    if isinstance(exc, SlotVersionConflict):
        code, name, message, retryable = (
            409, 'SlotVersionConflict',
            f'Concurrent slot version conflict: {exc}' if en else f'并发版本冲突: {exc}',
            True,
        )
    elif isinstance(exc, IntentIdConflict):
        code, name, message, retryable = (
            409, 'IntentIdConflict',
            'Intent ID conflict detected; existing task file was not overwritten.' if en else 'Intent ID 存在冲突，未覆盖已有任务文件。',
            True,
        )
    elif isinstance(exc, (TaskPersistenceError, IdReservationError, TaskRollbackError)):
        code, name, message, retryable = (
            500, type(exc).__name__,
            'Failed to save task file; task was not dispatched.' if en else '任务文件保存失败，任务未能成功下发。',
            True,
        )
    elif isinstance(exc, ContextBudgetError):
        code, name, message, retryable = 503, 'ContextBudgetError', str(exc), False
    elif isinstance(exc, RequestIdConflict):
        code, name, message, retryable = (
            409, 'RequestIdConflict',
            'This request_id was already used for a different message; please use a new request identifier.'
            if en else '该 request_id 已用于另一条消息，请使用新的请求标识。',
            False,
        )
    elif isinstance(exc, RequestReplayUnavailable):
        code, name, message, retryable = (
            409, 'RequestReplayUnavailable',
            'This request was already processed and exceeded replay capacity; refresh session state before retrying.'
            if en else '该请求已处理，结果超过重放容量；请刷新会话状态核对，不要重复执行增量操作。',
            False,
        )
    elif isinstance(exc, ValueError):
        code, name, message, retryable = (
            400, 'ValidationError',
            f'Slot validation failed: {exc}' if en else f'槽位校验失败: {exc}',
            False,
        )
    else:
        code, name, message, retryable = (
            500, 'InternalServerError',
            'Internal server error. Please try again later.' if en else '服务器内部错误，请稍后重试。',
            True,
        )
    logger.log(logging.ERROR if code == 500 else logging.WARNING,
               'Chat request failed: request_id=%s error=%s', request_id, name, exc_info=True)
    return {'ok': False, 'code': code, 'error': name, 'msg': message,
            'request_id': request_id, 'retryable': retryable}, code, []


def _call_ui_builder(ui_builder, mgr, lang='zh'):
    try:
        ui_params = inspect.signature(ui_builder).parameters
        supports_lang = 'lang' in ui_params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in ui_params.values())
    except (TypeError, ValueError):
        supports_lang = False
    return ui_builder(mgr, lang=lang) if supports_lang else ui_builder(mgr)


def _chat_result(mgr, sid, request_id, reply, ros2_dispatch, *, reply_original=None, lang='zh'):
    ui_builder = _get_backend_symbol('build_frontend_ui_state', build_frontend_ui_state)
    persistence_warning = getattr(mgr, "_history_persistence_warning", None)
    if persistence_warning:
        reply = f"{reply}\n⚠️ {persistence_warning}"

    tool_traces = getattr(mgr, '_last_tool_traces', None)
    if not isinstance(tool_traces, list):
        llm = getattr(mgr, 'llm', None)
        llm_traces = getattr(llm, '_last_tool_traces', None) if llm is not None else None
        tool_traces = llm_traces if isinstance(llm_traces, list) else []

    payload = {
        'code': 200, 'session_id': sid, 'request_id': request_id, 'reply': reply,
        'ui_state': _call_ui_builder(ui_builder, mgr, lang=lang),
        # Compatibility fields remain available alongside the authoritative UI contract.
        'done': mgr.phase == 'done', 'rejected': mgr.phase == 'rejected',
        'collected': mgr._last_built_json,
        'missing': [miss['key'] if isinstance(miss, dict) else str(miss) for miss in mgr._last_missing],
        'task_type': mgr.task_state.get('task_type_key'), 'task_id': mgr.task_state.get('task_id'),
        'task_id_preview': mgr.task_id_preview, 'emergency': mgr.mode == 'emergency',
        'published_task_intent': state.get_published_task_intent(mgr),
        'final_json': mgr._last_built_json if mgr.phase == 'done' else None,
        'ros2_dispatch': ros2_dispatch,
        'persistence_warning': persistence_warning,
        'tool_traces': tool_traces,
    }
    if reply_original is not None:
        payload['reply_original'] = reply_original
    return payload


def _process_chat_request(mgr, sid, request_id, msg, step_sink=None, confirmation_token=None, lang="zh"):
    """One serialized transaction shared by JSON and SSE, including replay."""
    lang = _normalize_chat_lang(lang)
    with mgr._session_lock:
        with state._sessions_lock:
            if state._sessions_manager.get(sid) is not mgr:
                return {'ok': False, 'code': 409, 'error': 'SessionReset',
                        'msg': 'Session was reset. Please retry in a new session.' if lang == 'en' else '当前会话已重新开始，请在新会话中重试。',
                        'request_id': request_id, 'retryable': True}, 409, []
        cache = getattr(mgr, '_http_request_cache', None)
        if cache is None:
            cache = mgr._http_request_cache = ChatRequestCache()
        try:
            previous = cache.get(request_id, msg)
        except (RequestIdConflict, RequestReplayUnavailable) as exc:
            return _chat_failure(exc, request_id, lang=lang)
        if previous is not None:
            return previous['payload'], previous['status'], previous['events']

        requires_confirmation = is_final_publish_confirmation(msg)
        if mgr.phase == "done":
            from src.dispatch.task_dispatch import is_runtime_risk_confirmation
            requires_confirmation = requires_confirmation or is_runtime_risk_confirmation(msg)
        if requires_confirmation:
            conflict = confirmation_conflict(mgr, confirmation_token, lang=lang)
            if conflict is not None:
                return {**conflict, "request_id": request_id}, 409, []

        events = []

        def event_sink(event_type, data):
            if not isinstance(data, dict):
                return
            if event_type == 'step' and step_sink is not None:
                step_sink(event_type, _localize_step_payload(data, lang))
            elif event_type in {'slot', 'warning'}:
                events.append((event_type, data))

        try:
            phase_before = mgr.phase
            mgr.mcp_bridge = get_mcp_bridge()
            process_kwargs = {'request_id': request_id}
            if lang == 'en':
                try:
                    mgr_sig = inspect.signature(mgr.process)
                    mgr_params = mgr_sig.parameters
                except (TypeError, ValueError):
                    mgr_params = {}
                if 'lang' in mgr_params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in mgr_params.values()):
                    process_kwargs['lang'] = lang
            if step_sink is not None:
                process_kwargs['event_sink'] = event_sink
                try:
                    inspect.signature(mgr.process).bind(msg, **process_kwargs)
                except TypeError:
                    # Inspect before execution; an internal TypeError must never trigger a second mutation.
                    process_kwargs.pop('event_sink', None)
                    if 'lang' in process_kwargs:
                        try:
                            inspect.signature(mgr.process).bind(msg, **process_kwargs)
                        except TypeError:
                            process_kwargs.pop('lang', None)
            reply = mgr.process(msg, **process_kwargs)
            print_status(mgr)
            # DialogueManager.process restores its prior locale before returning.
            previous_language = getattr(mgr, "_turn_lang", "zh")
            mgr._turn_lang = lang
            try:
                dispatch = _persist_and_dispatch_done_transition(mgr, phase_before)
            finally:
                mgr._turn_lang = previous_language

            reply_original = None
            if lang == 'en' and isinstance(reply, str) and _CJK_RE.search(reply) and state._shared_llm is not None:
                if step_sink is not None:
                    step_sink('step', {'step': 'translating', 'message': 'Preparing English response...', 'phase': mgr.phase})
                try:
                    translated = _translate_text_internal(reply, 'English')
                    if isinstance(translated, str) and translated and translated != reply and not _is_dirty_translation('English', translated):
                        reply = translated
                except Exception as exc:
                    logger.warning('Server-side English chat translation failed cleanly: %s', exc)

            payload = _chat_result(mgr, sid, request_id, reply, dispatch, reply_original=reply_original, lang=lang)
            # Freeze and validate while still holding the lock, before a later turn can edit shared slots.
            packet = json.loads(json.dumps(
                {'payload': payload, 'status': 200, 'events': events},
                ensure_ascii=False,
                default=lambda o: o.to_dict() if hasattr(o, 'to_dict') and callable(o.to_dict) else str(o),
            ))
        except Exception as exc:
            payload, status, _ = _chat_failure(exc, request_id, lang=lang)
            packet = {'payload': payload, 'status': status, 'events': []}
        # Failed/uncertain outcomes also replay: a failure after mutation must not apply a delta twice.
        cache.put(request_id, msg, packet)
        return packet['payload'], packet['status'], packet['events']


@chat_bp.route('/api/chat', methods=['POST'])
@_require_api_token
def api_chat():
    request_id = 'req_unknown'
    lang = 'zh'
    try:
        parsed, error = _read_chat_request()
        if error is not None:
            return error
        sid, request_id, msg, confirmation_token, lang = parsed
        manager_getter = _get_backend_symbol('get_or_create_manager', get_or_create_manager)
        payload, status, _ = _process_chat_request(
            manager_getter(sid), sid, request_id, msg, confirmation_token=confirmation_token, lang=lang,
        )
        return jsonify(payload), status
    except Exception as exc:
        payload, status, _ = _chat_failure(exc, request_id, lang=lang)
        return jsonify(payload), status


@chat_bp.route('/api/chat/stream', methods=['POST'])
@_require_api_token
def api_chat_stream():
    request_id = 'req_unknown'
    lang = 'zh'
    try:
        parsed, error = _read_chat_request()
        if error is not None:
            return error
        sid, request_id, msg, confirmation_token, lang = parsed
        manager_getter = _get_backend_symbol('get_or_create_manager', get_or_create_manager)
        mgr = manager_getter(sid)
        return start_chat_stream(
            lambda step_sink: _process_chat_request(
                mgr, sid, request_id, msg, step_sink, confirmation_token=confirmation_token, lang=lang,
            ),
            app=current_app._get_current_object(), session_id=sid, request_id=request_id, lang=lang,
        )
    except StreamCapacityError:
        return jsonify({'ok': False, 'code': 503, 'error': 'ServerBusy',
                        'msg': 'Too many requests are being processed. Please try again shortly.' if lang == 'en' else '当前处理中的请求较多，请稍后重试。',
                        'request_id': request_id, 'retryable': True}), 503, {'Retry-After': '1'}
    except Exception as exc:
        payload, status, _ = _chat_failure(exc, request_id, lang=lang)
        return jsonify(payload), status


@chat_bp.route("/api/reset", methods=["POST"])
@_require_api_token
def api_reset():
    data, error = _read_json_object()
    if error is not None:
        return error
    lang = _request_lang(data)
    sid = data.get("session_id")
    if not isinstance(sid, str) or not sid.strip():
        return jsonify({
            "ok": False,
            "code": 400,
            "error": "MissingSessionId",
            "msg": "session_id cannot be empty." if lang == "en" else "session_id 不能为空",
            "retryable": False,
        }), 400

    with state._sessions_lock:
        mgr = state._sessions_manager.get(sid)
    if mgr is None:
        with state._sess_lock:
            state._sessions.pop(sid, None)
        return jsonify({"ok": True, "reset": True})

    with mgr._session_lock:
        with state._sessions_lock:
            if state._sessions_manager.get(sid) is not mgr:
                return jsonify({"ok": True, "reset": True})
            state._sessions_manager.pop(sid, None)
        with state._sess_lock:
            state._sessions.pop(sid, None)
        mgr.reset()

    return jsonify({"ok": True, "reset": True})


@chat_bp.route("/api/session/state", methods=["GET"])
@_require_api_token
def get_session_state():
    lang = _request_lang()
    sid = request.args.get("session_id")
    if not sid:
        return jsonify({
            "ok": False,
            "code": 400,
            "error": "MissingSessionId",
            "msg": "session_id cannot be empty." if lang == "en" else "session_id 不能为空",
            "retryable": False,
        }), 400
    refresh_constraints = str(request.args.get("refresh_constraints", "")).strip().lower() in {"1", "true", "yes", "on"}

    with state._sessions_lock:
        mgr = state._sessions_manager.get(sid)

    if not mgr:
        return jsonify({"ok": True, "code": 200, "exists": False}), 200

    constraint_refresh = None
    with mgr._session_lock:
        # A reset may have removed or replaced this manager while we waited.
        # Never refresh or expose state from a detached session instance.
        with state._sessions_lock:
            if state._sessions_manager.get(sid) is not mgr:
                return jsonify({
                    "ok": False, "code": 409, "error": "SessionReset",
                    "msg": "Session was reset; please fetch session state again." if lang == "en" else "当前会话已重新开始，请重新获取会话状态。",
                    "retryable": True,
                }), 409
        if refresh_constraints:
            try:
                constraint_refresh = mgr.refresh_external_state_constraints()
            except Exception as exc:
                logger.warning("session state constraint refresh failed: session_id=%s error=%s", sid, exc, exc_info=True)
                constraint_refresh = {
                    "refreshed": False,
                    "reason": "refresh_error",
                    "message": str(exc),
                }
        ui_builder = _get_backend_symbol("build_frontend_ui_state", build_frontend_ui_state)
        ui_state = _call_ui_builder(ui_builder, mgr, lang=lang)
        history_payload = _localize_history_for_client(mgr.conversation_history, lang)
        return jsonify({
            "ok": True,
            "code": 200,
            "exists": True,
            "session_id": sid,
            # ui_state: 统一前端状态契约（Issue #31）
            "ui_state": ui_state,
            "constraint_refresh": constraint_refresh,
            # compat fields: 旧字段保留兼容，前端新逻辑应使用 ui_state
            "done": mgr.phase == "done",
            "rejected": mgr.phase == "rejected",
            "collected": mgr._last_built_json,
            "missing": [miss["key"] if isinstance(miss, dict) else str(miss) for miss in mgr._last_missing],
            "task_type": mgr.task_state.get("task_type_key"),
            "task_id": mgr.task_state.get("task_id"),
            "task_id_preview": mgr.task_id_preview,
            "emergency": mgr.mode == "emergency",
            "history": history_payload,
            "published_task_intent": state.get_published_task_intent(mgr),
            "final_json": mgr._last_built_json if mgr.phase == "done" else None,
            "ros2_dispatch": getattr(mgr, "ros2_dispatch", None),
        })
