"""Run isolated browser behavior regressions against the managed-trial UI."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
from threading import Event, Thread

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.serving import WSGIRequestHandler, make_server

import run_chrome_e2e as chrome


ROOT = Path(__file__).resolve().parents[1]
MOUNT = "/trial/aaaaaaaaaaaaaaaa/proxy/18890"
INTENT = "TI202612140001"
ROBOT = "合成设备 X37"
FAILURE = "当前遥测水深超过允许阈值"


class QuietHandler(WSGIRequestHandler):
    def log(self, *args, **kwargs):
        pass


def fixture():
    app = Flask(__name__, static_folder=None)
    mode = {"value": "initial"}
    status_ready, chat_received, chat_done, audio_received, audio_done = (Event() for _ in range(5))
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=1)

    @app.get("/manage")
    def manage():
        return send_from_directory(ROOT / "frontend/trial", "manage.html")

    @app.get("/manage/trial")
    def current_trial():
        return jsonify(trial=mode["trial"])

    @app.post("/manage/trial/<trial_id>/<action>")
    def change_trial(trial_id, action):
        trial = mode["trial"]
        assert trial_id == trial["id"]
        mode.setdefault(action, []).append(request.json)
        if action == "end":
            assert request.json["expected_revision"] == trial["revision"]
            trial["status"] = "ended"
        elif action == "extend":
            if len(mode[action]) == 1:
                trial.update(ends_at=(end + timedelta(minutes=5)).isoformat(), revision=2)
                return jsonify(msg="lost"), 502
            assert mode[action][0] == request.json
        return jsonify(trial=trial)

    bridge_error = "模拟桥接中断"

    def archived():
        return {"code": 200, "session_id": "trial-session", "task_type": "pipeline_inspection",
                "final_json": {"intent_id": INTENT}, "reply": "工单已归档",
                "ui_state": {"phase": "done", "slots": [], "actions": {"can_send": True}},
                "ros2_dispatch": {"state": "PENDING", "error": bridge_error, "intent_id": INTENT}}

    @app.route(MOUNT + "/", defaults={"path": ""})
    @app.route(MOUNT + "/<path:path>", methods=["GET", "POST"])
    def route(path):
        frontend = ROOT / "frontend"
        if path in {"", "dashboard"}:
            return send_from_directory(frontend, "index.html" if not path else "ros2_dashboard.html")
        if path.startswith("static/"):
            return send_from_directory(frontend, path.removeprefix("static/"))
        if path == "_trial/feedback/context":
            mode.setdefault("context_attempts", []).append(request.json["nonce"])
            if mode.get("context_failures", 0):
                mode["context_failures"] -= 1
                return jsonify(code=503), 503
            return jsonify(submit_token="fixture")
        if path == "_trial/feedback":
            mode["feedback_token"] = request.form.get("submit_token")
            nonce = request.form["nonce"]
            if not mode.get("original_feedback"):
                mode["original_feedback"] = nonce
                mode["after_submit"].wait(15)
                return jsonify(code=502), 502
            if nonce == mode["original_feedback"]:
                return jsonify(error="FeedbackChanged", id="FB-ONE", can_submit_new=True), 409
            mode["new_description"] = request.form["description"]
            mode["receipt_pending"].set()
            assert mode["deliver_receipt"].wait(15)
            return jsonify(id="FB-TWO", receipt_url="/feedback/receipt#fixture"), 201
        if path == "_trial/session/new":
            assert request.method == "POST" and request.json["client_reset_id"]
            mode["epoch"] = mode.get("epoch", 0) + 1
            mode["active_session"] = None
            return jsonify(ok=True, reset=True, session_epoch=mode["epoch"])
        if path == "_trial/status":
            if mode["value"] == "initial":
                status_ready.wait(10)
            deadline = end + timedelta(hours=1) if mode.get("extended") else end
            return jsonify(ends_at=deadline.isoformat(), server_now=now.isoformat(), session_epoch=mode.get("epoch", 0),
                           latest_start_at=(deadline - timedelta(minutes=1)).isoformat(),
                           session_id=mode.get("active_session") or (
                               "trial-session" if mode["value"] in {
                                   "archived", "restore_error", "malformed", "absent", "timeout",
                               } else None),
                           voice_enabled=mode["value"] != "http_text",
                           asr_available=mode["value"] not in {"text_only", "http_text"})
        if mode["value"] == "archive_review" and path == "api/chat":
            assert request.json["message"] == "凤凰座最大作业水深是多少？"
            return jsonify(code=200, catalogue_only=True, reply="最大作业水深为3000米",
                           archive_review_id=INTENT, newly_archived=False)
        if mode["value"] == "archive_review" and path == "api/session/state":
            return jsonify(ok=True, exists=True, history=[], session_id="trial-session", archive_review_id=INTENT,
                           ui_state={"phase": "confirming", "workflow_phase": "archive_review",
                                     "task_type_key": "pipeline_inspection", "slots": [], "read_only": True,
                                     "archive_review_id": INTENT, "actions": {"can_send": False}})
        if mode["value"] == "publication":
            if path == "api/session/state":
                if request.args.get("receipt_only") == "1":
                    assert request.args["session_id"] == "trial-session"
                    mode["lookup"] = request.args.get("publication_turn_id")
                    return jsonify(ok=True, intent_id=INTENT if mode["lost"] != "unknown" else None)
                if mode.get("committed"):
                    restored = archived()
                    restored["session_id"] = mode["active_session"]
                    restored["final_json"] = {"intent_id": "TI2026010101"}
                    return jsonify(**restored, ok=True, exists=True, history=[])
                return jsonify(ok=True, exists=True, history=[], session_id="trial-session", publication_token="token",
                               ui_state={"phase": "confirming", "task_type_key": "pipeline_inspection", "slots": [],
                                         "actions": {"can_send": True, "can_confirm": True, "can_publish": True}})
            if path == "api/chat":
                mode["turn"] = request.json["client_turn_id"]
                mode["started"].set()
                assert mode["finish"].wait(15)
                mode["committed"] = True
                if mode["lost"]:
                    mode["active_session"] = None if mode["lost"] == "reset" else "old-order"
                    return jsonify(code=502), 502
                return jsonify(**archived(), newly_archived=True)
        if mode["value"] == "switch":
            if path == "api/reset" and mode.pop("stale_reset", False):
                mode["active_session"] = "original"
                mode["epoch"] += 1
                return jsonify(error="SessionChanged"), 409
            if path == "api/session/state" and mode.pop("busy", False):
                mode["active_session"] = "original"
                mode["epoch"] += 1
                return jsonify(error="SessionBusy"), 503
            if path == "api/chat":
                if request.json.get("session_id") == "replacement":
                    mode["replacement_write"] = request.json
                    return jsonify(error="DraftVersionChanged"), 409
                mode["active_session"] = "new-child"
                return jsonify(code=200, session_id="new-child", can_return=True, reply="新草稿",
                               ui_state={"phase": "collecting", "task_type_key": "pipeline_inspection",
                                         "slots": [], "actions": {"can_send": True}})
            if path == "api/reset":
                assert request.json["preserve_return"]
                mode.setdefault("resets", []).append(request.json["client_reset_id"])
                mode["active_session"] = "replacement"
                if len(mode["resets"]) == 1:
                    return jsonify(code=502), 502
                return jsonify(ok=True, reset=True, can_return=True, session_id="replacement", slot_version=0)
            if path in {"api/session/state", "api/session/resume"}:
                if path.endswith("resume"):
                    assert request.json["session_id"] == mode["active_session"]
                    mode["active_session"] = "original"
                sid = mode["active_session"]
                history = [] if sid == "replacement" else [{"role": "assistant", "content": "原始草稿"}]
                return jsonify(ok=True, exists=True, session_id=sid, can_return=sid != "original",
                               history=history, ui_state={"phase": "collecting", "slots": [],
                                                         "actions": {"can_send": True}})
        if path == "api/dev/reload-events":
            mode["reload_polls"] = mode.get("reload_polls", 0) + 1
        if path == "api/time/current":
            mode["clock_reads"] = mode.get("clock_reads", 0) + 1
            return jsonify(code=200, current_time=now.isoformat())
        if path == "api/session/state":
            if mode["value"] == "restore_error":
                return jsonify(ok=False, code=503), 503
            if mode["value"] == "malformed":
                return "invalid JSON"
            if mode["value"] == "timeout":
                mode["release_state"].wait(12)
        if path == "api/session/state" and mode["value"] == "archived":
            receipt = {"role": "assistant", "content": '工单已归档\n{"intent_id":"' + INTENT + '"}',
                       "archive_titles": {"zh": "工单已归档", "en": "Work order archived."}}
            return jsonify(**archived(), ok=True, exists=True, history=[receipt])
        if path == "api/history/list":
            return jsonify(code=200, data=[dict(id="saved.json", task_id="PI-1",
                                                task_type="pipeline_inspection", saved_at=now.isoformat())])
        if path in {"api/history/preview", "api/history/load"}:
            result = archived()
            result["conversation_history"] = [{"role": "assistant", "content": "另一份已归档工单"}]
            return jsonify(result)
        if path == "api/chat":
            assert request.headers["X-Trial-Session-Epoch"] == str(mode.get("epoch", 0))
            mode["last_chat"] = request.json
            mode.setdefault("turn_ids", []).append(request.json.get("client_turn_id"))
            if mode["value"] == "planning":
                return jsonify(code=200, reply="请补充参数", planned_start_at=end.isoformat(),
                               ui_state={"phase": "collecting", "slots": [], "actions": {"can_send": True}})
            if mode["value"] == "lost":
                return jsonify(code=502, msg="未收到结果"), 502
            if mode["value"] == "busy":
                return jsonify(code=429, msg="内测模型正在处理请求，请稍后重试"), 429
            if mode["value"] == "archived":
                return jsonify(**archived(), newly_archived=False)
            chat_received.set()
            chat_done.wait(10)
            return jsonify(code=200, reply="已取消的迟到回复")
        if path == "api/asr":
            assert request.files.get("audio")
            audio_received.set()
            audio_done.wait(10)
            response = jsonify(code=200, corrected_text="已取消的迟到转写", direct_to_llm=False)
            response.headers["X-Request-ID"] = "req_" + "a" * 16
            return response
        if path == "api/mcp/status":
            mode["samples"] = mode.get("samples", 0) + 1
            first = mode["samples"] == 1
            if first:
                mode["release_sample"].wait(4)
            return jsonify(mcp_connected=first, telemetry_fresh=first,
                           snapshot={"water_depth_m": 300 if first else 400})
        if path == "api/mcp/execution-review-events":
            if mode["value"] == "expired":
                return jsonify(events=[])
            return jsonify(events=[{"intent_id": INTENT, "scheduled_for": now.isoformat()}])
        if path == "_trial/operations/req_0123456789abcdef":
            return jsonify(request_id="req_0123456789abcdef", path="api/mcp/dispatch", intent_id=INTENT,
                           task_id=42, state="UNKNOWN", latest_state="NOT_RECEIVED")
        if path == "api/mcp/dispatch":
            if request.args.get("view") == "workspace":
                assert request.method == "GET" and request.args["intent_id"] == INTENT
                if mode.get("order") == "offline":
                    return jsonify(code=503), 503
                # The first poll can complete before the restored card is inspected.
                # Match the journal API for this failed preflight, then clear the reason on retry.
                state = mode.get("order", "PENDING")
                return jsonify(intent_id=INTENT, dispatch_state=state,
                               dispatch_reason=bridge_error if state == "PENDING" else None,
                               execution_control=mode.get("control"), control_receipt=mode.get("control_receipt"))
            if request.method == "POST":
                mode.setdefault("sent_plans", []).append(request.json)
                if mode.pop("lost_attempt", False):
                    mode["value"] = "later_attempt"
                    return jsonify(code=502), 502, {"X-Request-ID": "req_0123456789abcdef"}
                mode["value"] = "after_send"
                return jsonify(code=200, intent_id=INTENT, dispatch_state="SENT")
            if mode["value"] == "later_attempt":
                return jsonify(intent_id=INTENT, task_id=43, dispatch_state="CONFIRMED")
            if mode["value"] == "after_send":
                return jsonify(msg="故障注入"), 503
            if mode["value"] == "confirmed":
                return jsonify(intent_id=INTENT, dispatch_state="CONFIRMED")
            if mode["value"] == "expired":
                return jsonify(intent_id=INTENT, dispatch_state="BLOCKED", dispatch_reason="任务时间窗口已经结束")
            current = mode.get("plan")
            if current and current["review_id"] != mode.get("fingerprint", "one"):
                current = None
            return jsonify(intent_id=INTENT, dispatch_state="DEFERRED", confirmation_token="fixture",
                           plan_review=current,
                           scheduled_for=now.isoformat(), summary={
                               "task": {"type": "合成巡检"}, "location": {"oilfield": "合成油田"},
                               "equipment": {"unit_id": ROBOT},
                           })
        if path == "api/mcp/execution-review":
            if mode["value"] == "passed":
                mode["plan"] = dict(intent_id=INTENT, state="ready", violations=[],
                                    review_id=mode.get("fingerprint", "one"))
                return jsonify(code=200, intent_id=INTENT, plan_review=mode["plan"])
            if mode["value"] == "invalid_plan":
                return jsonify(code=200, intent_id=INTENT, plan_review={"state": "ready"})
            return jsonify(code=409, msg="执行前校验未通过", ros2_dispatch={
                "review": {"violations": [{"severity": "hard", "message": FAILURE}]},
            }), 409
        return jsonify(code=200, ok=True, exists=False, events=[])

    return app, mode, status_ready, chat_received, chat_done, audio_received, audio_done


async def verify(base, state):
    _, mode, status_ready, chat_received, chat_done, audio_received, audio_done = state
    client = chrome.CDPClient(await chrome.get_page_ws_url())
    await client.connect()
    try:
        await client.send("Page.addScriptToEvaluateOnNewDocument", {"source": """
          const getUserMedia = navigator.mediaDevices?.getUserMedia?.bind(navigator.mediaDevices);
          if (getUserMedia) navigator.mediaDevices.getUserMedia = async options => {
            const stream = await getUserMedia(options);
            window.testTracks = stream.getTracks();
            return stream;
          };
        """})
        await client.send("Page.navigate", {"url": base + "/"})
        box = "document.getElementById('messageInput')"
        send = "document.getElementById('sendBtn')"
        welcome = "document.querySelectorAll('[data-message-kind=welcome]').length === 1"
        await client.wait_for_condition("typeof window.sendMessage === 'function'")
        await client.eval_js(f"{box}.value = '启动期间保留的文字'")
        assert await client.eval_js(send + ".disabled")
        mode["value"] = "busy"
        status_ready.set()
        await client.wait_for_condition(welcome + f" && !{send}.disabled")
        assert await client.eval_js(box + ".value") == "启动期间保留的文字"
        await client.eval_js("window.confirm = message => {window.warning = message; return false}; document.getElementById('resetBtn').click()")
        assert "未发送" in await client.eval_js("window.warning")
        assert await client.eval_js(box + ".value") == "启动期间保留的文字" and not mode.get("epoch")
        await client.eval_js("window.confirm = () => true")
        await client.eval_js(send + ".click()")
        await client.wait_for_condition("document.getElementById('messages').textContent.includes('请稍后重试')")
        assert await client.eval_js(box + ".value") == "启动期间保留的文字"
        print("PASS initial input and 429 recovery")

        mode["value"] = "lost"
        await client.eval_js(send + ".click()")
        await client.wait_for_condition("document.getElementById('messages').textContent.includes('未收到结果')")
        # A user may replace the restored text with exactly the same message.
        await client.eval_js(f"{box}.value = ''; {box}.dispatchEvent(new Event('input'))")
        await client.eval_js(f"{box}.value = '启动期间保留的文字'; {box}.dispatchEvent(new Event('input'))")
        await client.eval_js(send + ".click()")
        await client.wait_for_condition(f"!{send}.disabled && {box}.value === '启动期间保留的文字'")
        assert len(mode["turn_ids"]) == 3 and mode["turn_ids"][0] and len(set(mode["turn_ids"])) == 1
        print("PASS same turn identifier after busy, lost response and identical re-entry")
        mode["value"] = "pending"
        await client.eval_js(f"{box}.value = '真正修改了内容'; {box}.dispatchEvent(new Event('input'))")
        await client.eval_js(send + ".click()")
        assert await asyncio.to_thread(chat_received.wait, 5)
        assert mode["turn_ids"][-1] and mode["turn_ids"][-1] != mode["turn_ids"][0]
        print("PASS changed retry message receives a new identifier")
        await client.eval_js("document.getElementById('resetBtn').click()")
        await client.wait_for_condition(welcome + f" && !{send}.disabled")
        assert mode["epoch"] == 1
        chat_done.set()
        assert await client.eval_js(box + ".value") == ""
        await client.wait_for_condition("document.querySelectorAll('#messages .user').length === 0")

        voice = "document.getElementById('voiceBtn')"
        await client.eval_js(voice + ".click()")
        await client.wait_for_condition(voice + ".getAttribute('aria-pressed') === 'true'", timeout=10)
        await asyncio.sleep(0.35)
        await client.eval_js("document.getElementById('resetBtn').click()")
        await client.wait_for_condition("window.testTracks.every(track => track.readyState === 'ended')")
        assert await client.eval_js("getComputedStyle(document.getElementById('audioWaveformWrapper')).display") == "none"
        await client.eval_js(voice + ".click()")
        await client.wait_for_condition(voice + ".getAttribute('aria-pressed') === 'true'", timeout=10)
        await asyncio.sleep(0.35)
        await client.eval_js(voice + ".click()")
        assert await asyncio.to_thread(audio_received.wait, 5)
        await client.eval_js("document.getElementById('resetBtn').click()")
        await client.wait_for_condition(welcome + f" && !{send}.disabled")
        audio_done.set()
        await asyncio.sleep(0.3)
        assert not await client.eval_js("document.body.textContent.includes('已取消的迟到回复')")
        assert await client.eval_js(box + ".value") == ""
        assert not mode.get("reload_polls"), "managed trials disable hot reload"
        reads = mode.get("clock_reads", 0)
        await asyncio.sleep(2.2)
        assert mode.get("clock_reads", 0) - reads <= 1
        print("PASS reset cancels chat, releases live microphone tracks, and cancels pending audio upload")

        for action in ("append", "restore"):
            audio_received.clear()
            audio_done.clear()
            await client.eval_js(voice + ".click()")
            await client.wait_for_condition(voice + ".getAttribute('aria-pressed') === 'true'", timeout=10)
            await asyncio.sleep(0.55)
            await client.eval_js(voice + ".click()")
            assert await asyncio.to_thread(audio_received.wait, 10)
            if action == "append":
                await client.eval_js(f"{box}.value = '手工补充'; {box}.dispatchEvent(new Event('input'))")
                audio_done.set()
                await client.wait_for_condition("!!document.querySelector('[data-transcript=append]')")
                assert await client.eval_js(box + ".value") == "手工补充"
                await client.eval_js("document.querySelector('[data-transcript=append]').click()")
                assert await client.eval_js(box + ".value") == "手工补充 已取消的迟到转写"
                await client.eval_js(f"{box}.value = ''; {box}.dispatchEvent(new Event('input'))")
            else:
                await client.eval_js("document.getElementById('historyBtn').click()")
                await client.wait_for_condition("!!document.querySelector('.history-item')")
                await client.eval_js("document.querySelector('.history-item').click()")
                await client.wait_for_condition("document.getElementById('historyPreviewContent').textContent.includes('另一份')")
                assert await client.eval_js(welcome)
                await client.eval_js("document.getElementById('historyRestore').click()")
                await client.wait_for_condition("document.getElementById('messages').textContent.includes('另一份')")
                audio_done.set()
                await asyncio.sleep(0.35)
                assert await client.eval_js(box + ".value") == ""
        print("PASS delayed transcript, read-only history preview and isolated restore")

        mode["value"] = "text_only"
        await client.navigate(base + "/")
        await client.wait_for_condition(welcome + f" && !{send}.disabled")
        assert await client.eval_js(voice + ".disabled")
        assert await client.eval_js("document.body.textContent.includes('可以继续文字试用')")
        print("PASS text-only workspace with ASR unavailable")

        mode["value"] = "http_text"
        await client.navigate(base + "/")
        await client.wait_for_condition(welcome + f" && !{send}.disabled")
        assert await client.eval_js(voice + ".hidden")
        assert await client.eval_js("!document.body.innerText.includes('语音')")
        assert await client.eval_js("document.getElementById('inputHint').innerText.includes('文字')")
        print("PASS intentionally disabled voice has no control, recording prompt or outage notice")

        mode["value"] = "planning"
        await client.eval_js("window.sendMessage('稍后开工')")
        await client.wait_for_condition("document.querySelector('#trialScheduleNote:not([hidden])')?.textContent.includes('开工时间')")
        mode["extended"] = True
        await client.wait_for_condition("document.getElementById('trialScheduleNote').hidden", timeout=15)
        print("PASS planning warning appears before confirmation and clears after extension")

        mode["value"] = "archived"
        await client.navigate(base + "/")
        await client.wait_for_condition("document.getElementById('dispatchDetail').textContent.includes('模拟桥接中断')")
        assert await client.eval_js("!document.getElementById('dispatchCard').hidden")
        order_url = await client.eval_js("document.getElementById('dispatchOrderLink').href")
        assert order_url.endswith(f"/dashboard?intent_id={INTENT}#trialPlans")
        await client.eval_js("window.sendMessage('当前水深？')")
        await client.wait_for_condition(f"!{send}.disabled && document.getElementById('messages').textContent.includes('当前水深')")
        assert not await client.eval_js("document.getElementById('messages').textContent.includes('任务信息已补全')")
        assert await client.eval_js("!document.getElementById('dispatchCard').hidden")
        print("PASS archived dispatch state survives navigation and follow-up")
        for language, expected in [("en", "Work order archived."), ("zh", "工单已归档")]:
            await client.eval_js(f"""document.getElementById('langSelect').value = '{language}';
                document.getElementById('langSelect').dispatchEvent(new Event('change'))""")
            receipt = "document.querySelector('#messages [data-message-kind=archive]')"
            await client.wait_for_condition(f"{receipt}?.textContent.includes('{expected}')")
            assert await client.eval_js(f"!{receipt}.querySelector('.msg-translate-bar')")
            assert json.loads(await client.eval_js(f"{receipt}.querySelector('pre').textContent")) == {"intent_id": INTENT}
        print("PASS language changes preserve archive data without model translation")

        # P01/P08/P09. The pinned receipt is immutable. Only the status card
        # follows the active order, even if a previous response arrives late.
        await client.eval_js(f"""(async () => {{
          const id = '{INTENT}';
          const ui_state = {{phase:'done', task_type_key:'pipeline_inspection', slots:[], actions:{{can_send:true}}}};
          const set = dispatch => window.updateSidebar({{ui_state, final_json: {{intent_id:id}}, ros2_dispatch:dispatch}});
          const label = () => document.getElementById('dispatchStatus').textContent;
          const detail = () => document.getElementById('dispatchDetail').textContent;
          const messages = document.getElementById('messages').innerText;
          set(null);
          const missing = label();
          set({{state:'CONFIRMED'}});
          const unbound = label();
          set({{state:'CONFIRMED', intent_id:'TI0000000000'}});
          const mismatched = label();
          set({{state:'SCHEDULED', intent_id:id}});
          const scheduled = label();
          window.SEAgentWorkspace.setLanguage('en');
          const english = label();
          window.SEAgentWorkspace.setLanguage('zh');
          set({{state:'SENT', intent_id:id, task_id_hex:'0x2A'}});
          await window.SEAgentWorkspace.refreshDispatch(async () => ({{intent_id:id,dispatch_state:'SENT',task_id:43}}));
          const attempt = detail();
          const states = [];
          for (const state of ['UNKNOWN','UNTRACKED','FAILED','CONFIRMED']) {{
            await window.SEAgentWorkspace.refreshDispatch(async () => ({{intent_id:id,dispatch_state:state}}));
            states.push([label(),detail()]);
          }}
          window.batch3Evidence = {{missing,unbound,mismatched,scheduled,english,attempt,states,same:messages===document.getElementById('messages').innerText}};
        }})()""")
        await client.wait_for_condition("!!window.batch3Evidence")
        evidence = await client.eval_js("window.batch3Evidence")
        assert evidence["same"] and "待核实" in evidence["missing"] == evidence["unbound"] == evidence["mismatched"]
        assert "尚未发送" in evidence["scheduled"] and "not sent" in evidence["english"]
        assert evidence["attempt"] == "0x2B"
        for (label, detail), word in zip(evidence["states"], ("勿重发", "勿重发", "下发失败", "已收到回执")):
            assert word in label and "完成" not in label and not detail
        print("PASS scheduled, missing, conflicting and delayed dispatch evidence, including language change")

        await client.eval_js(f"{box}.value = '保留对话输入'")
        await client.eval_js(f"""window.updateSidebar({{
          ui_state: {{phase:'done', task_type_key:'pipeline_inspection', slots:[], actions:{{can_send:true}}}},
          ros2_dispatch: {{intent_id:'{INTENT}', state:'SCHEDULED'}}
        }})""")
        mode["order"] = "DEFERRED"
        status = "document.getElementById('dispatchStatus').textContent"
        await client.wait_for_condition(f"{status} === '到点待复检'", timeout=15)
        assert await client.eval_js("document.body.textContent.includes('待复检工单 1')")
        for order, control, expected in [
            ("DEFERRED", "pause", "待发工单已暂停"), ("DEFERRED", "cancel", "已取消"),
            ("BLOCKED", None, "执行受阻"), ("offline", None, "正在重试"),
            ("SENT", None, "已发送，等待回执"), ("CONFIRMED", None, "已收到回执"),
        ]:
            mode.update(order=order, control=control)
            await client.eval_js("window.dispatchEvent(new Event('focus'))")
            await client.wait_for_condition(f"{status}.includes('{expected}')", timeout=12)
            assert await client.eval_js(box + ".value") == "保留对话输入"
        for outcome, description in [("transmitted", "尚未确认执行"), ("unknown", "结果待核对"),
                                     ("confirmed", "已确认生效"), ("not_applied", "经核对未生效")]:
            mode.update(control_receipt={"action": "pause", "outcome": outcome})
            await client.eval_js("window.dispatchEvent(new Event('focus'))")
            await client.wait_for_condition(f"{status}.includes('暂停') && {status}.includes('{description}')", timeout=12)
        mode.pop("control_receipt")
        print("PASS task delivery does not override a separate control receipt")
        await client.eval_js("""window.SEAgentWorkspace.refreshDispatch(() => new Promise(resolve => {
            window.finishOldOrder = resolve;
        }))""")
        await client.eval_js("""window.updateSidebar({ui_state:{phase:'collecting',slots:[],actions:{can_send:true}}})""")
        await client.eval_js(f"window.finishOldOrder({{intent_id:'{INTENT}', dispatch_state:'SENT'}})")
        assert await client.eval_js("document.getElementById('dispatchCard').hidden")
        print("PASS workspace order follows due, controls, outage and receipt without overwriting new tasks")

        mode["release_sample"] = Event()
        await client.navigate(base + f"/dashboard?intent_id={INTENT}")
        await client.wait_for_condition("document.getElementById('depthValue')?.textContent.includes('400')", timeout=12)
        mode["release_sample"].set()
        await asyncio.sleep(0.4)
        assert await client.eval_js("document.getElementById('bridgeState').textContent === 'DISCONNECTED'")
        print("PASS late telemetry does not restore an obsolete live status")
        await client.wait_for_condition(f"document.getElementById('trialPlanSummary')?.textContent.includes('{ROBOT}')")
        assert await client.eval_js("document.getElementById('trialPlanSummary').textContent.includes('合成油田')")
        await client.eval_js("document.getElementById('trialPlanReview').click()")
        await client.wait_for_condition(f"document.getElementById('trialPlanFindings').textContent.includes('{FAILURE}')")
        assert await client.eval_js("document.getElementById('trialPlanDispatch').disabled")
        print("PASS planned archive summary and actionable hard-block findings")
        mode["value"] = "invalid_plan"
        await client.eval_js("document.getElementById('trialPlanReview').click()")
        await client.wait_for_condition("!document.getElementById('trialPlanReview').disabled")
        assert await client.eval_js("document.getElementById('trialPlanDispatch').disabled")
        print("PASS incomplete review response never permits dispatch")
        mode["value"] = "passed"
        for outcome in ("changed", "expired"):
            await client.eval_js("document.getElementById('trialPlanReview').click()")
            await client.wait_for_condition("!document.getElementById('trialPlanDispatch').disabled")
            if outcome == "changed":
                mode["fingerprint"] = "two"
                expected = "依据已变化"
            else:
                mode["value"] = "expired"
                expected = "窗口已经结束"
            await client.wait_for_condition(
                f"document.getElementById('trialPlanStatus').textContent.includes('{expected}')", timeout=15)
            assert await client.eval_js("document.getElementById('trialPlanDispatch').disabled")
        print("PASS changed evidence and expired orders clear review approval")
        mode["value"] = "passed"
        mode["plan"] = None
        await client.eval_js("document.getElementById('trialPlanRefresh').click()")
        await client.wait_for_condition("!document.getElementById('trialPlanReview').disabled")
        await client.eval_js("document.getElementById('trialPlanReview').click()")
        await client.wait_for_condition("!document.getElementById('trialPlanDispatch').disabled")
        await client.eval_js("document.getElementById('trialPlanRefresh').click()")
        await client.wait_for_condition("!document.getElementById('trialPlanDispatch').disabled")
        await client.eval_js("document.getElementById('trialPlanDispatch').click()")
        await client.wait_for_condition("document.getElementById('trialPlanStatus').textContent.includes('请勿重复下发')")
        assert await client.eval_js("document.getElementById('trialPlanReceipt').textContent.includes('已模拟下发')")
        assert await client.eval_js("document.getElementById('trialPlanDispatch').disabled")
        assert mode["sent_plans"] == [dict(intent_id=INTENT, expected_confirmation_token="fixture",
                                            expected_review_id="two")]
        mode["value"] = "confirmed"
        await client.wait_for_condition("document.getElementById('trialPlanStatus').textContent.includes('已收到模拟回执')", timeout=15)
        assert len(mode["sent_plans"]) == 1
        print("PASS review reload and lost follow-up GET preserve the send receipt without a second dispatch")


        mode.update(value="passed", lost_attempt=True)
        await client.navigate(base + f"/dashboard?intent_id={INTENT}")
        await client.wait_for_condition("document.getElementById('trialPlanDispatch')?.disabled === false")
        await client.eval_js("document.getElementById('trialPlanDispatch').click()")
        await client.wait_for_condition("document.getElementById('trialPlanReceipt').textContent.includes('经核查未收到该次下发')")
        await client.wait_for_condition("document.getElementById('trialPlanStatus').textContent.includes('已收到模拟回执')")
        assert len(mode["sent_plans"]) == 2 and await client.eval_js("document.getElementById('trialPlanDispatch').disabled")
        print("PASS recovered attempt receipt stays separate from a later confirmed transmission")

        mode["release_state"] = Event()
        for failure in ("restore_error", "malformed", "timeout"):
            mode["value"] = failure
            await client.navigate(base + "/")
            await client.wait_for_condition("!!document.getElementById('retryRestore')", timeout=14)
            if failure == "timeout":
                mode["release_state"].set()
            assert await client.eval_js(f"{send}.disabled && !{box}.disabled && !({welcome})")
            await client.eval_js(f"{box}.value = '保留输入'")
            before = len(mode["turn_ids"])
            await client.eval_js("window.sendMessage('禁止发送')")
            assert len(mode["turn_ids"]) == before
            mode["value"] = "archived"
            await client.eval_js("document.getElementById('retryRestore').click()")
            await client.wait_for_condition(f"!{send}.disabled && document.getElementById('messages').textContent.includes('工单已归档')")
            assert await client.eval_js(box + ".value") == "保留输入"
        for reason in ("restore_error", "absent"):
            mode["value"] = reason
            await client.navigate(base + "/")
            await client.wait_for_condition("!!document.getElementById('startEmptySession')")
            assert await client.eval_js(send + ".disabled")
            previous_epoch = mode["epoch"]
            await client.eval_js("document.getElementById('startEmptySession').click()")
            await client.wait_for_condition(welcome + f" && !{send}.disabled")
            assert mode["epoch"] == previous_epoch + 1
            await client.wait_for_condition(welcome + f" && !{send}.disabled")
            mode["value"] = "planning"
            await client.eval_js("window.sendMessage('独立提问')")
            await client.wait_for_condition("document.getElementById('messages').textContent.includes('请补充参数')")
            assert mode["last_chat"]["session_id"] is None
        print("PASS failed restore blocks hidden-session sends, retry preserves input and new sessions detach")
        mode.update(value="switch", active_session="original")
        await client.navigate(base + "/")
        await client.wait_for_condition("document.getElementById('messages').textContent.includes('原始草稿')")
        await client.eval_js("window.sendMessage('另外安排一个紧急管缆巡检任务')")
        back = "document.getElementById('historyReturn')"
        await client.wait_for_condition(f"!{back}.hidden && !{send}.disabled")
        assert not await client.eval_js("document.getElementById('messages').textContent.includes('原始草稿')")
        await client.eval_js("window.confirm = () => { window.warned = true; return false; }")
        await client.eval_js(back + ".click()")
        assert await client.eval_js("window.warned") and mode["active_session"] == "new-child"
        await client.eval_js("window.warned = false; document.getElementById('resetBtn').click()")
        assert await client.eval_js("window.warned") and not mode.get("resets")
        assert mode["active_session"] == "new-child"
        await client.eval_js("window.confirm = () => true")
        await client.eval_js("document.getElementById('resetBtn').click()")
        await client.wait_for_condition("document.getElementById('messages').textContent.includes('未能核对重置结果')")
        assert await client.eval_js(send + ".disabled")
        await client.eval_js("document.getElementById('resetBtn').click()")
        await client.wait_for_condition(welcome + f" && !{back}.hidden && !{send}.disabled")
        assert len(mode["resets"]) == 2 and len(set(mode["resets"])) == 1
        await client.eval_js("window.sendMessage('核对草稿版本')")
        await client.wait_for_condition(f"!{send}.disabled && !{back}.hidden")
        assert mode["replacement_write"]["expected_slot_version"] == 0
        await client.navigate(base + "/")
        await client.wait_for_condition(welcome + f" && !{back}.hidden && !{send}.disabled")
        await client.eval_js(back + ".click()")
        await client.wait_for_condition(f"{back}.hidden && document.getElementById('messages').textContent.includes('原始草稿')")
        await client.eval_js("window.confirm = () => true")
        mode.update(stale_reset=True)
        await client.eval_js(box + ".value = '继续编辑'")
        await client.eval_js("document.getElementById('resetBtn').click()")
        await client.wait_for_condition(f"!{send}.disabled && document.getElementById('messages').textContent.includes('会话选择已重新核对')")
        assert await client.eval_js(box + ".value") == "继续编辑"
        assert len(mode["resets"]) == 2
        mode.update(active_session="old", busy=True)
        await client.navigate(base + "/")
        await client.wait_for_condition(f"!{send}.disabled && document.getElementById('messages').textContent.includes('原始草稿')")
        assert not mode.get("busy") and await client.eval_js(back + ".hidden")
        print("PASS stale reset reconciles without retry and busy restore follows the latest selection")
        mode.pop("active_session")
        print("PASS return from separate task and reset survives reload, draft exit warns")

        for lost in (False, "switch", "reset", "unknown"):
            mode.update(value="publication", active_session="trial-session", committed=False,
                        started=Event(), finish=Event(), lost=lost)
            await client.navigate(base + "/")
            await client.wait_for_condition("!document.getElementById('publishTaskBtn').disabled")
            action = "window.sendMessage('确认发布')" if lost else "document.getElementById('publishTaskBtn').click()"
            await client.eval_js(action + "; void 0")
            try:
                assert await asyncio.to_thread(mode["started"].wait, 5)
                assert await client.eval_js("document.getElementById('resetBtn').disabled")
                await client.eval_js("document.getElementById('resetBtn').click()")
            finally:
                mode["finish"].set()
            expected = "未能核实本次发布结果" if lost == "unknown" else INTENT
            await client.wait_for_condition(f"document.getElementById('messages').textContent.includes('{expected}')"
                                            " && !document.getElementById('resetBtn').disabled")
            assert not await client.eval_js("document.getElementById('messages').textContent.includes('TI2026010101 已归档')")
            if lost:
                assert mode["lookup"] == mode["turn"]
            assert await client.eval_js("document.getElementById('publishTaskBtn').disabled")
        mode.update(value="archive_review", active_session="trial-session")
        await client.navigate(base + "/")
        for field in ("worksheetState", "phaseWarnings", "taskProgress", "interactionStatus", "taskNextStepBody"):
            await client.wait_for_condition(f"document.getElementById('{field}').textContent.includes('归档待核查')")
        assert await client.eval_js(f"document.getElementById('taskNextStepBody').textContent.includes('{INTENT}')")
        # Archive review permits a standalone knowledge read, but never a task action.
        await client.wait_for_condition(f"!{send}.disabled")
        locked = ("document.getElementById('publishTaskBtn').disabled && "
                  "document.getElementById('modifyTaskBtn').disabled && document.getElementById('dispatchCard').hidden")
        assert await client.eval_js(locked)
        await client.eval_js(f"{box}.value = '凤凰座最大作业水深是多少？'; {send}.click()")
        await client.wait_for_condition("document.getElementById('messages').textContent.includes('3000米')")
        assert await client.eval_js(locked + " && document.getElementById('worksheetState').textContent.includes('归档待核查')")
        print("PASS archive review preserves knowledge access while locking publication and editing")
        mode.pop("active_session")
        print("PASS publication blocks restart and a lost receipt is recovered without another chat")

        mode["value"] = "planning"
        await client.navigate(base + "/")
        await client.wait_for_condition(welcome + f" && !{voice}.disabled")
        await client.eval_js(voice + ".click()")
        await client.wait_for_condition(voice + ".getAttribute('aria-pressed') === 'true'", timeout=10)
        await asyncio.sleep(0.6)
        await client.eval_js(voice + ".click()")
        await client.wait_for_condition(box + ".value === '已取消的迟到转写'", timeout=10)
        example = "document.querySelector('[data-example]')"
        await client.eval_js(f"window.confirm = () => false; {example}.click()")
        assert await client.eval_js(box + ".value") == "已取消的迟到转写"
        await client.eval_js(f"window.confirm = () => true; {example}.click()")
        assert await client.eval_js(f"{box}.value === {example}.dataset.example")
        await client.eval_js(send + ".click()")
        await client.wait_for_condition(f"!{send}.disabled && !{box}.value")
        assert mode["last_chat"]["source"] == "text" and "asr_request_id" not in mode["last_chat"]
        for grouped in (True, False):
            slot = {"key": "payload", "schema_type": "list", "status": "missing", "allowed_values": ["巡检相机"]}
            if grouped:
                slot["payload_groups"] = {"Visual_sensor": ["巡检相机"]}
            state_data = {"ui_state": {"phase": "collecting", "task_type_key": "pipeline_inspection",
                                       "slots": [slot], "actions": {"can_send": True}}}
            await client.eval_js(f"window.updateSidebar({json.dumps(state_data)})")
            await client.eval_js(f"{box}.value = '保留明早九点'; {box}.dispatchEvent(new Event('input'))")
            choose = ".payload-option-btn" if grouped else ".option-chip-btn"
            submit = ".payload-selector-confirm" if grouped else ".option-chip-confirm-btn"
            await client.eval_js(f"document.querySelector('{choose}').click()")
            mode["value"] = "busy"
            await client.eval_js(f"document.querySelector('{submit}').click()")
            await client.wait_for_condition(f"!{send}.disabled")
            failed = mode["last_chat"]
            assert "巡检相机" in failed["message"] and await client.eval_js(box + ".value") == "保留明早九点"
            mode["value"] = "planning"
            await client.eval_js(f"document.querySelector('{submit}').click()")
            await client.wait_for_condition(f"!{send}.disabled && !document.querySelector('{submit}')")
            assert failed == mode["last_chat"] and await client.eval_js(box + ".value") == "保留明早九点"
        print("PASS examples clear speech attribution and both selection retries preserve manual drafts")

        mode["after_submit"] = Event()
        await client.eval_js("document.getElementById('trialFeedback').click()")
        await client.eval_js("document.getElementById('feedbackDescription').value = 'first'")
        await client.eval_js("document.getElementById('feedbackSubmit').click()")
        await client.wait_for_condition("document.querySelector('#feedbackDescription:disabled') && !!document.querySelector('#feedbackImages:disabled')")
        mode["after_submit"].set()
        await client.wait_for_condition("!document.getElementById('feedbackSubmit').disabled")
        await client.eval_js("document.getElementById('feedbackDescription').value = 'second'")
        await client.eval_js("document.getElementById('feedbackSubmit').click()")
        await client.wait_for_condition("!document.getElementById('feedbackSubmitNew').hidden")
        assert await client.eval_js("document.getElementById('feedbackDescription').value") == "second"
        assert await client.eval_js("document.getElementById('feedbackError').textContent.includes('FB-ONE')")
        mode.update(receipt_pending=Event(), deliver_receipt=Event())
        await client.eval_js("document.getElementById('feedbackSubmitNew').click()")
        try:
            assert await asyncio.to_thread(mode["receipt_pending"].wait, 5)
            await client.eval_js("document.getElementById('feedbackClose').click()")
        finally:
            mode["deliver_receipt"].set()
        await client.wait_for_condition("document.getElementById('feedbackReference').textContent.includes('FB-TWO')")
        assert mode["new_description"] == "second"
        for _ in range(2):
            await client.eval_js("document.getElementById('trialFeedback').click()")
            assert await client.eval_js("!!document.querySelector('#feedbackReceipt:not([hidden]) #feedbackProgress[href]')")
            await client.eval_js("document.getElementById('trialFeedbackDialog').close()")
        await client.eval_js("document.getElementById('trialFeedback').click()")
        await client.eval_js("document.getElementById('feedbackAnother').click()")
        assert await client.eval_js("!document.getElementById('feedbackForm').hidden && !document.getElementById('feedbackDescription').value")
        print("PASS feedback receipt survives close and reopen until an explicit new report")
        print("PASS feedback locks during submit and keeps edits for explicit resubmission")

        mode.update(context_attempts=[], context_failures=1)
        await client.eval_js("document.getElementById('feedbackClose').click()")
        await client.eval_js("document.getElementById('trialFeedback').click()")
        await client.eval_js("document.getElementById('feedbackDescription').value = 'preserve'")
        await client.wait_for_condition("!document.getElementById('feedbackNotice').hidden")
        await client.wait_for_condition("document.getElementById('feedbackNotice').hidden")
        assert len(mode["context_attempts"]) == 2 and len(set(mode["context_attempts"])) == 1
        await client.eval_js("document.dispatchEvent(new CustomEvent('seagent:trial-ended', {detail:{deadline:'14:00'}}))")
        await client.wait_for_condition("document.getElementById('feedbackNotice').textContent.includes('14:00')")
        assert not await client.eval_js("document.getElementById('feedbackSubmit').disabled")
        await client.eval_js("document.getElementById('feedbackSubmit').click()")
        await client.wait_for_condition("document.getElementById('feedbackReference').textContent.includes('FB-TWO')")
        assert mode["feedback_token"] == "fixture"
        print("PASS feedback retries the same nonce and uses recovered permission during grace")

        mode.update(context_attempts=[], context_failures=100)
        await client.eval_js("sessionStorage.clear()")
        await client.navigate(base + "/")
        await client.wait_for_condition("!!document.getElementById('feedbackNotice')", timeout=20)
        await client.eval_js("document.getElementById('trialFeedback').click()")
        await client.eval_js("document.getElementById('feedbackDescription').value = 'keep this text'")
        await client.wait_for_condition("!document.getElementById('feedbackNotice').hidden")
        assert not await client.eval_js("document.getElementById('feedbackSubmit').disabled")
        await client.eval_js("document.dispatchEvent(new CustomEvent('seagent:trial-ended', {detail:{deadline:'14:00'}}))")
        await client.wait_for_condition("document.getElementById('feedbackSubmit').disabled")
        assert await client.eval_js("document.getElementById('feedbackDescription').value") == "keep this text"
        assert not await client.eval_js("document.getElementById('feedbackCopy').hidden")
        assert "14:00" not in await client.eval_js("document.getElementById('feedbackNotice').textContent")
        attempts = len(mode["context_attempts"])
        await asyncio.sleep(1.2)
        assert len(mode["context_attempts"]) == attempts
        print("PASS missing feedback permission preserves text and stops retries on expiry")

        mode["trial"] = dict(id="1" * 16, status="active", revision=1,
                             ends_at=datetime.now(timezone.utc).isoformat())
        manage_url = base.split(MOUNT)[0] + "/manage"
        await client.navigate(manage_url)
        await client.wait_for_condition("!document.getElementById('end').hidden")
        await client.eval_js("window.confirm = message => {window.warning = message; return false}; document.getElementById('end').click()")
        assert "反馈" in await client.eval_js("window.warning") and not mode.get("end")
        await client.eval_js("document.querySelector('#extend input').value = 5; document.querySelector('#extend button').click()")
        verify_extension = "document.querySelector('#extend button').textContent.includes('核对上次延长')"
        await client.wait_for_condition(verify_extension)
        await client.navigate(manage_url)
        await client.wait_for_condition(verify_extension)
        assert await client.eval_js("document.querySelector('#extend input:disabled').value") == "5"
        assert len(mode["extend"]) == 1
        await client.eval_js("document.querySelector('#extend button').click()")
        await client.wait_for_condition("!document.querySelector('#extend input').disabled")
        assert len(mode["extend"]) == 2 and mode["extend"][0] == mode["extend"][1]
        assert not await client.eval_js("sessionStorage.getItem('seagent:manage:pending-extension')")
        print("PASS extension survives reload and verifies with identical payload")
        await client.eval_js("window.confirm = () => true; document.getElementById('end').click()")
        await client.wait_for_condition("document.getElementById('end').hidden")
        assert len(mode["end"]) == 1
        print("PASS ending a trial requires consent and retains revision protection")
    finally:
        try:
            await client.send("Browser.close", timeout=3)
        except (ConnectionError, asyncio.TimeoutError):
            pass
        await client.ws.close()


def main():
    state = fixture()
    server = make_server("127.0.0.1", 0, state[0], threaded=True, request_handler=QuietHandler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        chrome.CDP_PORT = port.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="seagent-trial-chrome-") as profile:
        executable = shutil.which("google-chrome") or shutil.which("chromium")
        if not executable:
            raise RuntimeError("Chrome or Chromium is required")
        process = subprocess.Popen([
            executable, "--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
            "--disable-background-networking", "--use-fake-device-for-media-stream",
            "--use-fake-ui-for-media-stream", f"--user-data-dir={profile}",
            f"--remote-debugging-port={chrome.CDP_PORT}", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            asyncio.run(verify(f"http://127.0.0.1:{server.server_port}{MOUNT}", state))
        finally:
            for event in state[2:]:
                event.set()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == "__main__":
    main()
