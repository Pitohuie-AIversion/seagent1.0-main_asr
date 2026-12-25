"""Bounded, process-local replay of completed turns in the in-memory chat runtime."""

from collections import OrderedDict
from hashlib import sha256
import json
from threading import Lock
from time import monotonic


class TurnConflict(Exception):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class ChatTurns:
    def __init__(self, limit=256, ttl=900):
        self._limit = limit
        self._ttl = ttl
        self._lock = Lock()
        self._completed = OrderedDict()
        self._running = set()
        # The trial owns its worker for one round. Keep only the identity of
        # first turns after reply eviction, for as long as drafts can exist.
        self._first = {}
        self._publications = OrderedDict()

    def published(self, session_id, turn_id, intent_id):
        # A reset may remove the manager before the proxy has delivered the receipt.
        with self._lock:
            self._publications[(session_id, turn_id)] = intent_id
            while len(self._publications) > 256:
                self._publications.popitem(last=False)

    def publication(self, session_id, turn_id):
        with self._lock:
            return self._publications.get((session_id, turn_id))

    def is_running(self, session_id, turn_id):
        with self._lock:
            return (session_id, turn_id) in self._running

    @staticmethod
    def identity(data, first_scope=None):
        key = (data.get("session_id") or None, data["client_turn_id"])
        fields = {k: data.get(k) for k in ("message", "language", "source", "asr_request_id")}
        if data.get("source") == "unit_card":
            fields.update(unit_card_draft_id=data.get("unit_card_draft_id"),
                          expected_slot_version=data.get("expected_slot_version"))
        if data.get("source") == "option_card":
            fields.update(option_menu_id=data.get("option_menu_id"), expected_slot_version=data.get("expected_slot_version"))
        if key[0] is None and first_scope is not None:
            fields["scope"] = first_scope
        return key, sha256(json.dumps(fields, sort_keys=True).encode()).digest()

    def begin(self, data, *, replay_only=False, first_scope=None):
        key, digest = self.identity(data, first_scope)
        with self._lock:
            now = monotonic()
            while self._completed and next(iter(self._completed.values()))[0] <= now:
                self._completed.popitem(last=False)
            if key in self._running:
                raise TurnConflict("本条消息仍在处理中，请稍后重试。", retryable=True)
            if key in self._completed:
                _, original, body = self._completed[key]
                if digest != original:
                    raise TurnConflict("本轮消息内容已变化，请重新提交。")
                return None, body
            if key in self._first:
                original, sid, edit = self._first[key]
                if original != digest:
                    raise TurnConflict("首条消息或会话已变化，请核对当前草稿。")
                return None, dict(session_id=sid, edit_request_id=edit, reply="")
            if replay_only:
                return None, None
            self._running.add(key)
            return (key, digest), None

    def finish(self, ticket, body, *, managed_first=False):
        key, digest = ticket
        with self._lock:
            self._running.remove(key)
            if body is not None:
                if managed_first and key[0] is None:
                    self._first[key] = (digest, body["session_id"], body.get("edit_request_id"))
                self._completed[key] = (monotonic() + self._ttl, digest, body)
                while len(self._completed) > self._limit:
                    self._completed.popitem(last=False)
