"""Trace one request across its response and its structured backend event."""

import json
import os
import unittest
from unittest.mock import patch

import web_backend
from src.dialogue_manager import DialogueManager
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate


class BackendRequestLoggingTest(unittest.TestCase):
    def test_chat_event_correlates_body_id_and_workflow_phase(self):
        sid = "diagnostic-session"
        llm = ScriptedLLM(
            plans=[make_plan("WRITE")],
            extractions=[
                extraction_result(slot_candidate("task_type", "管缆巡检")),
                extraction_result(slot_candidate("water_depth", 300)),
            ],
        )
        manager = DialogueManager(llm, session_id=sid)
        message = "准备管缆巡检，水深300米。"
        with (
            patch.dict(web_backend._sessions_manager, {sid: manager}),
            patch.dict(web_backend._sessions, {}),
            patch.dict(os.environ, {"SEAGENT_LOG_TASK_FIELDS": "0"}),
            patch.object(web_backend, "print_status") as print_status,
            self.assertLogs(web_backend.logger, level="INFO") as logs,
        ):
            response = web_backend.app.test_client().post("/api/chat", json={
                "session_id": sid, "request_id": "chat.trace-01", "message": message,
            }, headers={"X-Request-ID": "header-fallback"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Request-ID"], "chat.trace-01")
        self.assertEqual(response.get_json()["request_id"], "chat.trace-01")
        event = self._event(logs.output)
        self.assertEqual(event["request_id"], "chat.trace-01")
        self.assertEqual(event["route"], "/api/chat")
        self.assertEqual(event["status"], 200)
        self.assertEqual(event["phase_from"], "collecting")
        self.assertEqual(event["phase_to"], "collecting")
        self.assertEqual(event["task_type"], "pipeline_inspection")
        self.assertGreaterEqual(event["elapsed_ms"], 0)
        self.assertNotIn(message, json.dumps(event, ensure_ascii=False))
        print_status.assert_not_called()

    def test_unavailable_asr_correlates_error_without_a_transcript(self):
        with patch.object(web_backend, "_shared_asr", None), self.assertLogs(web_backend.logger, level="INFO") as logs:
            response = web_backend.app.test_client().post("/api/asr", headers={"X-Request-ID": "asr.trace-01"})

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["X-Request-ID"], "asr.trace-01")
        self.assertEqual(response.get_json()["request_id"], "asr.trace-01")
        event = self._event(logs.output)
        self.assertEqual(event["request_id"], "asr.trace-01")
        self.assertEqual(event["error_code"], "service_unavailable")
        self.assertNotIn("transcript", event)

    def test_invalid_body_id_never_reaches_the_log_or_header(self):
        with self.assertLogs(web_backend.logger, level="INFO") as logs:
            response = web_backend.app.test_client().post("/api/chat", json={"message": "", "request_id": "bad\nid"})

        request_id = response.headers["X-Request-ID"]
        self.assertRegex(request_id, r"^req_[a-f0-9]{12}$")
        self.assertEqual(response.get_json()["request_id"], request_id)
        self.assertEqual(self._event(logs.output)["error_code"], "EmptyMessage")

    def _event(self, lines):
        events = [line.split("api_request ", 1)[1] for line in lines if "api_request " in line]
        self.assertEqual(len(events), 1)
        return json.loads(events[0])
